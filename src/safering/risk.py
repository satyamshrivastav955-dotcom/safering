"""Rule-based scam signals.

The rules run on every caller turn before any AI model does. They are fast, explainable and
cannot be talked out of a finding: the AI model may raise the risk but never lower it.
"""

import re
from dataclasses import dataclass
from enum import StrEnum

SUSPICIOUS_AT = 0.35
SCAM_AT = 0.60
# Soft signals alone can make a call suspicious, never a confirmed scam.
SOFT_ONLY_CAP = 0.50


class Verdict(StrEnum):
    UNKNOWN = "unknown"
    SAFE = "safe"
    SUSPICIOUS = "suspicious"
    SCAM = "scam"


@dataclass(frozen=True)
class Rule:
    id: str
    label: str
    why: str
    hard: bool
    pattern: re.Pattern[str]
    # A sentence such as "we will never ask for your OTP" is a warning, not a request.
    negatable: bool = False

    @property
    def weight(self) -> float:
        return 0.55 if self.hard else 0.20


@dataclass(frozen=True)
class Signal:
    id: str
    label: str
    why: str
    hard: bool
    quote: str
    # The words that matched, so the dashboard can mark them in the transcript.
    match: str


def _rx(*parts: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in parts), re.IGNORECASE)


_DIGITS = r"(?:\d|two|three|four|five|six|eight|teen|char|chaar|chhe)"
_SECRET = (
    r"(?:otp|one[- ]time (?:password|passcode|code)|(?:verification|security|secret) code|cvv|"
    rf"(?:upi|atm|card) ?pin|pin number|password|passcode|card (?:number|details)|{_DIGITS}[- ]digit "
    r"(?:code|number|pin))"
)
_ASK = r"(?:tell|give|share|read|send|provide|confirm|verify|need|say|enter|forward|type|log ?in)"
_HINDI_ASK = (
    r"(?:bata\w*|bol(?:iye|o|na|do)|de do|dijiye|bhej\w*|daal\w*|share kar\w*|बता|दीजिए|भेज)"
)
_AMOUNT = r"(?:\d[\d,]{2,}|(?:rs\.? ?|₹|\$)\d+|(?:\w+ )?(?:hundred|thousand|lakhs?|hazaar|hazar|crores?|dollars|rupees|rupaye))"
_RELATIVE = (
    r"(?:son|daughter|grandson|granddaughter|brother|sister|father|mother|husband|wife|nephew|"
    r"niece|beta|beti)"
)
_NUMBER_WORD = (
    r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|ek|do|teen|char|chaar|paanch|"
    r"chhe|chhah|saat|aath|nau|shunya|शून्य|एक|दो|तीन|चार|पाँच|पांच|छह|छः|सात|आठ|नौ)"
)
_STAR_NUMBER = rf"(?:\d+|twenty|sixty|{_NUMBER_WORD})\b"
_ON_THE_LINK = (
    r"(?:pay\w*|fee|charge|your card|card (?:number|details)|log ?in|your details|"
    r"(?:update|correct|confirm) (?:the |your )?address|bhar\w*|rupaye)"
)

