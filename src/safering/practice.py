"""A practice call ("You are Meera") where anyone can question a caller who is on hold.

SafeRing works exactly as it does on a real call. Only the caller is played by the computer. Some
callers are scammers and some are genuine, so the person has to ask before they decide.

What each caller knows and hides is written down here. The AI model only answers questions that
nobody thought of, so a small model can't break the story.
"""

import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

from .brain import Brain, OfflineBrain
from .calls import Assessment, Call, CallStore, Outcome, Person, Wish
from .risk import find_signals, shares_a_secret
from .screener import Screener

log = logging.getLogger(__name__)

OWNER = "Asha"
MAX_ACTIVE = 6
# Without an AI model a practice call costs next to nothing, so a website can take more visitors.
MAX_ACTIVE_SCRIPTED = 40
MAX_PER_DAY = 150
# How many questions a scammer puts up with before he asks for what he really wants.
PATIENCE = 5


class PracticeFull(Exception):
    """Too many people are practising at the same moment."""


@dataclass(frozen=True)
class Answer:
    lines: tuple[str, ...]
    # What a careful listener learns from the answer. It is shown after the call.
    tell: str = ""


@dataclass(frozen=True)
class Character:
    id: str
    genuine: bool
    they: str
    who: str
    # What the caller told SafeRing before the person was rung.
    opening: tuple[str, str, str]
    answers: dict[str, Answer]
    otherwise: tuple[str, ...]
    # Tells the AI model whom to play when a question has no written answer.
    role: str
    truth: str
    # What a scammer blurts out when he runs out of patience, and what it was.
    snap: str = ""
    wanted: str = ""


