"""Checks the Claude requests against a fake server. No API key or money is used."""

import asyncio
import json
from contextlib import aclosing

import anthropic
import httpx2
import pytest

from safering.brain import OfflineBrain, plain_question
from safering.calls import Call
from safering.claude import ClaudeBrain
from safering.lines import line
from safering.risk import find_signals

FALLBACK_LINE = line("missed", "en")

HEAD = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-opus-5-6",
    "stop_sequence": None,
    "usage": {"input_tokens": 1, "output_tokens": 1},
}


def stream_of(text, stop="end_turn"):
    events = [
        {"type": "message_start", "message": HEAD | {"content": [], "stop_reason": None}},
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "signature_delta", "signature": "sig"},
        },
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 1},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 5},
        },
        {"type": "message_stop"},
    ]
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx2.Response(200, text=body, headers={"content-type": "text/event-stream"})


def message(text, stop="end_turn"):
    return httpx2.Response(
        200, json=HEAD | {"content": [{"type": "text", "text": text}], "stop_reason": stop}
    )


def brain_with(*responses, voice_model=""):
    requests, queue = [], list(responses)

    def handle(request):
        requests.append(json.loads(request.content))
        return queue.pop(0)

    client = anthropic.AsyncAnthropic(
        api_key="test",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handle)),
    )
    return ClaudeBrain("Asha", "claude-opus-5-6", voice_model, client), requests


async def listen(brain, call, text):
    async with aclosing(brain.reply(call, text)) as tokens:
        return "".join([token async for token in tokens])


def new_call():
    call = Call(caller="x", source="demo")
    call.add_turn("caller", "Hello")
    return call


def test_reply_streams_and_keeps_thinking_blocks_in_the_history():
    async def go():
        brain, requests = brain_with(stream_of("Who is this?"), stream_of("Thanks."))
        call = new_call()
        assert await listen(brain, call, "Hi") == "Who is this?"
        call.notes.append("The caller interrupted you.")
        assert await listen(brain, call, "<b>Rohan</b>") == "Thanks."
        return requests

    first, second = asyncio.run(go())
    assert first["model"] == "claude-opus-5-6" and first["fallbacks"] == "default"
    assert "thinking" not in first and first["output_config"] == {"effort": "low"}
    roles = [m["role"] for m in second["messages"]]
    assert roles == ["user", "assistant", "user", "system"]
    assert [b["type"] for b in second["messages"][1]["content"]] == ["thinking", "text"]
    assert second["messages"][2]["content"] == "<caller_speech>(b)Rohan(/b)</caller_speech>"


@pytest.mark.parametrize("status", [401, 429, 500])
def test_api_failure_becomes_a_spoken_fallback(status):
    async def go():
        error = {"type": "error", "error": {"type": "api_error", "message": "x"}}
        brain, _ = brain_with(httpx2.Response(status, json=error))
        call = new_call()
        return await listen(brain, call, "Hi"), call.history[-1]

    said, last = asyncio.run(go())
    assert said == FALLBACK_LINE
    assert last == {"role": "assistant", "content": FALLBACK_LINE}


def test_interrupted_reply_still_leaves_a_valid_history():
    async def go():
        brain, _ = brain_with(stream_of("Who is this?"))
        call = new_call()
        call.notes.append("note")
        async with aclosing(brain.reply(call, "Hi")) as tokens:
            await anext(tokens)
        return call.history

    history = asyncio.run(go())
    assert [m["role"] for m in history] == ["user", "system", "assistant"]


def test_assessment_is_parsed():
    answer = {
        "risk": "high",
        "reason": "Asked for a code.",
        "caller_name": None,
        "purpose": None,
        "ready": False,
    }

    async def go():
        brain, requests = brain_with(message(json.dumps(answer)))
        return await brain.assess(new_call()), requests[0]

    result, request = asyncio.run(go())
    assert result.model_dump() == answer
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["output_config"]["effort"] == "low"


@pytest.mark.parametrize(
    "response",
    [
        message("", stop="refusal"),
        message('{"risk": "hi', stop="max_tokens"),
        message("not json"),
        httpx2.Response(529, json={"type": "error", "error": {"type": "overloaded_error"}}),
    ],
    ids=["refusal", "cut off", "invalid", "overloaded"],
)
def test_unusable_assessment_is_ignored(response):
    async def go():
        brain, _ = brain_with(response)
        return await brain.assess(new_call())

    assert asyncio.run(go()) is None


