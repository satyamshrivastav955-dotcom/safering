import asyncio
from contextlib import aclosing

import pytest

from safering.__main__ import run_scenario
from safering.app import make_screener
from safering.calls import MAX_CALLS_KEPT, Assessment, Call, CallStore, Outcome, Person, Wish
from safering.config import Settings
from safering.lines import LINES, SIGNS, describe_signs, detect_language, line
from safering.risk import RULES, Verdict
from safering.scenarios import SCENARIOS
from safering.screener import MAX_CALLER_TURNS, CallEnded, DialError, Screener, quick_choice

ASHA, MEERA = Person("owner", "Asha"), Person("guardian", "Meera")
FOLLOW_UP = line("follow_up", "en")


def rating(risk="low", ready=False):
    return Assessment(risk=risk, reason="test", caller_name=None, purpose=None, ready=ready)


class StubBrain:
    name = "stub"

    def __init__(self, *ratings, line="I see. Go on.", wish=None, delay=0.0):
        self.ratings = list(ratings)
        self.line = line
        self.wish = wish
        self.delay = delay

    async def reply(self, call, text):
        await asyncio.sleep(self.delay)
        yield self.line

    async def assess(self, call):
        return self.ratings.pop(0) if self.ratings else None

    async def interpret(self, call, text):
        return self.wish


def make(brain, guardian=None, **options):
    screener = Screener(CallStore(), brain, ASHA, guardian, **options)
    call = Call(caller="+910000000000", source="demo")
    screener.start(call)
    return screener, call


async def drain(tokens):
    async with aclosing(tokens):
        return "".join([token async for token in tokens])


def talk(screener, call, *lines):
    async def go():
        return [await drain(screener.respond(call, line)) for line in lines]

    return asyncio.run(go())


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.id)
def test_scripted_calls_end_as_expected(scenario):
    call = asyncio.run(run_scenario(scenario, make_screener(Settings())))
    assert call.outcome is scenario.expected


def test_model_cannot_clear_a_scam_the_rules_found():
    screener, call = make(StubBrain(rating("low", ready=True)))
    talk(screener, call, "This is the CBI. You are under digital arrest.")
    assert call.outcome is Outcome.SCAM_BLOCKED


def test_one_high_rating_alone_does_not_hang_up_but_a_second_does():
    screener, call = make(StubBrain(rating("high"), rating("high")))
    talk(screener, call, "Hello there.")
    assert call.outcome is None and call.verdict is Verdict.SUSPICIOUS
    talk(screener, call, "Hello again.")
    assert call.outcome is Outcome.SCAM_BLOCKED


def test_medium_rating_can_be_cleared_by_a_good_answer():
    screener, call = make(StubBrain(rating("medium"), rating("low", ready=True)))
    talk(screener, call, "Hello there.", "It's Rohan, about tomorrow's lab.")
    assert call.verdict is Verdict.SAFE and call.consult.person is ASHA


def test_nobody_is_rung_on_the_first_sentence():
    screener, call = make(StubBrain(rating(ready=True)))
    talk(screener, call, "It's Rohan, about tomorrow's lab.")
    assert call.outcome is None and call.consult is None


def test_message_is_taken_when_the_owner_is_unavailable():
    screener, call = make(StubBrain(rating(), rating(ready=True)))
    screener.store.owner_available = False
    talk(screener, call, "Hi, it's Rohan.", "It's about the lab.")
    assert call.outcome is Outcome.MESSAGE_TAKEN


def test_owner_is_never_rung_for_a_suspicious_caller():
    screener, call = make(StubBrain(*[rating("medium", ready=True)] * 4))
    talk(screener, call, *["Please put me through."] * 4)
    assert call.outcome is Outcome.MESSAGE_TAKEN and call.consult is None


def test_guardian_is_rung_for_a_suspicious_caller():
    screener, call = make(StubBrain(*[rating("medium")] * 3), MEERA)
    talk(screener, call, *["Please put me through."] * 3)
    assert call.outcome is None and call.consult.person is MEERA


def test_failed_assessments_never_connect_the_caller():
    screener, call = make(StubBrain())
    talk(screener, call, *["Hello."] * (MAX_CALLER_TURNS - 1))
    assert call.outcome is None
    talk(screener, call, "Hello.")
    assert call.outcome is Outcome.MESSAGE_TAKEN


def test_caller_always_has_a_question_to_answer():
    screener, call = make(StubBrain(rating(), line="Okay."))
    assert talk(screener, call, "Hello.") == [f"Okay. {FOLLOW_UP}"]