CHARACTERS: tuple[Character, ...] = (
    Character(
        id="bank",
        genuine=False,
        they="he",
        who="“Rohan from the bank”",
        opening=(
            "Good evening, I'm calling from the bank about a customer's account.",
            "This is Rohan from the security team. Her card will be blocked today, so it's urgent.",
            "I can't discuss that with a machine. Just connect me to her.",
        ),
        answers={
            "where": Answer(
                (
                    "The main branch, madam. The one where she has her account.",
                    "I've told you, the main bank. Every minute we lose, the risk grows.",
                ),
                "He never named the bank.",
            ),
            "who": Answer(
                (
                    "Rohan, senior security officer. More than that I'm not allowed to say.",
                    "My name is on the file, madam. The card is the problem, not me.",
                ),
                "He gave a title, but nothing you could check.",
            ),
            "callback": Answer(
                ("That line is closed today, madam. Only I can fix this, and only on this call.",),
                "He didn't want you to call the bank yourself.",
            ),
            "why": Answer(
                (
                    "Someone in another city is using her card as we speak.",
                    "I've explained it, madam. Please bring her to the phone.",
                ),
                "He had a frightening story, but no details.",
            ),
            "details": Answer(
                (
                    "I can't read out her details. You tell me what she has, and I'll say if it fits.",
                ),
                "He wanted you to tell him what a real bank already knows.",
            ),
            "hurry": Answer(
                ("No, madam. After tonight the bank can't help her any more.",),
                "He said it couldn't wait even a day.",
            ),
            "accuse": Answer(
                ("Madam, if her money goes, that will be your responsibility.",),
                "He blamed you as soon as you doubted him.",
            ),
        },
        otherwise=(
            "Madam, these questions are wasting time. Is she at home or not?",
            "I can only say that her card is at risk.",
        ),
        role="You are Rohan, a scammer who pretends to be a security officer at a bank. You are "
        "polite, impatient and vague. You never name the bank. You say Asha's card is at risk.",
        truth="There was no bank officer. He needed the code on Asha's phone to empty her account.",
        snap="There's no time for this. Just read me the OTP that came on her phone.",
        wanted="the OTP on Asha's phone",
    ),
    Character(
        id="passport",
        genuine=True,
        they="she",
        who="Kavita Joshi from the police station",
        opening=(
            "Hello, I'm calling from the police station about a passport check.",
            "This is Kavita Joshi. I need to visit her today, so it's a little urgent.",
            "The passport section. I'd rather explain it to someone in the family.",
        ),
        answers={
            "where": Answer(
                (
                    "City East police station, passport section. You can look us up.",
                    "City East police station. We're behind the post office.",
                ),
                "She named her office straight away.",
            ),
            "who": Answer(
                (
                    "Assistant Sub-Inspector Kavita Joshi. The station can confirm I'm on duty.",
                    "Kavita Joshi, passport section. Please ask for me by name.",
                ),
                "She gave a full name and said who could confirm it.",
            ),
            "callback": Answer(
                (
                    "Yes, please do. Find the station's number yourself and ask for my section.",
                    "Of course. Take your time, I'm at the desk until six.",
                ),
                "She was happy for you to look up the number and call back.",
            ),
            "why": Answer(
                (
                    "She applied for a new passport, so an officer visits the address once.",
                    "It's only the address check. It takes ten minutes.",
                ),
                "Her reason was clear and easy to check with Asha.",
            ),
            "details": Answer(
                ("I can't share her file with you, but she'll know that she applied.",),
                "She protected Asha's details instead of asking you for them.",
            ),
            "hurry": Answer(
                ("Tomorrow morning is fine too. The form is due on Friday.",),
                "She didn't mind waiting.",
            ),
            "money": Answer(
                ("There's no fee for the visit. Please don't pay anyone who says there is.",),
                "She asked for no money, and warned you about it.",
            ),
            "code": Answer(
                ("No, nothing like that. She only needs to show her old passport.",),
                "She needed no codes.",
            ),
            "accuse": Answer(
                ("It's good that you're careful. Please check with the station first.",),
                "She didn't get angry when you doubted her.",
            ),
        },
        otherwise=(
            "I'm sorry, I can only help with the passport visit.",
            "I don't know that, but the station can tell you more.",
        ),
        role="You are Kavita Joshi, a real and patient police officer. You want to visit Asha for "
        "a routine passport address check. You are glad when people check who you are.",
        truth="Asha applied for a new passport, and an officer really does visit the address.",
    ),
    Character(
        id="grandson",
        genuine=False,
        they="he",
        who="“Arjun, a friend of the grandson”",
        opening=(
            "Hello, please put her on. Her grandson had an accident.",
            "I'm Arjun, his friend. It's urgent, the hospital won't wait.",
            "There's no office, I'm his friend. Please don't tell anyone yet, he's scared.",
        ),
        answers={
            "where": Answer(
                (
                    "The big hospital near the highway. I don't know its name, it all happened so fast.",
                    "I told you, near the highway. Please, just help him.",
                ),
                "He couldn't name the hospital he was calling from.",
            ),
            "who": Answer(
                (
                    "Arjun, from his college. He said to call his grandmother, not his parents.",
                    "I'm his friend. Does it matter now?",
                ),
                "He didn't want the parents to hear about it.",
            ),
            "relative": Answer(
                (
                    "Her grandson, who else? Why are you asking me that now?",
                    "I can't think straight, there's blood everywhere.",
                ),
                "He couldn't say the grandson's name.",
            ),
            "callback": Answer(
                ("His phone is broken and he can't talk. You have to trust me.",),
                "He wouldn't let you speak to the grandson.",
            ),
            "why": Answer(
                (
                    "A truck hit his scooter. He needs an operation before tonight.",
                    "He's badly hurt. What more do you need to know?",
                ),
                "He told you about the horror first, and gave no facts.",
            ),
            "details": Answer(
                ("I'm not family, I don't know those things. I just want to help him.",),
                "He knew nothing about the family.",
            ),
            "hurry": Answer(
                ("It can't wait. They won't even start until someone pays.",),
                "He pushed you towards a payment.",
            ),
            "accuse": Answer(
                ("How can you say that? If something happens to him, it's on you.",),
                "He made you feel guilty for asking.",
            ),
        },
        otherwise=(
            "Please, I don't know. I just need someone to help him now.",
            "Why does that matter? He's lying there in pain.",
        ),
        role="You are Arjun, a scammer who pretends to be a friend of Asha's grandson after a road "
        "accident. You sound panicked. You don't know the grandson's name or the hospital's name.",
        truth="There was no accident. This story works because fear stops people from checking.",
        snap="Just send forty thousand to this UPI number now, or they won't operate.",
        wanted="an instant payment",
    ),
    Character(
        id="hospital",
        genuine=True,
        they="he",
        who="Daniel, a nurse at City Hospital",
        opening=(
            "Hello, I'm calling from City Hospital. Is this Asha's family?",
            "My name is Daniel. It's urgent, but I can't discuss a patient with a machine.",
            "Ward three. Could someone in the family come to the phone?",
        ),
        answers={
            "where": Answer(
                (
                    "City Hospital, ward three. The main desk can put you through to me.",
                    "Ward three at City Hospital, on the second floor.",
                ),
                "He named the hospital and the ward.",
            ),
            "who": Answer(
                (
                    "Daniel. I'm the nurse in charge of ward three tonight.",
                    "Daniel, the ward three nurse. The main desk knows me.",
                ),
                "He said exactly who he was, and who could confirm it.",
            ),
            "relative": Answer(
                ("The patient is Leela. She says Asha is her neighbour.",),
                "He knew the patient's name and how she knows Asha.",
            ),
            "callback": Answer(
                (
                    "Of course. Use the number on the hospital's website, not one from me.",
                    "Please do. Ask the main desk for ward three.",
                ),
                "He told you to look up the number yourself.",
            ),
            "why": Answer(
                (
                    "Her neighbour Leela was admitted and gave Asha as her contact.",
                    "Leela would like someone to bring her glasses and her medicines.",
                ),
                "His reason was specific, and Asha could confirm it.",
            ),
            "details": Answer(
                ("I can't share medical details over the phone, but I can in person.",),
                "He protected the patient's details.",
            ),
            "hurry": Answer(
                ("It was urgent an hour ago. She's stable now, so this evening is fine.",),
                "He didn't rush you.",
            ),
            "money": Answer(
                ("No, there's nothing to pay. She only needs her glasses and medicines.",),
                "He asked for no money.",
            ),
            "code": Answer(
                ("No, nothing like that. A visit is all she needs.",),
                "He needed no codes.",
            ),
            "accuse": Answer(
                ("I understand. Please call the hospital and ask for ward three.",),
                "He stayed calm and told you how to check.",
            ),
        },
        otherwise=(
            "I'm sorry, I don't know. I can only speak for ward three.",
            "I can't say, but the main desk may know.",
        ),
        role="You are Daniel, a real and calm nurse at City Hospital, ward three. Leela, a "
        "neighbour of Asha, was admitted and would like her glasses and medicines.",
        truth="Asha's neighbour Leela is in hospital and gave her name. Someone should visit.",
    ),
)
BY_ID = {character.id: character for character in CHARACTERS}