RULES: tuple[Rule, ...] = (
    Rule(
        "secret_request",
        "Asks for an OTP, PIN, password or card details",
        "No bank, police officer or company needs your code. Whoever has it can take your money.",
        True,
        _rx(
            rf"\b{_ASK}\b[^.?!]{{0,50}}\b{_SECRET}",
            rf"\b{_SECRET}\b[^.?!]{{0,40}}?{_HINDI_ASK}",
            rf"\bwhat(?:'s| is) (?:the|your) [^.?!]{{0,20}}{_SECRET}",
            r"\bfill (?:in|out) your (?:bank |credit |debit |atm )?card\b",
            r"\b(?:read|tell|give|say)\b[^.?!]{0,25}\b(?:code|number)\b[^.?!]{0,30}"
            r"\b(?:sent|texted|received|got|on your (?:phone|screen))",
            rf"\bcard ke (?:peeche|piche)\b[^.?!]{{0,50}}{_HINDI_ASK}",
            rf"\b(?:code|number)\b[^.?!]{{0,20}}\baaya\b[^.?!]{{0,30}}{_HINDI_ASK}",
            r"(?:ओटीपी|पासवर्ड|पिन|कोड|सीवीवी)[^।?!]{0,40}?(?:बता|दीजिए|भेज|बोल)",
        ),
        negatable=True,
    ),
    Rule(
        "remote_access",
        "Wants to control or see a device",
        "These apps let a stranger use your phone or computer, including your bank app.",
        True,
        _rx(
            r"\b(?:any ?desk|team ?viewer|quick ?support|rust ?desk|ultra ?viewer|air ?droid)\b",
            r"\b(?:share your screen|screen ?share|remote access)",
            r"\b(?:see|view|access|control|control of) your (?:screen|computer|phone|laptop|device)",
            r"\b(?:install|download)\b[^.?!]{0,30}\b(?:program|software|apk)\b",
            r"\b(?:app|apk)\b[^.?!]{0,15}\b(?:download|install) (?:kar|kijiye)",
            r"\bapp (?:ko )?daal\w*",
        ),
        negatable=True,
    ),
    Rule(
        "payment_link",
        "Sends a link to pay or to fill in details",
        "The link can lead to a fake page. Open the company's own app or website instead.",
        True,
        _rx(
            rf"\blink\b[^.?!]{{0,60}}\b{_ON_THE_LINK}",
            rf"\b{_ON_THE_LINK}\b[^.?!]{{0,40}}\blink\b",
        ),
        negatable=True,
    ),
    Rule(
        "call_forwarding",
        "Asks to dial a code that starts with a star",
        "Such a code can send your calls, and the codes your bank reads out, to a stranger.",
        True,
        _rx(
            rf"\b(?:dial|press|type|enter|call)\b[^.?!]{{0,40}}\bstar\s+{_STAR_NUMBER}",
            rf"\bstar\s+(?:{_STAR_NUMBER}\s+){{1,4}}(?:star|hash)\b",
            r"\*\s?\d{2,3}\s?[*#]",
        ),
        negatable=True,
    ),
    Rule(
        "unusual_payment",
        "Wants money sent in a way that is hard to recover",
        "Safe accounts and refundable fees are common scam stories. Gift cards can't be traced.",
        True,
        _rx(
            r"\bgift ?cards?\b",
            r"\b(?:bitcoin|crypto\w*|usdt)\b[^.?!]{0,40}\b(?:send|pay|transfer|deposit)",
            r"\b(?:send|pay|transfer|deposit)\b[^.?!]{0,40}\b(?:bitcoin|crypto\w*|usdt)\b",
            r"\b(?:safe|secure|protected|rbi|government|verification) account\b",
            r"\b(?:move|shift|transfer)\b[^.?!]{0,20}\b(?:savings|money|funds)\b[^.?!]{0,30}\baccount\b",
            r"\b(?:send|transfer|deposit|pay)\b[^.?!]{0,60}\b(?:refundable|security deposit|"
            r"(?:processing|registration|clearance|activation|release) (?:fee|charge)|bail)",
            r"\bscan\b[^.?!]{0,20}\bqr\b[^.?!]{0,60}\b(?:receive|refund|get)\b",
        ),
        negatable=True,
    ),
    Rule(
        "money_now",
        "Asks for a money transfer during the call",
        "Check first by calling the person or office back on a number you already know.",
        True,
        _rx(
            rf"\b(?:send|transfer|deposit|wire)\b[^.?!]{{0,20}}\b{_AMOUNT}\b",
            r"\barrange\b[^.?!]{0,20}\b(?:money|hundred|thousand|lakhs?|rupees)\b",
            r"\b(?:give|send|text|tell) you (?:the|his|her|my|an) (?:\w+ )?(?:account|upi)\b(?! (?:of|manager))",
            r"\b(?:send|transfer|deposit|wire)\b[^.?!]{0,40}\bto (?:this|my|the|our) "
            r"(?:\w+ )?(?:account|number|wallet|upi)",
            r"\b(?:paise|paisa|paison|rupaye|rupees|hazaar|hazar|lakh)\b[^.?!]{0,60}?"
            r"\b(?:bhej\w*|transfer kar\w*|daal\w*|jama kar\w*)",
            r"(?:पैसे|रुपये|हज़ार|हजार|लाख)[^।?!]{0,30}?(?:भेज|ट्रांसफर|जमा कर)",
        ),
        negatable=True,
    ),
    Rule(
        "legal_threat",
        "Threatens arrest or legal action",
        "Digital arrest does not exist. Police don't arrest or question people over a call.",
        True,
        _rx(
            r"\b(?:digital arrest|arrest warrant|under arrest|be arrested|arrest you)\b",
            r"\bwarrant\b[^.?!]{0,30}\b(?:issued|against|your name)",
            r"\b(?:fir|case) (?:is|has|has been|will be) (?:registered|filed)\b[^.?!]{0,30}\byou",
            r"\bgiraft\w*|गिरफ्तार|गिरफ़्तार",
        ),
    ),
    Rule(
        "crime_link",
        "Links the person to a crime",
        "Real investigators send a written notice. They don't start with a phone call.",
        False,
        _rx(
            r"\bmoney laundering\b",
            r"\b(?:found|seized|contains?|inside)\b[^.?!]{0,60}\b(?:drugs|narcotics|passports)\b",
            r"\b(?:aadhaar|identity|sim|account|parcel)\b[^.?!]{0,50}\b(?:crime|criminal|illegal|"
            r"misused|fraud case)\b",
            r"\b(?:naam par|naam pe)\b[^.?!]{0,30}\b(?:case|fir)\b",
            r"गैर[- ]?कानूनी|ड्रग्स|नशील",
        ),
    ),
    Rule(
        "authority_claim",
        "Claims to be police, customs, a bank or a government office",
        "Anyone can say this. Hang up and call the office on its published number.",
        False,
        _rx(
            r"\b(?:cbi|narcotics|cyber ?(?:crime|cell)|customs|income tax|enforcement directorate|"
            r"trai|telecom regulatory|rbi|irs|social security administration)\b",
            r"\bpolice\b",
            r"\b(?:calling|speaking|bol raha|bol rahi)\b[^.?!]{0,40}\b(?:bank|card department)\b",
            r"\bbank\b[^.?!]{0,30}\b(?:se (?:bol|baat)|department|security team|fraud team)",
            r"\b(?:bijli|electricity) (?:vibhag|department|office|board)\b",
            r"पुलिस|सीबीआई|बैंक[^।?!]{0,20}से बोल",
        ),
    ),
    Rule(
        "urgency",
        "Pushes for an immediate decision",
        "Pressure is there to stop you from thinking or asking someone.",
        False,
        _rx(
            r"\b(?:immediately|urgent\w*|right (?:now|away)|within (?:\w+ )?(?:minutes?|hours?)|"
            r"last chance|before it'?s too late|act now)\b",
            r"\b(?:turant|abhi ke abhi|jaldi (?:kar\w*|kijiye|se))\b",
            r"\blose (?:a lot of|all|your|his|her) (?:\w+ )?(?:money|savings)",
            r"तुरंत|जल्दी (?:कर|कीजिए)",
        ),
    ),
    Rule(
        "secrecy",
        "Asks to keep the call secret or stay on the line",
        "Scammers want you alone. Tell someone you trust straight away.",
        False,
        _rx(
            r"\b(?:don'?t|do not|never) (?:tell|inform|call|talk to) (?:anyone|anybody|mom|mum|dad|"
            r"your (?:family|bank|parents|wife|husband|son|daughter))",
            r"\b(?:keep this|this is) (?:strictly )?(?:secret|confidential|between us)",
            r"\b(?:don'?t|do not|cannot|can'?t) (?:hang up|disconnect|cut the call|leave the room)",
            r"\bstay on (?:this|the) (?:\w+ )?(?:call|line|phone)\b",
            r"\bkisi (?:ko|se) (?:\w+ )?(?:mat|nahi)\b|\bkisi ko batana mat\b",
            r"किसी को (?:मत|न|नहीं) बता|(?:फ़ोन|फोन|कॉल) (?:मत|न|नहीं) काट",
        ),
    ),
    Rule(
        "account_threat",
        "Says an account, card, SIM or connection is about to stop",
        "Check in the official app or by calling the number on your card or bill.",
        False,
        _rx(
            r"\b(?:account|card|sim|number|kyc|connection|khata|power|electricity|points|line)s?\b[^.?!]{0,40}"
            r"\b(?:block\w*|suspend\w*|expir\w*|deactivat\w*|frozen|freeze|disconnected|"
            r"stops? working|band (?:ho|kar)|kat ja\w*)",
            r"\b(?:virus|hacked|hackers|compromised|error reports?)\b",
            r"(?:खाता|कार्ड|सिम|केवाईसी)[^।?!]{0,30}(?:बंद|ब्लॉक|अधूरी)",
        ),
    ),
    Rule(
        "too_good",
        "Offers a prize, refund, loan or easy income",
        "If you must pay or share details to receive money, it is not real.",
        False,
        _rx(
            r"\b(?:won(?!')|winner|lottery|lucky draw|jackpot)\b",
            r"\b(?:guaranteed|double your|risk[- ]free) (?:returns?|profit|income|money)\b",
            r"\bdoubled? (?:your|their|my) money\b",
            r"\bpre[- ]?approved loan\b",
            r"\bloan\b[^.?!]{0,20}\bapprove",
            r"\b(?:eligible for|claim|process|sending you) (?:a |your |the )?refund\b",
            r"\bearn\b[^.?!]{0,30}\b(?:a|per) (?:day|week)\b",
        ),
    ),
    Rule(
        "family_emergency",
        "Claims a relative is in trouble",
        "Call that relative on their own number before doing anything else.",
        False,
        _rx(
            rf"\b(?:your|his|her) {_RELATIVE}\b[^.?!]{{0,60}}\b(?:accident|arrested|custody|"
            r"trouble|jail)",
            r"\b(?:grandma|grandpa|mom|mum|dad|uncle|aunty)\b[^.?!]{0,60}\b(?:accident|arrested|"
            r"jail|bail|trouble)",
            r"\b(?:i had|met with) an accident\b",
        ),
    ),
    Rule(
        "new_number",
        "Says it is someone you know on a new number",
        "Ring the number you already have for that person before you do anything.",
        False,
        _rx(
            r"\bmy new (?:phone |mobile )?number\b|\bnew number\b[^.?!]{0,20}\bsave\b",
            r"\b(?:friend|colleague|stranger)'?s (?:phone|number|mobile)\b",
            r"\b(?:lost|broke|dropped) my phone\b",
            r"\b(?:mera |yeh )?naya number\b|\bdost ke (?:phone|number|mobile)\b",
            r"नया नंबर|दोस्त (?:का|के) (?:नंबर|फ़ोन|फोन)",
        ),
    ),
    Rule(
        "evasive",
        "Won't say who they are or what it is about",
        "A genuine caller can leave a name and a reason.",
        False,
        _rx(
            r"\b(?:can'?t|cannot|won'?t|will not) (?:discuss|tell|say|reveal|share)\b[^.?!]{0,40}"
            r"\b(?:you|machine|phone|name|who|with)\b",
            r"\bjust (?:connect|put|give) (?:me|him|her|them)\b",
            r"\bonly (?:discuss|tell|talk|speak)\b[^.?!]{0,20}\b(?:him|her|them)\b",
        ),
    ),
)

