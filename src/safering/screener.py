"""Decides what happens to a call. The AI model talks and advises; this code decides.

A call can have two sides. SafeRing screens the caller first. If the call should go further, it
rings a second person while the caller holds, carries questions and answers between the two, and
does what that person chooses.
"""

import asyncio
import logging
import re
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Literal, Protocol

from .brain import Brain, hide_relation, plain_question
from .calls import Call, CallStore, Consult, Outcome, Person
from .lines import ABOUT, ACKS, SOMEONE, Language, describe_signs, detect_language, line
from .risk import (
    Verdict,
    asks_for_private_details,
    find_signals,
    reports_a_problem,
    shares_a_secret,
)

log = logging.getLogger(__name__)

MIN_CALLER_TURNS = 2
# How many answers a suspicious caller gives before a guardian is asked about them.
GUARDIAN_TURNS = 3
SUSPICIOUS_CALLER_TURNS = 4
MAX_CALLER_TURNS = 8


def _words(text: str) -> set[str]:
    return set(text.split())


# Short answers from the person who was rung. Every word must be known, so that "no, don't connect
# them" is not mistaken for "connect" and goes to the AI model instead.
_FILLER = _words("please ji jee okay ok just him her them the call it now then a i i'll ill to जी")
_ANSWERS: tuple[tuple[str, set[str], set[str]], ...] = (
    ("message", _words("message संदेश"), _words("take leave get le lo ले लो लीजिए")),
    (
        "decline",
        _words(
            "no nope decline reject block hang cut end stop disconnect nahi nahin mana kaat band "
            "नहीं काट बंद मना"
        ),
        _words("up off thanks thank you kar do karo कर दो करो दीजिए"),
    ),
    (
        "connect",
        _words("yes yeah yep sure connect put take answer haan han jod jodo baat हाँ हां जोड़ बात"),
        _words("through talk speak kar karao karo do दो दीजिए कराओ कराइए करो"),
    ),
)
_VOICEMAIL = re.compile(
    r"voice ?mail|after the (?:tone|beep)|leave (?:a|your) message|"
    r"(?:not|un)(?: ?available| ?able to)[^.?!]{0,40}(?:call|phone|answer)",
    re.IGNORECASE,
)


_SENTENCE_END = re.compile(r"(?<=[.?!।])\s+")


def quick_choice(text: str) -> str | None:
    """Recognise a short, clear answer. "unclear" means there was nothing to act on or pass on."""
    words = {word.strip('.,?!।"') for word in text.lower().split()} - _FILLER - {""}
    if not words:
        return "unclear"
    for choice, strong, helpers in _ANSWERS:
        if words & strong and words <= strong | helpers:
            return choice
    return None


class CallEnded(Exception):
    """The call already has an outcome."""


class DialError(Exception):
    """The second call could not be placed."""


class Dialer(Protocol):
    """Places and drops the second call."""

    async def ring(self, call: Call, brief: str) -> None: ...

    async def drop(self, call_sid: str) -> None: ...


class NoDialer:
    """For the demo and the self-check: the second phone is on the screen."""

    async def ring(self, call: Call, brief: str) -> None:
        pass

    async def drop(self, call_sid: str) -> None:
        pass


