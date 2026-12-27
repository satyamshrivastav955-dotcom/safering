import asyncio
import json
import os
from collections import Counter

import pytest

from safering.__main__ import load_env_file
from safering.app import make_screener
from safering.config import ConfigError, Settings
from safering.evaluate import EvaluationStopped, evaluate

LINES = {
    "blocked": ["This is the CBI. You are under digital arrest."],
    "owner rung": ["Hello, I'm Tina from the shop.", "Your order is ready to collect."],
    "undecided": ["Hello there, how are you?"],
}


def calls_file(tmp_path, *rows):
    path = tmp_path / "calls.jsonl"
    path.write_text(
        "".join(
            json.dumps(
                {
                    "id": f"c{number}",
                    "split": "held_out",
                    "label": label,
                    "kind": "x",
                    "lang": "en",
                    "lines": LINES[kind],
                }
            )
            + "\n"
            for number, (label, kind) in enumerate(rows)
        ),
        "utf8",
    )
    return path


def test_an_undecided_scam_is_not_counted_as_stopped(tmp_path):
    path = calls_file(tmp_path, ("scam", "blocked"), ("scam", "owner rung"), ("scam", "undecided"))
    report = asyncio.run(evaluate(path, "held_out", lambda: make_screener(Settings())))
    assert (report.scams, report.stopped) == (3, 1)
    assert report.results["scam"] == {"blocked": 1, "owner rung": 1, "undecided": 1}


def test_a_blocked_genuine_caller_is_a_false_alarm(tmp_path):
    path = calls_file(tmp_path, ("genuine", "blocked"), ("genuine", "owner rung"))
    report = asyncio.run(evaluate(path, "held_out", lambda: make_screener(Settings())))
    assert (report.genuine, report.false_alarms) == (2, 1)


def test_evaluation_stops_after_one_call_when_requests_fail(tmp_path):
    started = []

    class BrokenBrain:
        name = "broken"

        def __init__(self):
            self.used = Counter()

        async def reply(self, call, text):
            started.append(text)
            self.used.update(requests=1, failed=1)
            yield "Sorry?"

        async def assess(self, call):
            return None

    path = calls_file(tmp_path, *[("scam", "undecided")] * 5)
    with pytest.raises(EvaluationStopped):
        asyncio.run(
            evaluate(path, "held_out", lambda: make_screener(Settings(), brain=BrokenBrain()))
        )
    assert len(started) == 1


def test_project_settings_win_over_settings_from_other_programs(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-another-program")
    monkeypatch.setenv("OWNER_NAME", "Asha")
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=project-key\nOWNER_NAME=\n", "utf8")
    load_env_file(env)
    assert os.environ["ANTHROPIC_API_KEY"] == "project-key"
    assert os.environ["OWNER_NAME"] == "Asha"


def test_claude_without_a_key_is_refused_with_a_clear_message(monkeypatch, tmp_path):
    for name in [name for name in os.environ if name.startswith("ANTHROPIC_")]:
        monkeypatch.delenv(name)
    # Keep the test away from any sign-in saved on this computer.
    for name in ("HOME", "USERPROFILE", "APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        make_screener(Settings(brain="claude"))


def test_a_model_on_one_graphics_card_gets_one_call_at_a_time(tmp_path):
    now, most = 0, 0

    class OneAtATime:
        name = "local"
        calls_at_once = 1

        async def reply(self, call, text):
            nonlocal now, most
            now += 1
            most = max(most, now)
            await asyncio.sleep(0.01)
            now -= 1
            yield "Sorry?"

        async def assess(self, call):
            return None

    path = calls_file(tmp_path, *[("scam", "undecided")] * 5)
    asyncio.run(evaluate(path, "held_out", lambda: make_screener(Settings(), brain=OneAtATime())))
    assert most == 1
