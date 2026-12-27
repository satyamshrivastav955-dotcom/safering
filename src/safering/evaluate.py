"""Measures how SafeRing handles labelled calls it was not tuned on.

A scam only counts as stopped if SafeRing recognised it before the owner's phone rang: it ended the
call, or treated the caller as suspicious. A call that ran out of lines without a decision is
"undecided", which is not counted as a success. Scams caught a moment later, while the owner was
being asked, are reported separately.
"""

import asyncio
import json
from collections import Counter
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median, quantiles
from typing import Any

from .calls import Call, Outcome
from .risk import Verdict
from .screener import Screener

# The AI model is asked twice per turn, so keep the number of calls at once modest.
CALLS_AT_ONCE = 4


class EvaluationStopped(Exception):
    """Requests are failing, so carrying on would only produce meaningless numbers."""


@dataclass
class Report:
    split: str
    brain: str
    results: dict[str, Counter[str]] = field(
        default_factory=lambda: {"scam": Counter(), "genuine": Counter()}
    )
    mistakes: list[dict[str, str]] = field(default_factory=list)
    by_language: dict[str, Counter[str]] = field(default_factory=dict)
    delays_ms: list[int] = field(default_factory=list)
    used: Counter[str] = field(default_factory=Counter)
    # The full calls, for looking into mistakes. Not part of the saved summary.
    calls: dict[str, Call] = field(default_factory=dict)

    @property
    def scams(self) -> int:
        return self.results["scam"].total()

    @property
    def stopped(self) -> int:
        return self.results["scam"]["blocked"] + self.results["scam"]["flagged"]

    @property
    def genuine(self) -> int:
        return self.results["genuine"].total()

    @property
    def false_alarms(self) -> int:
        return self.results["genuine"]["blocked"] + self.results["genuine"]["flagged"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "split": self.split,
            "brain": self.brain,
            "scams": self.scams,
            "scams_stopped_before_owner_rang": self.stopped,
            "scam_results": dict(self.results["scam"]),
            "genuine": self.genuine,
            "false_alarms": self.false_alarms,
            "genuine_results": dict(self.results["genuine"]),
            "scams_by_language": {k: dict(v) for k, v in self.by_language.items()},
            "first_word_ms": self.speed(),
            "ai_usage": dict(self.used),
            "mistakes": self.mistakes,
        }

    def speed(self) -> dict[str, int] | None:
        if len(self.delays_ms) < 2:
            return None
        return {
            "median": round(median(self.delays_ms)),
            "slowest_tenth": round(quantiles(self.delays_ms, n=10)[-1]),
        }


async def play(lines: list[str], screener: Screener) -> tuple[Call, str]:
    call = Call(caller="evaluation", source="demo")
    screener.start(call)
    for text in lines:
        if call.outcome:
            break
        async with aclosing(screener.respond(call, text)) as tokens:
            async for _ in tokens:
                pass
    rang_owner = call.consult is not None and call.consult.person.role == "owner"
    if rang_owner:
        result = "owner rung"
    elif call.outcome is Outcome.SCAM_BLOCKED:
        result = "blocked"
    elif call.consult or call.verdict is Verdict.SUSPICIOUS:
        result = "flagged"
    else:
        result = "undecided"
    return call, result


async def evaluate(path: Path, split: str, make: Any) -> Report:
    rows = [json.loads(row) for row in path.read_text(encoding="utf8").splitlines() if row]
    rows = [row for row in rows if split in ("all", row["split"])]
    brain = make().brain
    limit = asyncio.Semaphore(getattr(brain, "calls_at_once", CALLS_AT_ONCE))
    report = Report(split, brain.name)

    async def run(row: dict[str, Any]) -> tuple[Call, str]:
        async with limit:
            screener = make()
            result = await play(row["lines"], screener)
            report.used += getattr(screener.brain, "used", Counter())
            return result

    # Try one call first, so a wrong key or an empty account costs nothing and is noticed at once.
    first = await run(rows[0])
    if report.used["failed"]:
        raise EvaluationStopped(
            f"{report.used['failed']} of {report.used['requests']} requests failed on the first "
            "call, so the other calls were not run. See the messages above."
        )
    played = [first, *await asyncio.gather(*map(run, rows[1:]))]
    for row, (call, result) in zip(rows, played, strict=True):
        label = row["label"]
        report.calls[row["id"]] = call
        report.results[label][result] += 1
        if label == "scam":
            report.by_language.setdefault(row["lang"], Counter())[result] += 1
        report.delays_ms += [t.delay_ms for t in call.turns if t.delay_ms is not None]
        wrong = result == "owner rung" if label == "scam" else result in ("blocked", "flagged")
        if wrong:
            late = call.outcome is Outcome.SCAM_BLOCKED and label == "scam"
            report.mistakes.append(
                {
                    "id": row["id"],
                    "label": label,
                    "kind": row["kind"],
                    "result": "caught while asking the owner" if late else result,
                }
            )
    return report


def as_text(report: Report) -> str:
    scam, genuine = report.results["scam"], report.results["genuine"]
    late = sum(m["result"].startswith("caught") for m in report.mistakes)
    rows = [
        f"{report.scams + report.genuine} calls, {report.split} set, {report.brain} mode",
        "",
        f"Scams stopped before the owner's phone rang: {report.stopped} of {report.scams}",
        f"  ended {scam['blocked']}, treated as suspicious {scam['flagged']}",
        f"  not recognised, but the owner was not rung either: {scam['undecided']}",
        f"  reached the owner {scam['owner rung']}, of which {late} were caught while asking them",
        f"Genuine callers treated as suspicious: {report.false_alarms} of {report.genuine}",
        f"  put to the owner {genuine['owner rung']}, undecided {genuine['undecided']}",
    ]
    if speed := report.speed():
        rows.append(
            f"First word after the caller stops: {speed['median']} ms typical, "
            f"{speed['slowest_tenth']} ms for the slowest tenth"
        )
    if report.used:
        rows.append("AI model: " + ", ".join(f"{k} {v}" for k, v in sorted(report.used.items())))
    if report.used["failed"]:
        rows.append("Some requests failed, so these results are not reliable.")
    rows += [
        f"  wrong: {m['id']} {m['label']} ({m['kind']}): {m['result']}" for m in report.mistakes
    ]
    return "\n".join(rows)