def test_caller_can_answer_a_question_before_being_put_on_hold():
    brain = StubBrain(*[rating(ready=True)] * 4, line="What is it about?")
    screener, call = make(brain)
    talk(screener, call, "Hi, it's Rohan here.", "It's about the lab.", "The one tomorrow.")
    assert call.consult is None
    talk(screener, call, "That's all.")
    assert call.consult.person is ASHA


def test_slow_replies_start_with_a_short_word():
    screener, call = make(StubBrain(rating(), line="Go on?", delay=0.1), ack_after=0.01)
    (heard,) = talk(screener, call, "Hello, it's Rohan calling.")
    assert heard == "I see. Go on?"
    assert call.turns[-1].text == heard and call.turns[-1].delay_ms < 100


def test_ended_calls_ignore_further_speech_and_actions():
    screener, call = make(StubBrain())
    screener.owner_action(call, Outcome.ENDED_BY_OWNER)
    turns = len(call.turns)
    assert talk(screener, call, "Hello?") == [""]
    assert len(call.turns) == turns
    with pytest.raises(CallEnded):
        screener.owner_action(call, Outcome.CONNECTED)


def test_store_drops_old_finished_calls_but_keeps_live_ones():
    store = CallStore()
    live = store.add(Call(caller="live", source="phone"))
    for number in range(MAX_CALLS_KEPT + 5):
        store.add(Call(caller=str(number), source="phone")).finish(Outcome.CALLER_LEFT)
    assert len(store.newest_first()) == MAX_CALLS_KEPT
    assert store.get(live.id) is live


# The second call


class Phones:
    """A pretend phone network that records what it was asked to do."""

    def __init__(self, fail=False):
        self.fail, self.briefs, self.dropped = fail, [], []

    async def ring(self, call, brief):
        if self.fail:
            raise DialError("no route")
        call.consult.call_sid = "CA-person"
        self.briefs.append(brief)

    async def drop(self, call_sid):
        self.dropped.append(call_sid)


def consulted(steps, *, brain=None, guardian=None, **options):
    """Screen a caller until someone is rung, then run the steps with everything in one loop."""

    async def go():
        phones = options.pop("phones", Phones())
        used = brain or StubBrain(rating(), rating(ready=True))
        screener, call = make(used, guardian, dialer=phones, **options)
        for text in ("Hello there, it's Priya.", "About the visit.", "Just connect me."):
            if not call.consulting:
                await drain(screener.respond(call, text))
        await asyncio.sleep(0)
        await steps(screener, call, phones)
        return call

    return asyncio.run(go())


def heard(call, side):
    return [t.text for t in call.turns if t.side == side and t.speaker == "agent"]


def test_question_and_answer_travel_between_the_two_calls():
    wish = Wish(action="ask", line="Which doctor is it with?")

    async def steps(screener, call, phones):
        assert "Priya" not in phones.briefs[0] and "no warning signs" in phones.briefs[0]
        screener.person_answers(call)
        assert await drain(screener.person_says(call, "Which doctor?")) == "Passing that on now."
        assert call.outbox.get_nowait() == "Which doctor is it with?"
        assert "One moment" in await drain(screener.respond(call, "Doctor Rao."))
        assert call.consult.outbox.get_nowait() == 'They said: "Doctor Rao."'
        # More of the same answer is passed on too, without repeating the thanks.
        assert await drain(screener.respond(call, "At four.")) == ""
        assert "At four." in call.consult.outbox.get_nowait()
        assert screener.person_presses(call, "1") == "Connecting you now."

    call = consulted(steps, brain=StubBrain(rating(), rating(ready=True), wish=wish))
    assert call.outcome is Outcome.CONNECTED and call.consult.result == "connect"


@pytest.mark.parametrize(
    ("digit", "outcome"),
    [("1", Outcome.CONNECTED), ("2", Outcome.DECLINED), ("3", Outcome.MESSAGE_TAKEN), ("9", None)],
)
def test_key_presses(digit, outcome):
    async def steps(screener, call, phones):
        screener.person_answers(call)
        screener.person_presses(call, digit)

    assert consulted(steps).outcome is outcome


def test_a_scam_during_the_second_call_ends_both_and_says_why():
    async def steps(screener, call, phones):
        screener.person_answers(call)
        await drain(screener.respond(call, "I'm calling from the bank. Read me the OTP now."))
        assert "asked for a code" in call.consult.outbox.get_nowait()

    call = consulted(steps)
    assert call.outcome is Outcome.SCAM_BLOCKED and call.consult.result == "over"


