"""Command line: `safering demo`, `serve`, `check` and `eval`."""

import argparse
import asyncio
import dataclasses
import json
import logging
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import aclosing
from pathlib import Path

import uvicorn
from dotenv import dotenv_values

from .app import create_app, create_practice_site, make_screener
from .calls import Call
from .config import ConfigError, Settings
from .evaluate import EvaluationStopped, as_text, evaluate
from .local import prepare
from .scenarios import SCENARIOS, Scenario
from .screener import Screener


async def run_scenario(scenario: Scenario, screener: Screener) -> Call:
    """Play a scripted call, including the second phone if it rings."""
    call = Call(caller=scenario.title, source="demo")
    screener.start(call)
    for who, text in scenario.steps:
        if call.outcome:
            break
        if who == "caller":
            await _drain(screener.respond(call, text))
        else:
            screener.person_answers(call)
            if who == "person":
                await _drain(screener.person_says(call, text))
            else:
                screener.person_presses(call, text)
    return call


async def _drain(tokens: AsyncGenerator[str]) -> None:
    async with aclosing(tokens):
        async for _ in tokens:
            pass


async def check(settings: Settings) -> bool:
    screeners = [make_screener(settings) for _ in SCENARIOS]
    calls = await asyncio.gather(*map(run_scenario, SCENARIOS, screeners))
    passed = 0
    for scenario, call in zip(SCENARIOS, calls, strict=True):
        ok = call.outcome is scenario.expected
        passed += ok
        print(
            f"{'PASS' if ok else 'FAIL'}  {scenario.title:<38} risk {call.risk:.2f}  "
            f"{call.outcome or 'still talking'}"
        )
    print(f"\n{passed} of {len(SCENARIOS)} scripted calls ended as expected.")
    return passed == len(SCENARIOS)


def load_env_file(path: Path) -> None:
    """Use the project's own settings, even if the computer has others with the same name.

    Another program's ANTHROPIC_API_KEY must not be used here by accident. Empty lines are ignored.
    """
    os.environ.update({name: value for name, value in dotenv_values(path).items() if value})


def main() -> None:
    parser = argparse.ArgumentParser(prog="safering", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("demo", "open the dashboard on this computer with simulated calls"),
        ("serve", "answer real phone calls through Twilio"),
        ("practice", "a public website with practice calls only, without phones or private data"),
        ("check", "run every scripted call and print the results"),
        ("eval", "measure accuracy on the labelled calls in a file"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument(
            "--brain", choices=("offline", "local", "claude"), help="override the .env"
        )
        if name in ("demo", "serve", "practice"):
            command.add_argument("--port", type=int, default=8000)
        if name == "practice":
            command.add_argument("--host", default="127.0.0.1", help="0.0.0.0 on a web server")
        if name == "eval":
            command.add_argument("--calls", type=Path, default=Path("evals/calls.jsonl"))
            command.add_argument(
                "--split", choices=("dev", "held_out", "held_out_2", "all"), default="held_out"
            )
            command.add_argument("--save", type=Path, help="also write the results as JSON")
    args = parser.parse_args()

    load_env_file(Path(".env"))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    try:
        settings = Settings.from_env()
        if args.brain:
            settings = dataclasses.replace(settings, brain=args.brain)
        if args.command == "serve" and settings.brain == "offline":
            raise ConfigError(
                "Real calls need an AI model: set SAFERING_BRAIN to local (free) or claude. With the "
                "rules alone, the owner's phone rang for 12 of 24 test scams."
            )
        if settings.brain == "local":
            prepare(settings.local_url, settings.local_model)
        if args.command == "check":
            sys.exit(0 if asyncio.run(check(settings)) else 1)
        if args.command == "eval":
            report = asyncio.run(evaluate(args.calls, args.split, lambda: make_screener(settings)))
            print(as_text(report))
            if args.save:
                args.save.write_text(json.dumps(report.to_dict(), indent=2) + "\n", "utf8")
            return
        if args.command == "practice":
            app = create_practice_site(settings)
        else:
            app = create_app(settings, phone=args.command == "serve")
    except ConfigError as error:
        sys.exit(f"Setup problem: {error}")
    except EvaluationStopped as error:
        sys.exit(f"Stopped: {error}")
    host = getattr(args, "host", "127.0.0.1")
    what = "practice calls" if args.command == "practice" else "dashboard"
    print(f"SafeRing {what}: http://127.0.0.1:{args.port} ({settings.brain} mode)", flush=True)
    uvicorn.run(app, host=host, port=args.port, log_level="warning", timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