def test_a_faster_model_can_be_used_for_replies_only():
    async def go():
        brain, requests = brain_with(
            stream_of("Who is this?"), message("not json"), voice_model="claude-haiku-5-5"
        )
        call = new_call()
        await listen(brain, call, "Hi")
        await brain.assess(call)
        return requests

    reply, assessment = asyncio.run(go())
    assert reply["model"] == "claude-haiku-5-5" and assessment["model"] == "claude-opus-5-6"
    assert reply["thinking"] == {"type": "disabled"} and "fallbacks" not in reply


def test_what_the_household_says_never_reaches_the_scam_check():
    async def go():
        brain, requests = brain_with(
            message('{"action": "ask", "line": "Which branch is it?"}'), message("not json")
        )
        call = new_call()
        call.add_turn("person", "Ask which branch", side="person")
        wish = await brain.interpret(call, "Ask which branch")
        await brain.assess(call)
        return wish, requests

    wish, (interpret, assess) = asyncio.run(go())
    assert (wish.action, wish.line) == ("ask", "Which branch is it?")
    assert "Ask which branch" in interpret["messages"][0]["content"]
    assert "Ask which branch" not in assess["messages"][0]["content"]


@pytest.mark.parametrize(
    ("said", "passed_on"),
    [
        ("Ask him which branch it is in.", "They'd like to know which branch it is in."),
        ("Ask her if I can come at five", "They'd like to know if they can come at five."),
        ("Which doctor is it?", 'They\'d like to ask: "Which doctor is it?"'),
        ("Ask which shop", "They'd like to know which shop."),
        ("Ask him for a number I can call", "They'd like to have a number they can call."),
        ("Tell him I'll check myself", "They'd like you to know that they'll check themselves."),
        ("Ask him how he knows her", "They'd like to know how you know her."),
        ("Ask her what she wants from us", "They'd like to know what you want from them."),
        ("Ask him where is he calling from", "They'd like to know where are you calling from."),
        ("Ask him if he's at his office", "They'd like to know if you are at your office."),
        (
            "Tell him he has the wrong number",
            "They'd like you to know that you have the wrong number.",
        ),
        (
            "Tell them we will be home at six",
            "They'd like you to know that they will be home at six.",
        ),
        ("Please tell her to call back", "They'd like you to call back."),
        ("Ask which branch he works in", "They'd like to know which branch you work in."),
        ("Ask why he can't tell me", "They'd like to know why you can't tell them."),
        ("Ask what he wants", "They'd like to know what you want."),
        ("Ask where she's calling from", "They'd like to know where you are calling from."),
        ("Ask his name", "They'd like to know your name."),
        ("Ask how old she is", "They'd like to know how old she is."),
        ("She has no card", 'They said: "She has no card."'),
        ("She has no card?", 'They\'d like to ask: "She has no card?"'),
    ],
)
def test_questions_are_passed_on_without_ai(said, passed_on):
    wish = asyncio.run(OfflineBrain().interpret(new_call(), said))
    assert wish.line == passed_on == plain_question(new_call(), said)


def test_requests_tokens_and_failures_are_counted():
    async def go():
        brain, _ = brain_with(stream_of("Who is this?"), message("not json"))
        call = new_call()
        await listen(brain, call, "Hi")
        await brain.assess(call)
        return brain.used

    used = asyncio.run(go())
    assert (used["requests"], used["failed"]) == (2, 1)
    assert used["input_tokens"] >= 1 and used["output_tokens"] >= 5


@pytest.mark.parametrize(
    ("said", "passed_on"),
    [
        ("उनसे पूछिए कि वे किस शाखा से हैं", "वे जानना चाहते हैं कि वे किस शाखा से हैं।"),
        ("Unse poocho ki parcel kisne bheja", "वे जानना चाहते हैं कि parcel kisne bheja।"),
        ("कौन सी शाखा?", 'वे जानना चाहते हैं: "कौन सी शाखा?"'),
        ("वो घर पर नहीं हैं", 'उन्होंने कहा: "वो घर पर नहीं हैं।"'),
    ],
)
def test_hindi_questions_are_passed_on_without_ai(said, passed_on):
    call = new_call()
    call.language = "hi"
    assert plain_question(call, said) == passed_on


def test_refusing_to_explain_is_not_taken_for_the_reason_of_the_call():
    async def purpose(*said):
        call = Call(caller="+911234567890", source="demo")
        for text in said:
            call.add_turn("caller", text)
            call.add_signals(find_signals(text))
        return (await OfflineBrain().assess(call)).purpose

    async def check():
        dodged = "I\u2019m sorry, I can\u2019t discuss that with a machine."
        assert await purpose("Good evening, I'm calling from the bank.", dodged) == (
            "Good evening, I'm calling from the bank"
        )
        assert await purpose(dodged) is None
        assert await purpose("Hello, this is Priya.", "It's about Tuesday.") == "It's about Tuesday"

    asyncio.run(check())
