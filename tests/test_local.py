"""Checks the free local AI against a pretend Ollama. No model is needed."""

import asyncio
import json
from contextlib import aclosing

import httpx2
import pytest

from safering import local
from safering.calls import Assessment, Call
from safering.config import ConfigError
from safering.lines import line
from safering.local import LocalBrain

RATING = {
    "caller_name": "null",
    "purpose": "card problem",
    "reason": "Asked for a code.",
    "risk": "high",
    "ready": False,
}


def rows(*pieces, **last):
    parts = [{"message": {"content": piece}, "done": False} for piece in pieces]
    parts.append({"message": {"content": ""}, "done": True, "prompt_eval_count": 7} | last)
    return "".join(json.dumps(part) + "\n" for part in parts)


def brain_with(*answers):
    requests, queue = [], list(answers)

    def handle(request):
        requests.append(json.loads(request.content))
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx2.Response) else httpx2.Response(200, text=answer)

    client = httpx2.AsyncClient(
        base_url="http://127.0.0.1:11434", transport=httpx2.MockTransport(handle)
    )
    return LocalBrain("Asha", "test-model", "", client), requests


def new_call(*said):
    call = Call(caller="x", source="demo")
    call.add_turn("agent", "Who is calling?")
    for text in said or ("Hello",):
        call.add_turn("caller", text)
    return call


async def listen(brain, call):
    async with aclosing(brain.reply(call, "")) as tokens:
        return "".join([token async for token in tokens])


def test_the_model_sees_what_was_really_said_on_the_callers_line():
    async def go():
        brain, requests = brain_with(rows("Which ", "office?", eval_count=3))
        call = new_call("<b>Bank</b>")
        call.add_turn("person", "Ask him which branch", side="person")
        call.notes.append("a note")
        return await listen(brain, call), requests[0], call.notes, brain.used

    said, request, notes, used = asyncio.run(go())
    assert said == "Which office?" and notes == []
    assert [m["role"] for m in request["messages"]] == ["system", "assistant", "user"]
    assert request["messages"][2]["content"].startswith(
        "<caller_speech>(b)Bank(/b)</caller_speech>\n"
    )
    assert used == {"requests": 1, "input_tokens": 7, "output_tokens": 3}


def test_a_rambling_reply_is_cut_after_two_sentences():
    async def go():
        brain, _ = brain_with(rows("Thank you.", " Who is this?", " Also,", " tell me more."))
        return await listen(brain, new_call())

    assert asyncio.run(go()) == "Thank you. Who is this?"


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(500, text="{}"),
        httpx2.ConnectError("Ollama is closed"),
        '{"error": "out of memory"}\n',
        rows(""),
    ],
    ids=["server error", "not running", "error in the stream", "empty"],
)
def test_a_failure_becomes_a_spoken_fallback(answer):
    async def go():
        brain, _ = brain_with(answer)
        return await listen(brain, new_call())

    assert asyncio.run(go()) == line("missed", "en")


def test_the_rating_is_read_and_empty_words_become_nothing():
    async def go():
        brain, requests = brain_with(rows(json.dumps(RATING)))
        call = new_call("Read me the code")
        call.add_turn("person", "Ask which branch", side="person")
        return await brain.assess(call), requests[0]

    rating, request = asyncio.run(go())
    assert (rating.risk, rating.caller_name, rating.ready) == ("high", None, False)
    assert request["format"] == local.ASSESS_FORMAT
    assert "Ask which branch" not in request["messages"][1]["content"]


@pytest.mark.parametrize(
    "text", ['{"risk": "hi', "[]", json.dumps(RATING | {"risk": "none"}), httpx2.ReadTimeout("x")]
)
def test_an_unusable_rating_is_ignored_and_counted(text):
    async def go():
        brain, _ = brain_with(text if isinstance(text, Exception) else rows(text))
        return await brain.assess(new_call()), brain.used["failed"]

    assert asyncio.run(go()) == (None, 1)


def test_the_caller_hears_the_reply_before_the_check_starts():
    async def go():
        brain, requests = brain_with(rows("Who is this?"), rows(json.dumps(RATING)))
        call = new_call()
        # The screener starts the check first. The reply must still win.
        checking = asyncio.create_task(brain.assess(call))
        said = await listen(brain, call)
        return said, await checking, requests

    said, rating, requests = asyncio.run(go())
    assert said == "Who is this?" and rating.risk == "high"
    assert ["format" in request for request in requests] == [False, True]


def test_an_interrupted_reply_frees_the_model_for_the_next_one():
    async def go():
        brain, _ = brain_with(rows("One", " two", " three."), rows("Next?"))
        async with aclosing(brain.reply(new_call(), "")) as tokens:
            await anext(tokens)
        waiting = asyncio.create_task(brain.assess(new_call()))
        await asyncio.sleep(0)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        async with asyncio.timeout(2):
            return await listen(brain, new_call())

    assert asyncio.run(go()) == "Next?"


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx2.ConnectError("closed"), "not running"),
        (httpx2.Response(404), "ollama pull test-model"),
        (httpx2.Response(500), "could not load"),
    ],
)
def test_setup_problems_are_explained(monkeypatch, answer, message):
    def post(*args, **options):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(local.httpx2, "post", post)
    with pytest.raises(ConfigError, match=message):
        local.prepare("http://127.0.0.1:11434", "test-model")