def test_codes_are_never_passed_to_the_caller():
    leak = Wish(action="ask", line="The code is 4829.")

    async def steps(screener, call, phones):
        screener.person_answers(call)
        for text in ("Tell him it's 4 8 2 9 1 6", "It's four eight two nine", "Tell him the code"):
            assert "won't pass it on" in await drain(screener.person_says(call, text))
        assert call.outbox.empty()

    call = consulted(steps, brain=StubBrain(rating(), rating(ready=True), wish=leak))
    assert not any("48" in text for text in heard(call, "caller"))


def test_the_caller_never_hears_who_is_asking():
    wish = Wish(action="ask", line="Meera wants to know which branch it is.")

    async def steps(screener, call, phones):
        screener.person_answers(call)
        await drain(screener.person_says(call, "Ask him which branch it is."))
        assert call.outbox.get_nowait() == "someone wants to know which branch it is."

    brain = StubBrain(*[rating("medium")] * 3, wish=wish)
    call = consulted(steps, brain=brain, guardian=MEERA)
    assert not any("Meera" in text for text in heard(call, "caller"))


def test_taking_a_suspicious_call_needs_a_key_press():
    async def steps(screener, call, phones):
        assert "suspicious caller" in phones.briefs[0]
        screener.person_answers(call)
        assert "press 1" in await drain(screener.person_says(call, "Yes, connect them."))
        assert call.outcome is None
        screener.person_presses(call, "1")

    call = consulted(steps, brain=StubBrain(*[rating("medium")] * 3), guardian=MEERA)
    assert call.outcome is Outcome.CONNECTED


def test_person_is_warned_when_the_caller_turns_suspicious():
    async def steps(screener, call, phones):
        screener.person_answers(call)
        await drain(screener.respond(call, "Is he there or not?"))
        assert "now looks suspicious" in call.consult.outbox.get_nowait()

    call = consulted(steps, brain=StubBrain(rating(), rating(ready=True), rating("medium")))
    assert call.consulting


@pytest.mark.parametrize("how", ["ignored", "voicemail", "silent", "failed"])
def test_caller_leaves_a_message_when_nobody_answers(how):
    async def steps(screener, call, phones):
        if how == "ignored":
            screener.person_gone(call)
        elif how == "voicemail":
            screener.person_answers(call)
            text = "The person is not available to take your call, please leave a message."
            assert await drain(screener.person_says(call, text)) == ""
        await asyncio.sleep(0.05)
        assert phones.dropped == ([] if how == "failed" else ["CA-person"])
        assert "pass on your message" in call.outbox.get_nowait()

    call = consulted(
        steps, phones=Phones(fail=how == "failed"), silent_for=0.01 if how == "silent" else 60
    )
    assert call.outcome is Outcome.MESSAGE_TAKEN and call.consult.result == "no_answer"


def test_hanging_up_stops_the_second_phone():
    async def steps(screener, call, phones):
        screener.caller_left(call)
        await asyncio.sleep(0.01)
        assert phones.dropped == ["CA-person"]

    assert consulted(steps).outcome is Outcome.CALLER_LEFT


@pytest.mark.parametrize(
    ("text", "choice"),
    [
        ("Yes.", "connect"),
        ("Okay, put her through please", "connect"),
        ("haan ji", "connect"),
        ("हाँ, बात कराओ", "connect"),
        ("No, hang up.", "decline"),
        ("नहीं", "decline"),
        ("Take a message.", "message"),
        ("okay", "unclear"),
        ("No, don't connect them", None),
        ("Yes, but ask her name first", None),
        ("Which branch?", None),
    ],
)
def test_short_answers(text, choice):
    assert quick_choice(text) == choice


# Languages


def test_fixed_lines_exist_in_both_languages():
    assert LINES["en"].keys() == LINES["hi"].keys()
    assert {rule.id for rule in RULES} == SIGNS["en"].keys() == SIGNS["hi"].keys()


def test_hindi_and_hinglish_callers_hear_hindi():
    assert detect_language("Main bank se bol raha hoon") == "hi"
    assert detect_language("नमस्ते") == "hi"
    assert detect_language("Hello, this is Priya") == "en"
    assert detect_language("Okay") is None
    screener, call = make(StubBrain())
    (said,) = talk(screener, call, "Main CBI se bol raha hoon, aapko giraftar kar lenge.")
    assert said == LINES["hi"]["scam_blocked"]


