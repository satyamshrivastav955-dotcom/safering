"""Call state, kept in memory only. Nothing about a call is written to disk."""

import asyncio
import secrets
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from .lines import Language
from .risk import Signal, Verdict, score, verdict_for

MAX_CALLS_KEPT = 50
Side = Literal["caller", "person"]


class Outcome(StrEnum):
    SCAM_BLOCKED = "scam_blocked"
    CONNECTED = "connected"
    MESSAGE_TAKEN = "message_taken"
    DECLINED = "declined"
    ENDED_BY_OWNER = "ended_by_owner"
    CALLER_LEFT = "caller_left"
    FAILED = "failed"


class Assessment(BaseModel):
    """What the AI model concludes from the transcript so far."""

    risk: Literal["low", "medium", "high"] = Field(
        description="How likely the call is a scam or impersonation attempt."
    )
    reason: str = Field(description="One short sentence that explains the risk level.")
    caller_name: str | None = Field(description="The name the caller gave, or null.")
    purpose: str | None = Field(description="Why they are calling, in under 12 words, or null.")
    ready: bool = Field(
        description="True only when both the caller's identity and reason are clear and specific."
    )


class Wish(BaseModel):
    """What the person who was asked wants SafeRing to do."""

    action: Literal["connect", "decline", "message", "ask"] = Field(
        description="connect: take the call. decline: end it. message: take a message. "
        "ask: anything the caller should be asked or told."
    )
    line: str | None = Field(
        description="For ask: one sentence to say to the caller, in the caller's language. "
        "Otherwise null."
    )


@dataclass(frozen=True)
class Turn:
    speaker: Literal["caller", "agent", "person"]
    text: str
    at: datetime
    # Which of the two phone calls this was said on.
    side: Side = "caller"
    # True when the text was carried over from the other call.
    relayed: bool = False
    # Time from the end of the caller's sentence to SafeRing's first word.
    delay_ms: int | None = None


@dataclass(frozen=True)
class Person:
    """Someone SafeRing may ring about a call."""

    role: Literal["owner", "guardian"]
    name: str
    number: str = ""
    language: Language = "en"


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Consult:
    """The second phone call, to the person who decides what happens to the first one."""

    person: Person
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    call_sid: str | None = None
    state: Literal["ringing", "live", "done"] = "ringing"
    result: Literal["connect", "decline", "message", "no_answer", "over"] | None = None
    # True while the caller is answering something the person asked.
    asked: bool = False
    answered: bool = False
    closing_line: str = ""
    # Lines waiting to be spoken to the person.
    outbox: asyncio.Queue[str] = field(default_factory=asyncio.Queue)
    active: asyncio.Event = field(default_factory=asyncio.Event)
    closed: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def open(self) -> bool:
        return self.state != "done"


