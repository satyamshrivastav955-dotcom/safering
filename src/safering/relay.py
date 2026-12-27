"""Speaks Twilio's Conversation Relay WebSocket protocol for the two sides of a call."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from .calls import Call
from .lines import line
from .screener import Screener

log = logging.getLogger(__name__)
# Someone who is still in the middle of a sentence is given this much longer.
STILL_TALKING = 3


class Leg:
    """One phone line: turns speech into replies, and speaks lines sent from elsewhere."""

    outbox: asyncio.Queue[str]

    def __init__(
        self, ws: WebSocket, call: Call, screener: Screener, seconds_per_word: float = 0.35
    ) -> None:
        self.ws = ws
        self.call = call
        self.screener = screener
        self.seconds_per_word = seconds_per_word
        self._quiet = asyncio.Event()
        self._speaking: asyncio.Task[None] | None = None
        # When this side was last heard, or when SafeRing's own words are expected to end.
        self._last_heard = time.monotonic()
        self._talking = False

    @property
    def finished(self) -> bool:
        raise NotImplementedError

    @property
    def closing_line(self) -> str:
        raise NotImplementedError

    def replies(self, text: str) -> AsyncGenerator[str]:
        raise NotImplementedError

    async def on_key(self, digit: str) -> None:
        pass

    async def after_speaking(self) -> None:
        pass

    def on_interrupt(self, heard: str) -> None:
        pass

    def on_hang_up(self) -> None:
        raise NotImplementedError

    async def run(self) -> None:
        delivering = asyncio.create_task(self._deliver())
        try:
            while True:
                await self._on_message(await self.ws.receive_json())
        except WebSocketDisconnect:
            pass
        finally:
            delivering.cancel()
            await self._stop_speaking()
            self.on_hang_up()

    async def _on_message(self, message: dict[str, Any]) -> None:
        self._last_heard = max(self._last_heard, time.monotonic())
        match message.get("type"):
            case "prompt" if message.get("last", True):
                self._talking = False
                text = str(message.get("voicePrompt", "")).strip()
                # Once this side is finished, talking over the goodbye must not cancel it.
                if text and not self.finished:
                    await self._stop_speaking()
                    self._speaking = asyncio.create_task(self._speak(text))
            case "dtmf" if not self.finished:
                await self.on_key(str(message.get("digit", "")))
            case "interrupt" if not self.finished:
                self.on_interrupt(str(message.get("utteranceUntilInterrupt", ""))[:300])
            case "info" if message.get("name") == "agentSpeaking":
                if message.get("value") == "off":
                    self._quiet.set()
                else:
                    self._quiet.clear()
            case "info" if message.get("name") == "clientSpeaking":
                self._talking = message.get("value") == "on"
            case "error":
                log.warning("Twilio reported: %s", message.get("description"))

    async def _speak(self, text: str) -> None:
        try:
            async with aclosing(self.replies(text)) as tokens:
                async for token in tokens:
                    await self.say(token, last=False)
            await self.say("", last=True)
        except WebSocketDisconnect:
            return
        except Exception:
            log.exception("The agent failed while replying")
            await self.say(line("missed", self.call.language), last=True)
        await self._finish_or_wait()

    async def _deliver(self) -> None:
        while True:
            text = await self.outbox.get()
            await self._stop_speaking()
            await self.say(text, last=True)
            await self._finish_or_wait()

    async def _finish_or_wait(self) -> None:
        if self.finished:
            await self._end()
        else:
            await self.after_speaking()

    async def say(self, token: str, last: bool) -> None:
        self._allow_for(token)
        await self.ws.send_json(
            {"type": "text", "token": token, "last": last, "interruptible": not self.finished}
        )

    def _allow_for(self, text: str) -> None:
        """Nobody is expected to speak until SafeRing has finished saying this."""
        starts = max(self._last_heard, time.monotonic())
        self._last_heard = starts + len(text.split()) * self.seconds_per_word

    async def _end(self) -> None:
        """Let the closing line finish playing, then hand the call back to Twilio."""
        words = len(self.closing_line.split())
        self._quiet.clear()
        await asyncio.sleep(words * self.seconds_per_word)
        try:
            await asyncio.wait_for(self._quiet.wait(), timeout=20 * self.seconds_per_word)
        except TimeoutError:
            pass
        await self.ws.send_json(
            {"type": "end", "handoffData": json.dumps({"outcome": self.call.outcome})}
        )

    async def _stop_speaking(self) -> None:
        task, self._speaking = self._speaking, None
        if task is None or task is asyncio.current_task():
            return
        if not task.done():
            task.cancel()
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        if isinstance(result, Exception) and not isinstance(result, WebSocketDisconnect):
            log.error("The agent failed while speaking", exc_info=result)


class CallerLeg(Leg):
    def __init__(
        self, *args: Any, hold_sound: str = "", silence: float = 8.0, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.outbox = self.call.outbox
        self.hold_sound = hold_sound
        self.silence = silence

    async def run(self) -> None:
        self._allow_for(self.call.turns[-1].text)  # Twilio is reading out the greeting now
        watching = asyncio.create_task(self._watch())
        try:
            await super().run()
        finally:
            watching.cancel()

    async def _watch(self) -> None:
        """Ask whether anyone is there, then hang up."""
        asked = False
        spoke = self.call.caller_turns
        while not self.finished:
            allowed = self.silence * (STILL_TALKING if self._talking else 1)
            left = self._last_heard + allowed - time.monotonic()
            if left > 0:
                await asyncio.sleep(left)
                continue
            if self.call.caller_turns > spoke:
                asked, spoke = False, self.call.caller_turns
            asked = self.screener.caller_silent(self.call, asked)
            self._talking = False
            self._last_heard = time.monotonic()

    @property
    def finished(self) -> bool:
        return self.call.outcome is not None

    @property
    def closing_line(self) -> str:
        return self.call.closing_line

    def replies(self, text: str) -> AsyncGenerator[str]:
        return self.screener.respond(self.call, text)

    async def after_speaking(self) -> None:
        # Play a quiet tone on hold, except while the caller is expected to answer a question.
        consult = self.call.consult
        if (
            self.call.consulting
            and self.hold_sound
            and not (consult.asked and not consult.answered)
        ):
            await self.ws.send_json(
                {
                    "type": "play",
                    "source": self.hold_sound,
                    "loop": 0,
                    "preemptible": True,
                    "interruptible": True,
                }
            )

    def on_interrupt(self, heard: str) -> None:
        if not self.call.consulting:
            self.call.notes.append(f'The caller interrupted you after hearing: "{heard}"')

    def on_hang_up(self) -> None:
        self.screener.caller_left(self.call)


class PersonLeg(Leg):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        assert self.call.consult is not None
        self.consult = self.call.consult
        self.outbox = self.consult.outbox

    @property
    def finished(self) -> bool:
        return not self.consult.open

    @property
    def closing_line(self) -> str:
        return self.consult.closing_line

    def replies(self, text: str) -> AsyncGenerator[str]:
        return self.screener.person_says(self.call, text)

    async def on_key(self, digit: str) -> None:
        if text := self.screener.person_presses(self.call, digit):
            await self._stop_speaking()
            await self.say(text, last=True)
            await self._end()

    def on_hang_up(self) -> None:
        self.screener.person_gone(self.call)