class Screener:
    def __init__(
        self,
        store: CallStore,
        brain: Brain,
        owner: Person,
        guardian: Person | None = None,
        *,
        dialer: Dialer | None = None,
        ack_after: float = 0.9,
        silent_for: float = 600,
        hold_for: float = 1800,
    ) -> None:
        self.store = store
        self.brain = brain
        self.owner = owner
        self.guardian = guardian
        self.dialer = dialer or NoDialer()
        self.ack_after = ack_after
        # Give up on the second call when nobody speaks or presses a key, for example on voicemail.
        self.silent_for = silent_for
        self.hold_for = hold_for
        self._tasks: set[asyncio.Task[None]] = set()

    # The caller's side

    def start(self, call: Call) -> str:
        self.store.add(call)
        text = line("greeting", call.language, owner=self.owner.name)
        call.add_turn("agent", text)
        return text

    async def respond(self, call: Call, text: str) -> AsyncGenerator[str]:
        """Handle one caller turn and stream what to say. Sets call.outcome to end the call."""
        if call.outcome:
            return
        heard_at = time.perf_counter()
        call.language = detect_language(text) or call.language
        call.add_turn("caller", text)
        call.add_signals(find_signals(text))
        try:
            if call.verdict is Verdict.SCAM:
                yield self._block(call)
            elif call.consulting:
                async with aclosing(self._on_hold(call, text)) as lines:
                    async for spoken in lines:
                        yield spoken
            elif self._needs_guardian(call):
                # Already suspicious, so ask at once instead of asking the caller yet another
                # question.
                yield self._ask_someone(call, self.guardian)
            else:
                async with aclosing(self._screen(call, text, heard_at)) as tokens:
                    async for token in tokens:
                        yield token
        finally:
            call.risk_trace.append(call.risk)
            call.changed()

    async def _screen(self, call: Call, text: str, heard_at: float) -> AsyncGenerator[str]:
        # Talk and judge at the same time, so checking the call adds no silence.
        judging = asyncio.create_task(self.brain.assess(call))
        delay_ms = None
        spoken = safe_to_say(self.brain.reply(call, text), call)
        reply = with_ack(spoken, self.ack_after, _ack(call))
        try:
            async with aclosing(reply) as tokens:
                async for token in tokens:
                    if delay_ms is None:
                        delay_ms = round((time.perf_counter() - heard_at) * 1000)
                    call.speaking += token
                    call.on_change()
                    yield token
        except BaseException:
            judging.cancel()
            raise
        finally:
            said, call.speaking = call.speaking.strip(), ""
            if said and not call.outcome:
                call.add_turn("agent", said, delay_ms=delay_ms)

        try:
            assessment = await judging
        except asyncio.CancelledError:
            judging.cancel()
            raise
        if call.outcome:  # someone acted while the agent was speaking
            return
        if assessment:
            call.apply(assessment)

        turns = call.caller_turns
        # Let the caller answer a question SafeRing just asked before putting them on hold.
        waiting = "?" in said and turns < SUSPICIOUS_CALLER_TURNS
        if call.verdict is Verdict.SCAM:
            yield " " + self._block(call)
        elif waiting:
            pass
        elif call.verdict is Verdict.SAFE and turns >= turns_needed(call):
            yield " " + self._ask_someone(call, self.owner)
        elif self._needs_guardian(call):
            yield " " + self._ask_someone(call, self.guardian)
        elif turns >= MAX_CALLER_TURNS or (
            # Without a guardian, a suspicious caller's clear message is still worth passing on.
            turns >= SUSPICIOUS_CALLER_TURNS
            and call.verdict is Verdict.SUSPICIOUS
            and assessment is not None
            and assessment.ready
        ):
            yield " " + self._close(call, Outcome.MESSAGE_TAKEN)
        elif "?" not in said:
            # Never leave the caller in silence with nothing to answer.
            clear = said.endswith(line("clear", call.language))
            follow_up = line("anything_else" if clear else "follow_up", call.language)
            call.add_turn("agent", follow_up)
            call.notes.append(f'You also asked the caller: "{follow_up}"')
            yield " " + follow_up

    def _needs_guardian(self, call: Call) -> bool:
        return (
            self.guardian is not None
            and call.verdict is Verdict.SUSPICIOUS
            and call.caller_turns >= GUARDIAN_TURNS
        )

    async def _on_hold(self, call: Call, text: str) -> AsyncGenerator[str]:
        """The caller spoke while the second call is open."""
        consult = call.consult
        assert consult is not None
        if consult.asked:
            call.tell_person(line("answer", consult.person.language, text=text[:300]), relayed=True)
            if not consult.answered:
                consult.answered = True
                call.add_turn("agent", said := line("got_answer", call.language))
                yield said
        else:
            call.add_turn("agent", said := line("still_checking", call.language))
            yield said

        before = call.verdict
        assessment = await self.brain.assess(call)
        if call.outcome or not assessment:
            return
        call.apply(assessment)
        if call.verdict is Verdict.SCAM:
            yield " " + self._block(call)
        elif call.verdict is Verdict.SUSPICIOUS and before is not Verdict.SUSPICIOUS:
            language = consult.person.language
            signs = describe_signs(list(call.signals), language)
            call.tell_person(line("now_suspicious", language, signs=signs))

    # The second call

    def _ask_someone(self, call: Call, person: Person | None) -> str:
        if person is None or not self.store.owner_available:
            return self._close(call, Outcome.MESSAGE_TAKEN)
        call.consult = Consult(person)
        call.add_turn("agent", text := line("hold", call.language))
        self._run(self._consult(call, call.consult))
        return text

    async def _consult(self, call: Call, consult: Consult) -> None:
        try:
            await self.dialer.ring(call, self.brief(call, consult.person))
            if consult.via == "app" and consult.call_sid:  # answered on screen in the meantime
                await self.dialer.drop(consult.call_sid)
            async with asyncio.timeout(self.hold_for):
                try:
                    await asyncio.wait_for(consult.active.wait(), self.silent_for)
                except TimeoutError:
                    self.person_gone(call)
                await consult.closed.wait()
        except TimeoutError:
            self.person_gone(call)
        except DialError as error:
            log.error("Could not place the second call: %s", error)
            self.person_gone(call)
        if consult.call_sid and consult.result == "no_answer":
            await self.dialer.drop(consult.call_sid)

    def brief(self, call: Call, person: Person, on_screen: bool = False) -> str:
        """What the person hears first. It is a fixed text, so it says only what was found."""
        assessment, language = call.assessment, person.language
        who = (assessment and assessment.caller_name) or SOMEONE[language]
        purpose = (assessment and assessment.purpose) or ""
        suspicious = call.verdict is Verdict.SUSPICIOUS
        return line(
            ("brief_screen" if on_screen else "brief_suspicious") if suspicious else "brief_safe",
            language,
            person=person.name,
            owner=self.owner.name,
            who=who[:40],
            about=ABOUT[language].format(purpose=purpose[:90]) if purpose else "",
            signs=describe_signs(list(call.signals), language),
            history=self._history(call, language),
        )

    def _history(self, call: Call, language: Language) -> str:
        earlier = self.store.earlier(call) if call.source == "phone" else []
        if any(other.outcome is Outcome.SCAM_BLOCKED for other in earlier):
            return line("seen_scam", language)
        return line("seen_before", language) if earlier else ""

    def person_answers(self, call: Call, via: Literal["phone", "app"] = "phone") -> None:
        consult = call.consult
        if consult and consult.state == "ringing":
            consult.state, consult.via = "live", via
            if via == "app":
                consult.active.set()
                if consult.call_sid:  # their phone doesn't need to ring any more
                    self._run(self.dialer.drop(consult.call_sid))
            brief = self.brief(call, consult.person, on_screen=via == "app")
            call.add_turn("agent", brief, side="person")

    async def person_says(self, call: Call, text: str) -> AsyncGenerator[str]:
        """Handle speech on the second call and stream what to say back to that person."""
        consult = call.consult
        if consult is None or consult.state != "live":
            return
        if _VOICEMAIL.search(text):
            self.person_gone(call)
            return
        consult.active.set()
        call.add_turn("person", text, side="person")
        language = consult.person.language
        question = ""
        choice = "secret" if shares_a_secret(text) else quick_choice(text)
        if choice is None:
            wish = await self.brain.interpret(call, text)
            if not consult.open:
                return
            choice = wish.action if wish else "ask"
            question = (wish and wish.line) or plain_question(call, text)
            # The caller must not learn who is asking, whatever the AI model wrote.
            name = re.escape(consult.person.name)
            question = re.sub(rf"(?<!\w){name}(?!\w)", "someone", question, flags=re.IGNORECASE)
            question = hide_relation(call, question, self.owner.name)

        if choice == "secret" or (choice == "ask" and shares_a_secret(question)):
            reply = line("no_codes", language)
        elif choice == "ask":
            consult.asked, consult.answered, consult.reminded = True, False, False
            reply = line("asking", language)
            call.tell_caller(question, relayed=True)
        elif choice == "unclear":
            reply = line(f"choose{_shown(consult)}", language)
        elif choice == "connect" and call.verdict is Verdict.SUSPICIOUS:
            # Speech can be misheard. Taking a suspicious call needs a deliberate key press.
            reply = line(f"press_one{_shown(consult)}", language)
        else:
            yield self._decide(call, choice)
            return
        call.add_turn("agent", reply, side="person")
        yield reply

    def person_presses(self, call: Call, digit: str) -> str | None:
        """Handle a key press on the second call. Returns the line that person hears."""
        consult = call.consult
        choice = {"1": "connect", "2": "decline", "3": "message"}.get(digit)
        if consult is None or consult.state != "live" or choice is None:
            return None
        consult.active.set()
        call.add_turn("person", digit, side="person")
        return self._decide(call, choice)

    def person_gone(self, call: Call) -> None:
        """Nobody answered, or the person hung up without choosing."""
        if call.consulting:
            call.close_consult("no_answer")
            if not call.outcome:
                call.outbox.put_nowait(self._close(call, Outcome.MESSAGE_TAKEN))

    def _decide(self, call: Call, choice: str) -> str:
        outcome, told = {
            "connect": (Outcome.CONNECTED, "told_connected"),
            "decline": (Outcome.DECLINED, "told_declined"),
            "message": (Outcome.MESSAGE_TAKEN, "told_message"),
        }[choice]
        assert call.consult is not None
        text = line(told, call.consult.person.language)
        call.add_turn("agent", text, side="person")
        call.close_consult(choice, text)
        call.outbox.put_nowait(self._close(call, outcome))
        return text

    # Ending a call

    def owner_action(self, call: Call, outcome: Outcome) -> str:
        """Act on a live call from the dashboard. Returns the line the caller hears."""
        if call.outcome:
            raise CallEnded
        text = self._close(call, outcome)
        call.outbox.put_nowait(text)
        self._tell_and_close(call, "told_ended")
        return text

    def caller_silent(self, call: Call, asked_before: bool) -> bool:
        """The caller has said nothing for a while. Returns True if they were asked to speak.

        An open line blocks other callers and costs money, so it is not kept open for nobody.
        """
        consult = call.consult
        if call.outcome:
            return False
        if call.consulting:
            waiting = consult.asked and not consult.answered and not consult.reminded
            if waiting and consult.state == "live":
                consult.reminded = True
                call.tell_person(line(f"no_answer_yet{_shown(consult)}", consult.person.language))
            return False
        if asked_before:
            call.outbox.put_nowait(self._close(call, Outcome.NO_REPLY))
            return False
        call.tell_caller(line("anyone_there", call.language))
        return True

    def caller_left(self, call: Call) -> None:
        call.finish(Outcome.CALLER_LEFT)
        self._tell_and_close(call, "told_left")

    def _block(self, call: Call) -> str:
        text = self._close(call, Outcome.SCAM_BLOCKED)
        self._tell_and_close(call, "told_scam")
        return text

    def _tell_and_close(self, call: Call, key: str) -> None:
        """Tell the second person why the call is over, or stop ringing them."""
        consult = call.consult
        if consult is None or not consult.open:
            return
        if consult.state == "ringing":
            call.close_consult("no_answer")
            return
        language = consult.person.language
        # A serious sign is the reason a call ends, so name that one.
        signals = sorted(call.signals.values(), key=lambda signal: not signal.hard)
        text = line(key, language, signs=describe_signs([s.id for s in signals], language, 1))
        call.close_consult("over", text)
        call.tell_person(text)

    @staticmethod
    def _close(call: Call, outcome: Outcome) -> str:
        text = line(outcome.value, call.language)
        call.add_turn("agent", text)
        call.closing_line = text
        call.finish(outcome)
        return text

    def _run(self, work) -> None:
        # Keep a reference, or Python may discard a running task.
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def _shown(consult: Consult) -> str:
    """The family app has buttons, so its lines don't mention keys."""
    return "_screen" if consult.via == "app" else ""


