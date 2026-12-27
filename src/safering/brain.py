"""What every AI model must be able to do, and scripted replies that need none.

The real models are in local.py and claude.py.
"""

import re
from collections.abc import AsyncGenerator
from functools import lru_cache
from typing import Protocol

from .calls import Assessment, Call, Wish
from .lines import line
from .risk import EVERYDAY_SIGNS, Verdict, reports_a_problem


class Brain(Protocol):
    name: str

    def reply(self, call: Call, text: str) -> AsyncGenerator[str]:
        """Stream what the agent says next."""
        ...

    async def assess(self, call: Call) -> Assessment | None:
        """Judge the call so far. None means no judgement was possible."""
        ...

    async def interpret(self, call: Call, text: str) -> Wish | None:
        """Work out what the person who was rung wants. None means it could not be worked out."""
        ...


# "Ask him which branch it is", "tell her I'm coming", "tell them to call back".
_PASS_ON = re.compile(
    r"^(?:please |can you |could you |just )*"
    r"(?:(?P<verb>ask|tell) (?P<who>him|her|them|the caller)|(?P<ask>ask))\b[ ,:]*(?P<to>to )?",
    re.IGNORECASE,
)
_PASS_ON_HINDI = re.compile(
    r"^(?:उनसे|उससे|उन्हें|उसे|उनको|उसको|unse|usse|unhe|unko|usko) "
    r"(?:(?P<ask>पूछ|pooch|puch)|कह|बोल|बता|keh|kah|bol|bata)\S*[ ,]*(?:(?:कि|ki) )?",
    re.IGNORECASE,
)
_FIRST_PERSON = (
    (re.compile(r"\bi am\b|\bi'm\b", re.IGNORECASE), "they are"),
    (re.compile(r"\bi was\b", re.IGNORECASE), "they were"),
    (re.compile(r"\b(?:i|we)\b", re.IGNORECASE), "they"),
    (re.compile(r"\b(?:my|our)\b", re.IGNORECASE), "their"),
    (re.compile(r"\b(?:me|us)\b", re.IGNORECASE), "them"),
    (re.compile(r"\b(?:myself|ourselves)\b", re.IGNORECASE), "themselves"),
)


_QUESTION = re.compile(
    r"(?:and |so |but |ok(?:ay)?,? |well,? )*(?:what|which|who|whose|where|when|why|how|is|are|am|was|were|do|"
    r"does|did|can|could|will|would|has|have|had|should|may)\b",
    re.IGNORECASE,
)
_HINDI_QUESTION = re.compile(
    r"क्या|कौन|कहाँ|कहां|कब|क्यों|कैसे|कितन|किस|\b(?:kya|kaun|kahan?|kab|kyu\w*|kaise|kitn\w+|kis\w*)\b",
    re.IGNORECASE,
)
_ABOUT_THE_CALLER = re.compile(
    r"\b(?P<he>he|she)(?:'s| is| was)? (?:[\w']+ )?(?:call|work|phon|ring|want|tell|say|explain|from\b)|"
    r"^(?:for )?(?P<his>his|her) (?:\w+ )?(?:name|number|badge|designation|department|branch|office)\b",
    re.IGNORECASE,
)
_IRREGULAR = {"is": "are", "was": "were", "has": "have", "does": "do", "goes": "go"}
_KEEP = {"always", "sometimes", "perhaps", "this"}


def _speak_to(rest: str, he: str, him: str, his: str) -> str:
    """Turn "how he knows her" into "how you know her", for the caller who hears it."""

    def base(verb: str) -> str:
        if verb.lower() in _IRREGULAR:
            return _IRREGULAR[verb.lower()]
        if verb.lower().endswith("ies"):
            return verb[:-3] + "y"
        if re.search(r"(?:ch|sh|ss|x)es$", verb, re.IGNORECASE):
            return verb[:-2]
        if verb.lower().endswith("s") and not verb.lower().endswith("ss"):
            return verb if verb.lower() in _KEEP else verb[:-1]
        return verb

    rest = re.sub(
        rf"\b(is|was|has|does) {he}\b", lambda m: f"{base(m[1])} you", rest, flags=re.IGNORECASE
    )
    rest = re.sub(rf"\b{he}'s\b", "you are", rest, flags=re.IGNORECASE)
    rest = re.sub(rf"\b{he} (\w+)", lambda m: f"you {base(m[1])}", rest, flags=re.IGNORECASE)
    rest = re.sub(rf"\b{his} (?=\w)", "your ", rest, flags=re.IGNORECASE)
    # "him" is the caller. "her" is too, unless it comes before a word, which was handled above.
    return re.sub(rf"\b(?:{he}|{him})\b", "you", rest, flags=re.IGNORECASE)


# How the household speaks of the person who was called. It would tell the caller who is asking.
_RELATIVE = (
    r"\b(?:(?:your|the) (?:\w+),? {owner}|(?:my|our|their|his|her) (?:mother|mom|mum|mummy|father|dad|papa|grandmother|grandma|"
    r"grandfather|grandpa|aunt|aunty|uncle|parents?)(?:,? {owner})?)\b|"
    r"(?:मेर[ीे]|हमार[ीे]) (?:माँ|मां|मम्मी|माताजी|पिताजी|पिता|पापा|दादी|दादा|नानी|नाना)(?: {owner})?(?!\S)"
)