@dataclass
class Call:
    caller: str
    source: Literal["phone", "demo"]
    call_sid: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # Proves that a WebSocket belongs to a call Twilio really announced.
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    started_at: datetime = field(default_factory=_now)
    ended_at: datetime | None = None
    outcome: Outcome | None = None
    closing_line: str = ""
    turns: list[Turn] = field(default_factory=list)
    signals: dict[str, Signal] = field(default_factory=dict)
    assessment: Assessment | None = None
    model_risk: float = 0.0
    language: Language = "en"
    consult: Consult | None = None
    # What SafeRing is saying right now, before the sentence is finished.
    speaking: str = ""
    # The risk after each caller turn.
    risk_trace: list[float] = field(default_factory=list)
    high_ratings: int = 0
    # Model conversation. Append-only: thinking blocks are tied to the exact history.
    history: list[Any] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Lines waiting to be spoken to the caller that do not answer something they just said.
    outbox: asyncio.Queue[str] = field(default_factory=asyncio.Queue)
    on_change: Callable[[], None] = field(default=lambda: None, repr=False)

    @property
    def caller_turns(self) -> int:
        return sum(turn.speaker == "caller" for turn in self.turns)

    @property
    def risk(self) -> float:
        return max(score(list(self.signals.values())), self.model_risk)

    @property
    def verdict(self) -> Verdict:
        verdict = verdict_for(self.risk)
        if verdict is Verdict.UNKNOWN and self.assessment and self.assessment.ready:
            return Verdict.SAFE
        return verdict

    @property
    def consulting(self) -> bool:
        return self.consult is not None and self.consult.open

    def add_turn(
        self,
        speaker: Literal["caller", "agent", "person"],
        text: str,
        *,
        side: Side = "caller",
        relayed: bool = False,
        delay_ms: int | None = None,
    ) -> None:
        self.turns.append(Turn(speaker, text, _now(), side, relayed, delay_ms))
        self.on_change()

    def tell_caller(self, text: str, *, relayed: bool = False) -> None:
        self.add_turn("agent", text, relayed=relayed)
        self.outbox.put_nowait(text)

    def tell_person(self, text: str, *, relayed: bool = False) -> None:
        if self.consult:
            self.add_turn("agent", text, side="person", relayed=relayed)
            self.consult.outbox.put_nowait(text)

    def close_consult(self, result: Any, closing_line: str = "") -> None:
        """End the second call. Any closing line must be spoken by whoever calls this."""
        consult = self.consult
        if consult and consult.open:
            consult.result = result
            consult.closing_line = closing_line
            consult.state = "done"
            consult.active.set()  # also wakes up whoever waits for a first sign of life
            consult.closed.set()
            self.on_change()

    def add_signals(self, signals: list[Signal]) -> None:
        for signal in signals:
            self.signals.setdefault(signal.id, signal)

    def apply(self, assessment: Assessment) -> None:
        """Record a model assessment. It never lowers what the rules found.

        One "high" rating with no rule behind it only makes the call suspicious, so a single
        model mistake cannot hang up on a genuine caller. Saying "I'm from the bank" is not
        enough to back it up. A "high" rating sticks, while a "medium" one can be cleared by a
        good answer later in the call.
        """
        self.assessment = assessment
        self.high_ratings += assessment.risk == "high"
        backed_up = self.signals.keys() - {"authority_claim"}
        if self.high_ratings and (backed_up or self.high_ratings > 1):
            self.model_risk = 0.8
        elif self.high_ratings:
            self.model_risk = 0.5
        else:
            self.model_risk = 0.4 if assessment.risk == "medium" else 0.0

    def finish(self, outcome: Outcome) -> None:
        if self.outcome is None:
            self.outcome = outcome
            self.ended_at = _now()
            self.speaking = ""
            self.on_change()

    def summary(self) -> dict[str, Any]:
        assessment = self.assessment
        return {
            "id": self.id,
            "caller": self.caller,
            "source": self.source,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "outcome": self.outcome,
            "risk": self.risk,
            "verdict": self.verdict,
            "name": assessment.caller_name if assessment else None,
            "purpose": assessment.purpose if assessment else None,
            "consult": {
                "state": self.consult.state,
                "result": self.consult.result,
                "role": self.consult.person.role,
                "name": self.consult.person.name,
            }
            if self.consult
            else None,
        }

    def to_dict(self) -> dict[str, Any]:
        return self.summary() | {
            "ai_reason": self.assessment.reason if self.assessment else None,
            "speaking": self.speaking,
            "risk_trace": self.risk_trace,
            "signals": [
                {
                    "label": s.label,
                    "why": s.why,
                    "quote": s.quote,
                    "match": s.match,
                    "hard": s.hard,
                }
                for s in self.signals.values()
            ],
            "turns": [
                {
                    "speaker": t.speaker,
                    "text": t.text,
                    "at": t.at.isoformat(),
                    "side": t.side,
                    "relayed": t.relayed,
                    "delay_ms": t.delay_ms,
                }
                for t in self.turns
            ],
        }


class CallStore:
    def __init__(self) -> None:
        self._calls: OrderedDict[str, Call] = OrderedDict()
        self.owner_available = True
        self.version = 0
        self._changed = asyncio.Event()

    def touch(self) -> None:
        self.version += 1
        self._changed.set()
        self._changed = asyncio.Event()

    async def wait_for_change(self, version: int, timeout: float) -> None:
        """Return as soon as anything differs from the given version, or after the timeout."""
        if version == self.version:
            try:
                await asyncio.wait_for(self._changed.wait(), timeout)
            except TimeoutError:
                pass

    def add(self, call: Call) -> Call:
        self._calls[call.id] = call
        call.on_change = self.touch
        self.touch()
        while len(self._calls) > MAX_CALLS_KEPT:
            finished = next((c.id for c in self._calls.values() if c.outcome), None)
            if finished is None:
                break
            del self._calls[finished]
        return call

    def get(self, call_id: str) -> Call | None:
        return self._calls.get(call_id)

    def by_token(self, token: str) -> tuple[Call, Side] | None:
        """Find which phone call a WebSocket belongs to."""
        for call in self._calls.values():
            if secrets.compare_digest(token.encode(), call.token.encode()):
                return call, "caller"
            if call.consult and secrets.compare_digest(token.encode(), call.consult.token.encode()):
                return call, "person"
        return None

    def by_consult_sid(self, call_sid: str | None) -> Call | None:
        if not call_sid:
            return None
        return next(
            (c for c in self._calls.values() if c.consult and c.consult.call_sid == call_sid),
            None,
        )

    def by_sid(self, call_sid: str | None) -> Call | None:
        if not call_sid:
            return None
        return next((c for c in self._calls.values() if c.call_sid == call_sid), None)

    def active(self, source: str) -> int:
        return sum(c.source == source and c.outcome is None for c in self._calls.values())

    def newest_first(self) -> list[Call]:
        return list(reversed(self._calls.values()))