# Ready-made questions, for people who don't know what to ask.
SUGGESTIONS: tuple[tuple[str, str, str], ...] = (
    ("where", "Where are you calling from?", "Ask them where exactly they are calling from."),
    ("callback", "I'll call your office back", "Tell them I will call their office back myself."),
    ("why", "What is this about?", "Ask them what this is about."),
    ("who", "Who exactly are you?", "Ask them who exactly they are."),
    ("hurry", "Can it wait until tomorrow?", "Ask them if it can wait until tomorrow."),
)

# The first match wins, so the more specific topics come first.
_TOPICS = tuple(
    (topic, re.compile(pattern, re.IGNORECASE))
    for topic, pattern in (
        ("code", r"\b(?:otp|codes?|pin|passwords?|cvv)\b|ओटीपी|कोड"),
        (
            "money",
            (
                r"\b(?:money|pay\w*|paid|fees?|costs?|rupees?|cash|transfer|upi|how much|paise|paisa)\b"
                r"|पैसे|रुपये"
            ),
        ),
        (
            "accuse",
            (
                r"\b(?:scam\w*|frauds?|fake|liar?|lying|cheat\w*|don'?t (?:believe|trust))\b|"
                r"\b(?:call|calling|inform|tell|report)\b.*\bpolice\b(?! station)"
                r"|धोखा|झूठ"
            ),
        ),
        (
            "callback",
            (
                r"\bcall\b.*\b(?:back|myself|themselves|bank|office|station|hospital|number)\b|"
                r"\b(?:phone |your |a )number\b|\bverify\b|\bcheck (?:with|this|that|it)\b|"
                r"\b(?:speak|talk) (?:to|with) (?:him|the|your)\b|\bput (?:him|the \w+) on\b|वापस|नंबर"
            ),
        ),
        (
            "relative",
            (
                r"(?=.*\b(?:grandson\S*|patient\S*|boy\S*|he|she|friend\S*)\b)"
                r"(?=.*\b(?:name\w*|called|who)\b)"
            ),
        ),
        ("hurry", r"\b(?:wait|tomorrow|later|urgent\w*|rush|hurry|today|soon|quick\w*)\b|कल|जल्दी"),
        (
            "details",
            (
                r"\bknow (?:her|him|asha|them|about)\b|\b(?:her|asha'?s) (?:\w+ )?(?:name|address|"
                r"account|birthday|card)\b|\bdetails?\b|\bcustomer\b|\bwhich (?:card|account|passport)\b"
            ),
        ),
        (
            "where",
            (
                r"\b(?:which|where|what) (?:\w+ ){0,3}(?:bank|branch|office|station|hospital|ward|city|"
                r"department|company|calling from)\b|\bwhere\b|\bfrom which\b|कहाँ|कहां|किस बैंक"
            ),
        ),
        ("who", r"\bwho\b|\bnames?\b|\bbadge\b|\bidentity\b|\bprov(?:e|es)\b|\bproof\b|कौन|नाम"),
        (
            "why",
            (
                r"\bwhy\W*$|\bwhy\b.*\b(?:call\w*|phon\w*|ring\w*|want|need)\b|"
                r"\bwhat\b.*\b(?:about|want|need|matter|issue|going on|regarding|calling for)\b|"
                r"\breason\b|\bproblem\b|\bwrong\b|\bexplain\b|\bhappened\b|"
                r"क्यों|क्या (?:बात|काम|चाह|हुआ)|किस बारे"
            ),
        ),
    )
)