@pytest.mark.parametrize(
    ("spoken", "heard"),
    [
        ("Thanks, Neha. What is your account number?", f"Thanks, Neha. {FOLLOW_UP}"),
        ("Please tell me the OTP. And your card details?", FOLLOW_UP),
        ("I can't share any OTP. Who is calling?", "I can't share any OTP. Who is calling?"),
    ],
)
def test_no_ai_model_can_make_safering_ask_for_private_details(spoken, heard):
    screener, call = make(StubBrain(rating(), line=spoken))
    assert talk(screener, call, "Hello, this is Neha") == [heard]
    assert call.turns[-1].text == heard
    assert bool(call.notes) == (spoken != heard)


def test_naming_a_bank_is_never_enough_to_end_a_call():
    screener, call = make(StubBrain(rating("high")))
    talk(screener, call, "Hello, I'm calling from the bank branch on MG Road")
    assert call.outcome is None and call.verdict is Verdict.SUSPICIOUS


def test_one_small_sign_means_one_more_answer_before_the_owner_is_rung():
    lines = ["I'm calling from the bank branch", "Your cheque book is here", "Collect it any time"]
    screener, call = make(StubBrain(*[rating(ready=True)] * 3, line="Thank you."))
    talk(screener, call, *lines[:2])
    assert call.consult is None
    screener, call = make(StubBrain(*[rating(ready=True)] * 3, line="Thank you."))
    talk(screener, call, *lines)
    assert call.consult.person == ASHA


def test_the_first_demo_call_shows_the_guardian_questioning_the_caller():
    call = asyncio.run(run_scenario(SCENARIOS[0], make_screener(Settings())))
    assert call.consult.person.role == "guardian"
    heard = [turn.text for turn in call.turns if turn.relayed and turn.side == "caller"]
    assert heard == [
        "They'd like to know which bank you are calling from.",
        "They'd like you to know that they will call the bank themselves.",
    ]
    assert call.outcome is Outcome.SCAM_BLOCKED


def test_signs_read_as_one_sentence():
    signs = ["authority_claim", "evasive", "urgency"]
    assert describe_signs(signs, "en") == (
        "They say they are from a bank or a government office, they won't say who they are or "
        "why they are calling, and they are pushing for a quick decision"
    )
    assert " और " in describe_signs(signs[:2], "hi")
    assert "," not in describe_signs(signs[1:2], "en")


def test_a_reported_problem_is_never_the_last_word_before_the_owner_is_rung():
    clear = [rating("low", ready=True)] * 4
    screener, call = make(StubBrain(*clear, line="Okay."))
    talk(screener, call, "This is Ravi from the courier office.", "Your parcel is stuck here.")
    assert call.consult is None and call.verdict is Verdict.SAFE
    talk(screener, call, "You can collect it any time this week.")
    assert call.consult and call.consult.person is ASHA


def test_a_caller_without_a_problem_is_still_put_through_after_two_answers():
    screener, call = make(StubBrain(*[rating("low", ready=True)] * 2, line="Okay."))
    talk(screener, call, "This is Ravi from the library.", "The book you wanted is here.")
    assert call.consult and call.consult.person is ASHA


def test_a_problem_reported_late_still_gets_one_more_question():
    clear = [rating("low", ready=False)] * 2 + [rating("low", ready=True)] * 2
    screener, call = make(StubBrain(*clear, line="Okay."))
    talk(screener, call, "Hello?", "This is Ravi.", "Your parcel is stuck here.")
    assert call.consult is None
    talk(screener, call, "Please collect it this week.")
    assert call.consult


def test_after_saying_it_is_clear_the_question_does_not_contradict_that():
    screener, call = make(StubBrain(rating("low"), line=line("clear", "en")))
    (heard,) = talk(screener, call, "This is Ravi, I'm at your gate.")
    assert heard == f"{line('clear', 'en')} {line('anything_else', 'en')}"


def test_an_outdated_all_clear_is_not_shown_next_to_a_warning():
    screener, call = make(StubBrain(rating("low")), guardian=MEERA)
    talk(screener, call, "This is the courier office.")
    assert call.to_dict()["ai_reason"] == "test"
    talk(screener, call, "Please pay the charge on the link I send you.")
    assert call.verdict is Verdict.SUSPICIOUS and call.to_dict()["ai_reason"] is None