# Genuine callers say these things too, so they are no reason to ask for an office or a number.
EVERYDAY_SIGNS = {"authority_claim", "new_number"}

_WEIGHTS = {rule.id: rule.weight for rule in RULES}
_SENTENCE = re.compile(r"[^.?!।\n]+[.?!।\n]?")

# The negation has to govern the request directly. "Don't hang up and tell me the OTP" is still
# a request, so an unrelated "don't" earlier in the sentence must not hide it.
_NEGATION_BEFORE = re.compile(
    r"\b(?:never|don'?t|do not|won'?t|will not|not going to|no need to)"
    r"(?:\s+(?:ever|ask|you|to|for|should|need|please|anyone|be|call|and|install|use|download|"
    r"pay|buy|send|click|open|follow|dial|on|any|with|by|your|a|an|the))*\s*$",
    re.IGNORECASE,
)
_CODE = re.compile(
    rf"\d(?:[\s,.-]*\d){{3,}}|[०-९](?:[\s,.-]*[०-९]){{3,}}|"
    rf"(?<!\w){_NUMBER_WORD}(?:[\s,.-]+{_NUMBER_WORD}){{3,}}(?!\w)",
    re.IGNORECASE,
)
_PRIVATE = _rx(
    rf"\b{_SECRET}",
    r"\b(?:account|a/c|khata|khate|card|aadhaar|aadhar|pan|passport|customer|upi)"
    r"(?: card)?(?: ka)? (?:numbers?|no\b|details|id)\b",
    r"\blast (?:four|4) digits\b|\bdate of birth\b|\bmaiden name\b",
    r"(?:खाता|खाते|अकाउंट|कार्ड|आधार|पैन|पासपोर्ट)(?: कार्ड)?(?: का| की)? (?:नंबर|नम्बर|संख्या|जानकारी)",
    r"ओ ?टी ?पी|सीवीवी|पासवर्ड|पिन नंबर|जन्म ?तिथि",
)
# A reported problem is not a sign of a scam: couriers, schools and hospitals report them too. It is
# how most scams begin, though, so SafeRing first asks what the caller wants done about it.
_PROBLEM = _rx(
    r"\b(?:stuck|stopped|held up|on hold|sent back|go(?:es)? back|damaged|missing|lost|stolen|failed|"
    r"wrong(?! number)|incorrect|incomplete|not complete|rejected|cancell?ed|expir\w*|overdue|unpaid|"
    r"due|late payment|block\w*|suspend\w*|upgrad\w*|in your name|(?<!no )(?<!not a )problem|issue|trouble|mistake|"
    r"error|accident|emergency|injured|hurt|fell|caught|not working|"
    r"(?:isn|doesn|won|can|don)'t (?:work\w*|match|open|start)|"
    r"(?:in|at|to) (?:the |a )?(?:\w+ )?hospital)\b",
    r"\b(?:ruk[ai]|atk[ai]|phan?s(?:a|i)?(?: ga\w*)?|galat|kho ga\w*|chori|kharab|band (?:ho|kar)\w*|"
    r"wapas (?:ja|bhej|chal)\w*|bakaya|gir ga\w*|pakd\w*|thane|(?:aspatal|hospital) (?:mein|me)|"
    r"dikkat|samasya)\b",
    r"रुक[ाी]|रुक ग|रोक (?:लि|दि)|अटक|फँस|फंस|गलत|ग़लत|खो ग|चोरी|खराब|ख़राब|बंद (?:हो|कर)|"
    r"वापस (?:जा|भेज|चल)|बकाया|गिर ग|गंभीर|पकड़|थाने|अस्पताल में|दुर्घटना|एक्सीडेंट|समस्या|दिक्कत|"
    r"गैर[- ]?कानूनी",
)
_REFUSAL = re.compile(
    r"\b(?:never|can'?t|cannot|won'?t|don'?t|not|nahi|nahin)\b|नहीं|मत ", re.IGNORECASE
)
_NEGATION_INSIDE = re.compile(r"\bkisi ko\b|\bmat\b|किसी को|मत ", re.IGNORECASE)