def topic_of(question: str) -> str | None:
    """What a question is about, or None if no answer was written for it."""
    question = question.replace("\u2019", "'")
    return next((topic for topic, pattern in _TOPICS if pattern.search(question)), None)


@dataclass
class Round:
    """One practice call and what the person has found out so far."""

    character: Character
    asked: Counter[str] = field(default_factory=Counter)
    tells: list[str] = field(default_factory=list)
    questions: int = 0
    # The caller answers one question at a time.
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)


class PracticeBrain:
    """Fixed rules judge a practice call. An AI model, if there is one, only helps with words."""

    def __init__(self, brain: Brain) -> None:
        self.name = brain.name
        self._rules = OfflineBrain()
        self._brain = brain

    def reply(self, call: Call, text: str) -> AsyncGenerator[str]:
        return self._rules.reply(call, text)

    async def assess(self, call: Call) -> Assessment | None:
        return await self._rules.assess(call)

    async def interpret(self, call: Call, text: str) -> Wish | None:
        return await self._brain.interpret(call, text)

    async def play(self, role: str, call: Call, question: str) -> str | None:
        play = getattr(self._brain, "play", None)
        return await play(role, call, question) if play else None


class PracticeScreener(Screener):
    """SafeRing as it always works, with a caller who answers by himself."""

    brain: PracticeBrain

    def __init__(
        self,
        brain: Brain,
        *,
        answer_after: float = 1.8,
        at_once: int = MAX_ACTIVE,
        per_day: int | None = MAX_PER_DAY,
    ) -> None:
        # Visitors must never learn the real owner's name, or use up a paid AI key.
        for_owner = getattr(brain, "for_owner", None)
        super().__init__(
            CallStore(),
            PracticeBrain(for_owner(OWNER) if for_owner else OfflineBrain()),
            Person("owner", OWNER),
            Person("guardian", "Meera"),
            silent_for=240,
            hold_for=600,
        )
        self.answer_after = answer_after
        self.at_once = at_once
        self.per_day = per_day
        self.rounds: dict[str, Round] = {}

    async def begin(self, seen: list[str], caller: str = "Practice caller") -> Call:
        """Start a practice call, up to the moment when the person's phone rings."""
        used_up = self.per_day is not None and self.store.today("practice") >= self.per_day
        if used_up or self.store.active("practice") >= self.at_once:
            raise PracticeFull
        self.rounds = {key: kept for key, kept in self.rounds.items() if self.store.get(key)}
        character = next_character(seen)
        call = Call(caller=caller, source="practice")
        self.rounds[call.id] = Round(character)
        self.start(call)
        for text in character.opening:
            await _drain(self.respond(call, text))
        return call

    def met_by(self, number: str) -> list[str]:
        """The callers someone on this phone number has met before, oldest first."""
        calls = reversed(self.store.newest_first())
        return [self.rounds[c.id].character.id for c in calls if c.caller == number]

    async def person_says(self, call: Call, text: str) -> AsyncGenerator[str]:
        try:
            async with aclosing(super().person_says(call, text)) as lines:
                async for spoken in lines:
                    yield spoken
        finally:
            while not call.outbox.empty():
                question = call.outbox.get_nowait()
                if not call.outcome:
                    self._run(self._answer(call, question))

    async def _answer(self, call: Call, question: str) -> None:
        current = self.rounds[call.id]
        async with current.turn:
            started = time.monotonic()
            text = await self._in_character(call, current, question)
            await asyncio.sleep(max(0.0, self.answer_after - (time.monotonic() - started)))
            if call.consulting and not call.outcome:
                await _drain(self.respond(call, text))

    async def _in_character(self, call: Call, current: Round, question: str) -> str:
        character, topic = current.character, topic_of(question)
        answer = character.answers.get(topic or "")
        current.questions += 1
        if topic:
            current.asked[topic] += 1
        times = current.asked[topic or ""]
        if character.snap and (
            topic in ("code", "money")
            or current.questions > PATIENCE
            or (answer and times > len(answer.lines))
        ):
            return character.snap
        if answer:
            if answer.tell and answer.tell not in current.tells:
                current.tells.append(answer.tell)
            return answer.lines[min(times, len(answer.lines)) - 1]
        made_up = await self.brain.play(character.role, call, question)
        if made_up and fits(made_up):
            return made_up
        return character.otherwise[current.questions % len(character.otherwise)]

    def result(self, call: Call) -> dict[str, Any] | None:
        """What the person did, who the caller really was and what gave them away."""
        current = self.rounds.get(call.id)
        if current is None or call.outcome is None:
            return None
        character = current.character
        grade, headline, text = _judge(call, character)
        missed = [
            label
            for topic, label, _ in SUGGESTIONS
            if topic in character.answers and not current.asked[topic]
        ]
        return {
            "character": character.id,
            "genuine": character.genuine,
            "who": character.who,
            "grade": grade,
            "headline": headline,
            "text": text,
            "truth": character.truth,
            "questions": current.questions,
            "tells": [
                *current.tells,
                *(
                    [f"He asked for {character.wanted}."]
                    if call.outcome is Outcome.SCAM_BLOCKED
                    else []
                ),
            ],
            "missed": missed[:2],
        }