@lru_cache
def _relation(owner: str) -> re.Pattern[str]:
    return re.compile(_RELATIVE.format(owner=re.escape(owner)), re.IGNORECASE)


def hide_relation(call: Call, text: str, owner: str) -> str:
    """Turn "my mother" into her name, so the caller doesn't learn who is asking."""
    if call.consult and call.consult.person.role == "owner":
        return text  # The owner's own mother is somebody else.
    return _relation(owner).sub(owner, text)


def is_for_the_caller(call: Call, text: str) -> bool:
    """True for a plain "ask him" in the caller's language, which needs no AI to understand."""
    plain = _PASS_ON_HINDI if call.language == "hi" else _PASS_ON
    return bool(plain.match(text.strip()))


def plain_question(call: Call, text: str) -> str:
    """Pass a question on without AI. It never says who is asking."""
    said = text.strip().rstrip(".?!। ")
    if call.language == "hi":
        if match := _PASS_ON_HINDI.match(said):
            wish = "जानना" if match["ask"] else "बताना"
            return f"वे {wish} चाहते हैं कि {said[match.end() :]}।"
        if _HINDI_QUESTION.search(said) or text.strip().endswith("?"):
            return f'वे जानना चाहते हैं: "{said}?"'
        return f'उन्होंने कहा: "{said}।"'
    match = _PASS_ON.match(said)
    if not match:
        if _QUESTION.match(said) or text.strip().endswith("?"):
            return f'They\'d like to ask: "{said}?"'
        return f'They said: "{said}."'
    rest = said[match.end() :]
    who = (match["who"] or "").lower()
    # First "they", the caller, becomes "you". Only then "I", the person, becomes "they".
    if who == "him":
        rest = _speak_to(rest, "he", "him", "his")
    elif who == "her":
        rest = _speak_to(rest, "she", "her", "her")
    elif who:
        rest = _speak_to(rest, "they", "them", "their")
    elif about := _ABOUT_THE_CALLER.search(rest):
        # "Ask which branch he works in" can only mean the caller. "Ask how old she is" may not.
        he = (about["he"] or about["his"]).lower()
        rest = _speak_to(
            rest, *(("he", "him", "his") if he in ("he", "his") else ("she", "her", "her"))
        )
    for pattern, replacement in _FIRST_PERSON:
        rest = pattern.sub(replacement, rest)
    if match["to"]:
        return f"They'd like you to {rest}."
    if (match["verb"] or "ask").lower() == "tell":
        return f"They'd like you to know that {rest}."
    if rest.lower().startswith("for "):
        return f"They'd like to have {rest[4:]}."
    return f"They'd like to know {rest}."


def what_now(call: Call) -> str | None:
    """The question for a caller who reported a problem but not what they want done about it."""
    question = line("what_now", call.language)
    if call.verdict is Verdict.SUSPICIOUS or any(turn.text == question for turn in call.turns):
        return None
    said = [turn.text for turn in call.turns if turn.speaker == "caller"]
    return question if any(map(reports_a_problem, said)) else None


class OfflineBrain:
    """Scripted replies, so the whole flow can be run and tested for free."""

    name = "offline"
    _NAME = re.compile(
        r"\b(?:this is|i am|i'm|it's|my name is)\s+((?!calling|from|the|a|an|about)[A-Z][a-z]+)"
    )

    async def reply(self, call: Call, text: str) -> AsyncGenerator[str]:
        if question := what_now(call):
            reply = {call.language: question}
        elif call.caller_turns == 1:
            reply = {
                "en": "Thanks. May I have your name, and a little more about why you're calling?",
                "hi": "धन्यवाद। आपका नाम क्या है, और फ़ोन किस बारे में है?",
            }
        elif call.signals.keys() - EVERYDAY_SIGNS:
            reply = {
                "en": "Which office is this, and is there a public number I can check?",
                "hi": "यह कौन सा दफ़्तर है, और क्या कोई सार्वजनिक नंबर है जिसे मैं जाँच सकूँ?",
            }
        else:
            reply = {call.language: line("clear", call.language)}
        for word in reply[call.language].split(" "):
            yield word + " "

    async def assess(self, call: Call) -> Assessment | None:
        said = [turn.text for turn in call.turns if turn.speaker == "caller"]
        dodge = call.signals.get("evasive")
        why = [
            text for text in said[:2] if not (dodge and dodge.match in text.replace("\u2019", "'"))
        ]
        name = next((m.group(1) for text in said if (m := self._NAME.search(text))), None)
        return Assessment(
            risk="low",
            reason="Offline mode uses the scam rules only.",
            caller_name=name,
            purpose=why[-1][:90].rstrip(".!? ") if why else None,
            # Saying "I'm from the bank" is not suspicious until the caller wants something.
            ready=len(said) >= 2 and call.signals.keys() <= EVERYDAY_SIGNS,
        )

    async def interpret(self, call: Call, text: str) -> Wish | None:
        return Wish(action="ask", line=plain_question(call, text))