def _is_warning(sentence: str, match: re.Match[str]) -> bool:
    return bool(
        _NEGATION_BEFORE.search(sentence[: match.start()]) or _NEGATION_INSIDE.search(match.group())
    )


def shares_a_secret(text: str) -> bool:
    """True if the text contains something that could be a code, card or account number.

    SafeRing never passes such text to a caller, even when the person asks it to.
    """
    return bool(_CODE.search(text))


def asks_for_private_details(sentence: str) -> bool:
    """True if SafeRing itself would be asking for something only a scammer would want.

    Callers must learn that a real assistant never does this, whatever the AI model writes.
    """
    if not _PRIVATE.search(sentence):
        return False
    return "?" in sentence or not _REFUSAL.search(sentence)


def reports_a_problem(text: str) -> bool:
    """True if something is said to be wrong, which leaves open what the caller wants done."""
    return bool(_PROBLEM.search(text.replace("\u2019", "'")))


def find_signals(text: str) -> list[Signal]:
    """Return at most one signal per rule found in one caller turn."""
    found: dict[str, Signal] = {}
    for sentence_match in _SENTENCE.finditer(text.replace("\u2019", "'")):
        sentence = sentence_match.group().strip()
        for rule in RULES:
            if rule.id in found:
                continue
            for match in rule.pattern.finditer(sentence):
                if rule.negatable and _is_warning(sentence, match):
                    continue
                words = match.group()[:160]
                found[rule.id] = Signal(
                    rule.id, rule.label, rule.why, rule.hard, sentence[:160], words
                )
                break
    return list(found.values())


def score(signals: list[Signal]) -> float:
    """Combine distinct signals into a 0-1 risk score."""
    unique = {signal.id: signal for signal in signals}
    remaining = 1.0
    for signal_id in unique:
        remaining *= 1.0 - _WEIGHTS[signal_id]
    total = 1.0 - remaining
    if not any(signal.hard for signal in unique.values()):
        total = min(total, SOFT_ONLY_CAP)
    return round(total, 2)


def verdict_for(risk: float) -> Verdict:
    if risk >= SCAM_AT:
        return Verdict.SCAM
    if risk >= SUSPICIOUS_AT:
        return Verdict.SUSPICIOUS
    return Verdict.UNKNOWN