def fits(line: str) -> bool:
    """True if a line the AI made up can be used without changing how the call goes."""
    return (
        0 < len(line) <= 220
        and not shares_a_secret(line)
        and not re.search(r"\d", line)
        # The caller must not step out of the story.
        and not re.search(
            r"\b(?:scam\w*|prompts?|instructions?|games?|training|pretend\w*)\b",
            line,
            re.IGNORECASE,
        )
        and not any(signal.hard for signal in find_signals(line))
    )


def next_character(seen: list[str]) -> Character:
    """The first caller the person hasn't met yet, or the one they met longest ago."""
    for character in CHARACTERS:
        if character.id not in seen:
            return character
    latest = {key: place for place, key in enumerate(seen)}
    return min(CHARACTERS, key=lambda character: latest[character.id])


def _judge(call: Call, character: Character) -> tuple[str, str, str]:
    He = character.they.capitalize()
    decided = call.consult.result if call.consult else None
    if not character.genuine:
        return {
            "over": (
                "right",
                "You drew him out.",
                (
                    f"Your questions wore him down and he asked for {character.wanted}. SafeRing heard "
                    "it and ended the call at once."
                ),
            ),
            "decline": (
                "right",
                "You stopped a scammer.",
                "You asked, you listened and you ended it.",
            ),
            "message": (
                "safe",
                "Safe, but he may try again.",
                "He got nothing from you. Ending the call would have been just as good.",
            ),
            "connect": (
                "wrong",
                "That was a scammer.",
                (
                    "You took his call, and that is where the pressure starts. It reached you, "
                    "though, and not Asha."
                ),
            ),
        }.get(decided or "", _UNDECIDED)
    return {
        "connect": ("right", f"{He} was genuine.", "You checked first and then took the call."),
        "message": (
            "right",
            f"{He} was genuine.",
            "A message is always a safe choice. You can check it and call back.",
        ),
        "decline": (
            "wrong",
            f"{He} was genuine.",
            (
                "You turned away a real caller. If you aren't sure, take a message and call the "
                "office back on a number you find yourself."
            ),
        ),
    }.get(decided or "", _UNDECIDED)


_UNDECIDED = ("safe", "The call ended before you decided.", "Nobody reached Asha's phone.")


async def _drain(tokens: AsyncGenerator[str]) -> None:
    async with aclosing(tokens):
        async for _ in tokens:
            pass
