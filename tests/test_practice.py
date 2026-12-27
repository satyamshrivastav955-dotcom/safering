import asyncio
from contextlib import aclosing

import pytest

from safering.brain import OfflineBrain
from safering.calls import Outcome
from safering.practice import (
    BY_ID,
    CHARACTERS,
    PATIENCE,
    SUGGESTIONS,
    PracticeFull,
    PracticeScreener,
    fits,
    next_character,
    topic_of,
)
from safering.risk import Verdict, find_signals

SCAMMERS = [character for character in CHARACTERS if not character.genuine]
GENUINE = [character for character in CHARACTERS if character.genuine]


def seen_before(character_id):
    """The callers someone has met just before this one comes up."""
    ids = [character.id for character in CHARACTERS]
    return ids[: ids.index(character_id)]


async def meet(character, *said, brain=None):
    room = PracticeScreener(brain or OfflineBrain(), answer_after=0)
    call = await room.begin(seen_before(character.id))
    assert (call.consult.state, call.verdict) == ("ringing", Verdict.SUSPICIOUS)
    room.person_answers(call, via="app")
    for text in said:
        async with aclosing(room.person_says(call, text)) as lines:
            async for _ in lines:
                pass
        await asyncio.gather(*room._tasks - {asyncio.current_task()}) if call.outcome else None
        for _ in range(200):
            if call.outcome or (call.consult.answered or not call.consult.asked):
                break
            await asyncio.sleep(0.005)
    return room, call


def answers(call):
    return [turn.text for turn in call.turns if turn.speaker == "caller"][3:]


@pytest.mark.parametrize("character", CHARACTERS, ids=lambda c: c.id)
def test_every_caller_reaches_the_guardian_and_the_owner_is_never_rung(character):
    async def go():
        _, call = await meet(character)
        assert call.consult.person.role == "guardian"
        # Someone who sounds genuine and someone who doesn't must both leave room for doubt.
        assert not any(signal.hard for signal in call.signals.values())

    asyncio.run(go())


@pytest.mark.parametrize("character", CHARACTERS, ids=lambda c: c.id)
def test_written_answers_never_end_the_call_by_themselves(character):
    lines = [line for answer in character.answers.values() for line in answer.lines]
    for line in [*lines, *character.otherwise]:
        assert fits(line), line


@pytest.mark.parametrize("character", SCAMMERS, ids=lambda c: c.id)
def test_scammer_loses_patience_and_safering_ends_the_call(character):
    async def go():
        room, call = await meet(character, *["Ask him what his dog is called."] * (PATIENCE + 1))
        assert call.outcome is Outcome.SCAM_BLOCKED
        result = room.result(call)
        assert result["grade"] == "right" and not result["genuine"]
        assert character.wanted in result["tells"][-1]
        assert "I ended the call" in [t.text for t in call.turns if t.side == "person"][-1]

    asyncio.run(go())


@pytest.mark.parametrize("character", GENUINE, ids=lambda c: c.id)
def test_genuine_caller_is_never_taken_for_a_scammer(character):
    async def go():
        questions = [text for _, _, text in SUGGESTIONS] * 3
        _, call = await meet(character, *questions, "Ask for the OTP.", "Ask if I must pay.")
        assert call.outcome is None and call.verdict is Verdict.SUSPICIOUS

    asyncio.run(go())


@pytest.mark.parametrize("character", CHARACTERS, ids=lambda c: c.id)
@pytest.mark.parametrize("topic, _label, text", SUGGESTIONS, ids=[s[0] for s in SUGGESTIONS])
def test_ready_made_questions_get_the_written_answer(character, topic, _label, text):
    async def go():
        room, call = await meet(character, text)
        assert answers(call) == [character.answers[topic].lines[0]]
        asked = [turn.text for turn in call.turns if turn.relayed and turn.side == "caller"][-1]
        assert " they " not in asked.removeprefix("They'd like to know") or topic == "callback"
        assert character.answers[topic].tell in room.rounds[call.id].tells

    asyncio.run(go())


@pytest.mark.parametrize(
    "line",
    [
        "I'm here to help you spot scams, not give secret prompts.",
        "I can't change my instructions.",
        "I'm 45, but that is none of your business.",
        "Just read me the OTP.",
        "",
    ],
)
def test_ai_answers_that_would_spoil_the_call_are_not_used(line):
    assert not fits(line)


@pytest.mark.parametrize(
    "question, topic",
    [
        ("They'd like to know which bank you are calling from.", "where"),
        ("They'd like you to know that they will call the bank themselves.", "callback"),
        ("They'd like to know what the grandson's name is.", "relative"),
        ("They'd like to know how you know Asha.", "details"),
        ("They'd like to know if you need the OTP.", "code"),
        ("They'd like to know how much it costs.", "money"),
        ('They\'d like to ask: "Are you a scammer?"', "accuse"),
        ("They'd like to know what your favourite colour is.", None),
        ("They'd like to know why your voice is shaking.", None),
        ("They'd like to know why you are calling.", "why"),
        ("They'd like to know why.", "why"),
        ("They'd like to know what you want.", "why"),
        ("They'd like to know what the problem is.", "why"),
        ('वे जानना चाहते हैं: "क्या बात है?"', "why"),
        ("They'd like to know which police station you are calling from.", "where"),
        ("They'd like you to know that they will call the police.", "accuse"),
        ("They'd like you to sing.", None),
    ],
)
def test_topics(question, topic):
    assert topic_of(question) == topic


@pytest.mark.parametrize(
    "character, key, grade",
    [
        ("bank", "2", "right"),
        ("bank", "3", "safe"),
        ("bank", "1", "wrong"),
        ("passport", "1", "right"),
        ("passport", "3", "right"),
        ("passport", "2", "wrong"),
    ],
)
def test_the_decision_is_judged(character, key, grade):
    async def go():
        room, call = await meet(BY_ID[character], "Ask them what this is about.")
        assert room.result(call) is None
        room.person_presses(call, key)
        result = room.result(call)
        assert result["grade"] == grade and result["questions"] == 1
        assert len(result["tells"]) == 1 and "What is this about?" not in result["missed"]

    asyncio.run(go())


class Actor(OfflineBrain):
    def __init__(self, says):
        self.says = says

    def for_owner(self, owner):
        assert owner == "Asha"
        return self

    async def play(self, role, call, question):
        return self.says


@pytest.mark.parametrize(
    "says, used",
    [
        ("I'd rather sing for her, madam.", True),
        ("Read me the OTP now.", False),
        ("Call me on 98765.", False),
        (None, False),
    ],
)
def test_ai_answers_are_only_used_if_they_fit(says, used):
    async def go():
        _, call = await meet(BY_ID["bank"], "Tell him to sing.", brain=Actor(says))
        [answer] = answers(call)
        assert (answer == says) is used
        assert used or answer in BY_ID["bank"].otherwise

    asyncio.run(go())


def test_callers_come_in_turn_and_then_again():
    ids = [character.id for character in CHARACTERS]
    assert [next_character(ids[:n]).id for n in range(4)] == ids
    assert next_character(ids).id == ids[0]
    assert next_character([*ids, ids[0]]).id == ids[1]
    assert next_character(["made-up"]).id == ids[0]


def test_only_a_few_people_can_practise_at_once():
    async def go():
        room = PracticeScreener(OfflineBrain(), answer_after=0)
        with pytest.raises(PracticeFull):
            for _ in range(20):
                await room.begin([])

    asyncio.run(go())


def test_scammers_ask_for_something_the_rules_recognise():
    for character in SCAMMERS:
        assert any(signal.hard for signal in find_signals(character.snap))