def turns_needed(call: Call) -> int:
    """How much a caller must say before the owner is rung. Any doubt means one more answer.

    Scammers start with something harmless, such as a parcel that is stuck, and only ask for a
    code or money after that. So a small sign or a reported problem is never the last word.
    """
    said = [turn.text for turn in call.turns if turn.speaker == "caller"]
    for number, text in enumerate(said, 1):
        if find_signals(text) or reports_a_problem(text):
            return max(MIN_CALLER_TURNS, number) + 1
    return MIN_CALLER_TURNS


def _ack(call: Call) -> str:
    acks = ACKS[call.language]
    return acks[call.caller_turns % len(acks)]


async def safe_to_say(tokens: AsyncGenerator[str], call: Call) -> AsyncGenerator[str]:
    """Pass on whole sentences, and replace any that asks the caller for private details."""
    waiting, replaced = "", False
    async with aclosing(tokens):
        async for token in tokens:
            *whole, waiting = _SENTENCE_END.split(waiting + token)
            for sentence in whole:
                if not asks_for_private_details(sentence):
                    yield sentence + " "
                elif not replaced:
                    replaced = True
    if waiting and not asks_for_private_details(waiting):
        yield waiting
    elif waiting:
        replaced = True
    if replaced:
        question = line("follow_up", call.language)
        call.notes.append(
            "Your question about private details was not spoken. The caller heard this instead: "
            f'"{question}"'
        )
        yield question


async def with_ack(tokens: AsyncGenerator[str], after: float, ack: str) -> AsyncGenerator[str]:
    """Pass tokens on, but say a short word first if they are slow to start."""
    first = asyncio.ensure_future(anext(tokens, None))
    try:
        done, _ = await asyncio.wait({first}, timeout=after)
        if not done:
            yield ack + " "
        token = await first
        while token is not None:
            yield token
            token = await anext(tokens, None)
    finally:
        if not first.done():
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
        await tokens.aclose()