def test_the_model_is_kept_loaded(monkeypatch):
    async def go():
        brain, requests = brain_with(httpx2.ReadTimeout("busy"), rows())
        monkeypatch.setattr(local, "KEEP_LOADED_EVERY", 0)
        task = asyncio.create_task(brain.keep_ready())
        while len(requests) < 2:
            await asyncio.sleep(0)
        task.cancel()
        return requests[0]

    request = asyncio.run(go())
    assert request["messages"] == [] and request["options"] == local.OPTIONS


def test_a_clear_caller_is_not_asked_more_questions():
    async def go():
        brain, requests = brain_with()
        call = new_call("This is Neha", "Your report is ready")
        call.apply(Assessment(**RATING | {"risk": "low", "ready": True}))
        return await listen(brain, call), requests

    assert asyncio.run(go()) == ("Thank you, that's clear.", [])


@pytest.mark.parametrize(
    ("said", "seen", "goal"),
    [
        (["Hello"], None, "why"),
        (["Hello", "Hi"], {"purpose": None}, "why"),
        (["Hello", "Your parcel is here"], {"caller_name": None}, "who"),
        (["Neha here", "Your report is ready"], {"caller_name": "Neha"}, "detail"),
        (["Neha here", "This is my new number"], {"caller_name": "Neha"}, "detail"),
        (["Neha here", "Hurry up"], {"risk": "medium"}, "callback"),
        (["Neha here", "Hurry up", "Now"], {"risk": "medium"}, "office"),
    ],
)
def test_code_chooses_what_to_ask(said, seen, goal):
    call = new_call(*said)
    if seen:
        call.apply(Assessment(**RATING | {"risk": "low"} | seen))
    assert local._goal(call) == goal


def test_a_very_long_call_still_fits_and_keeps_the_newest_words():
    call = new_call(*["word " * 1000] * 9, "the newest words")
    text = local._transcript(call)
    assert len(text) < local.MAX_TRANSCRIPT + 500 and "the newest words" in text


def test_stray_chinese_words_are_never_spoken():
    async def go():
        brain, _ = brain_with(rows("Which cyber", "细胞", " office?"))
        return await listen(brain, new_call())

    assert asyncio.run(go()) == "Which cyber office?"


@pytest.mark.parametrize(
    ("pieces", "heard"),
    [
        (["Who is this?", " And what"], "Who is this?"),
        (["क्या आप फ़ोन कर", "क"], line("missed", "en")),
    ],
)
def test_a_sentence_that_was_cut_off_is_never_spoken(pieces, heard):
    async def go():
        brain, _ = brain_with(rows(*pieces, done_reason="length"))
        return await listen(brain, new_call())

    assert asyncio.run(go()) == heard


@pytest.mark.parametrize(
    ("said", "written", "passed_on"),
    [
        ("Which shop?", "They'd like to know which shop.", "They'd like to know which shop."),
        (
            "What did my mother Asha order?",
            "They'd like to know what my mother Asha ordered.",
            "They'd like to know what Asha ordered.",
        ),
        (
            "Why call my mother?",
            "They'd like to know why you called your mother Asha.",
            "They'd like to know why you called Asha.",
        ),
        ("Can I come?", "Can I come?", 'They\'d like to ask: "Can I come?"'),
        ("Which shop?", None, 'They\'d like to ask: "Which shop?"'),
    ],
)
def test_the_caller_is_not_told_who_is_asking(said, written, passed_on):
    async def go():
        brain, _ = brain_with(rows(json.dumps({"action": "ask", "line": written})))
        return await brain.interpret(new_call(), said)

    assert asyncio.run(go()).line == passed_on


def test_an_earlier_question_is_never_passed_on_again_by_mistake():
    async def go():
        copied = "They'd like to know which shop."
        brain, _ = brain_with(rows(json.dumps({"action": "ask", "line": copied})))
        call = new_call()
        call.add_turn("agent", copied, relayed=True)
        return await brain.interpret(call, "My mother never ordered anything.")

    assert asyncio.run(go()).line == 'They said: "Asha never ordered anything."'


def test_a_question_in_another_language_is_translated():
    async def go():
        brain, _ = brain_with(
            rows(json.dumps({"action": "ask", "line": "They'd like to know which bank it is."}))
        )
        return await brain.interpret(new_call(), "Unse poocho kaun sa bank hai")

    assert asyncio.run(go()).line == "They'd like to know which bank it is."


def test_a_plain_ask_him_needs_no_model():
    async def go():
        brain, requests = brain_with()
        call = new_call()
        english = await brain.interpret(call, "Ask him if my mother Asha knows him")
        call.language = "hi"
        hindi = await brain.interpret(call, "उनसे कहिए मेरी माँ घर पर नहीं हैं")
        return english, hindi, requests

    english, hindi, requests = asyncio.run(go())
    assert (english.action, english.line) == ("ask", "They'd like to know if Asha knows you.")
    assert hindi.line == "वे बताना चाहते हैं कि Asha घर पर नहीं हैं।"
    assert requests == []


def test_unknown_caller_is_not_shown_as_a_name():
    assert local._clean("Unknown caller") is None and local._clean(" Neha ") == "Neha"


def test_a_reported_problem_is_met_with_one_fixed_question():
    async def go():
        brain, requests = brain_with(rows("Which office is that?"))
        call = new_call("Your parcel is stuck at the airport.")
        first = await listen(brain, call)
        assert not requests  # a fixed line needs no model, so it is spoken at once
        call.add_turn("agent", first)
        call.add_turn("caller", "It has to be cleared.")
        return first, await listen(brain, call)

    first, second = asyncio.run(go())
    assert first == line("what_now", "en") and second == "Which office is that?"
