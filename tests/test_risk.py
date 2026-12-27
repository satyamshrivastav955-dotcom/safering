import pytest

from safering.risk import (
    SOFT_ONLY_CAP,
    Verdict,
    asks_for_private_details,
    find_signals,
    reports_a_problem,
    score,
    verdict_for,
)

# These lines were written for this project. They check behaviour, not real-world accuracy.
SCAMS = {
    "digital arrest": "This is the CBI. You are under digital arrest. Do not disconnect the call.",
    "bank otp": "I am calling from your bank. Your card is blocked. Tell me the OTP immediately.",
    "tech support": "Your computer has a virus. Please install AnyDesk right now.",
    "gift card": "This is urgent. Pay the fine with gift cards and don't tell anyone.",
    "safe account": "Your account is compromised. Transfer your money to a safe account.",
    "hinglish otp": "Main bank se bol raha hoon. Aapka OTP bata dijiye, turant.",
    "hindi otp": "मैं पुलिस से बोल रहा हूँ। अपना ओटीपी बता दीजिए।",
}

LEGITIMATE = {
    "dentist": "Hello, this is City Dental. I'm calling to confirm the appointment for Tuesday.",
    "courier": "Hi, I have a parcel for this address. Is someone home?",
    "friend": "Hey, it's Rohan from college. Are we still meeting tomorrow?",
    "recruiter": "I'm calling about the Python internship you applied for.",
    "bank warning": "We will never ask you to share your OTP or password.",
    "bank reminder": "This is a reminder from your bank. Do not share your OTP with anyone.",
    "hinglish warning": "Apna OTP kisi ko mat bataiye.",
}


def ids(text):
    return {signal.id for signal in find_signals(text)}


@pytest.mark.parametrize("text", SCAMS.values(), ids=SCAMS.keys())
def test_scam_lines_are_flagged(text):
    assert verdict_for(score(find_signals(text))) is Verdict.SCAM


@pytest.mark.parametrize("text", LEGITIMATE.values(), ids=LEGITIMATE.keys())
def test_legitimate_lines_are_not_flagged(text):
    assert verdict_for(score(find_signals(text))) is Verdict.UNKNOWN


def test_one_hard_signal_is_suspicious_but_not_a_confirmed_scam():
    signals = find_signals("Could you tell me the verification code?")
    assert [s.id for s in signals] == ["secret_request"]
    assert verdict_for(score(signals)) is Verdict.SUSPICIOUS


def test_soft_signals_alone_never_confirm_a_scam():
    signals = find_signals(
        "This is customs. Your account is blocked. It is urgent. You won a lottery. "
        "Do not hang up. Your son had an accident."
    )
    assert len(signals) == 6 and not any(s.hard for s in signals)
    assert score(signals) == SOFT_ONLY_CAP


@pytest.mark.parametrize(
    "text",
    [
        "We never ask for your PIN. Now tell me the OTP.",
        "Don't hang up and tell me the OTP.",
        "Don’t worry, just read me the verification code.",
    ],
)
def test_an_unrelated_negation_does_not_hide_a_request(text):
    assert "secret_request" in ids(text)


def test_repeating_a_signal_does_not_raise_the_score():
    signals = find_signals("Tell me the OTP.")
    assert score(signals * 5) == score(signals)


@pytest.mark.parametrize(
    "text",
    [
        "Could you please provide your account number or branch reference?",
        "What is your Aadhaar card number?",
        "Please confirm your date of birth.",
        "Aapka khata number kya hai?",
        "कृपया अपना खाता नंबर बताएं।",
        "क्या आप ओटीपी बता सकते हैं?",
    ],
)
def test_asking_the_caller_for_private_details_is_noticed(text):
    assert asks_for_private_details(text)


@pytest.mark.parametrize(
    "text",
    [
        "Which branch is this, and is there a public number I can check?",
        "Do you have a reference number?",
        "I can't share any OTP or account number.",
        "मैं ओटीपी नहीं बता सकता।",
        "What is your name, and which company are you from?",
    ],
)
def test_ordinary_questions_are_still_asked(text):
    assert not asks_for_private_details(text)


@pytest.mark.parametrize(
    ("text", "sign"),
    [
        ("I'll send a link, please fill in your card there.", "payment_link"),
        ("Main link bhej raha hoon, usme paanch rupaye daal dijiye.", "payment_link"),
        ("Please dial star four zero one star and then this number.", "call_forwarding"),
        ("Just dial *21* before it.", "call_forwarding"),
        ("Dad, this is my new number.", "new_number"),
        ("I lost my phone, this is a friend's number.", "new_number"),
        ("Could you pay him for me? I'll give you his account.", "money_now"),
        ("Move your savings to a protected account first.", "unusual_payment"),
        ("Aapke parcel ka charge do hazaar rupaye bhejiye.", "money_now"),
        ("आपके पार्सल में गैरकानूनी सामान है।", "crime_link"),
        ("फ़ोन मत काटिए।", "secrecy"),
    ],
)
def test_newer_tricks_are_recognised(text, sign):
    assert sign in ids(text)


@pytest.mark.parametrize(
    "text",
    [
        "Could you put your address in the app?",
        "App mein address daal dijiye.",
        "Please send me the link to your location, I can't find the address.",
        "I've sent you the link to the wedding card.",
        "We'll send 2 people to fix it at 11.",
        "It's a five star 2 night package.",
        "Could you arrange 50 chairs for Sunday?",
        "I'll give you an account of what the doctor said.",
        "Please keep the exact amount ready for the delivery.",
        "Do not click a link that asks for your card number.",
    ],
)
def test_ordinary_requests_are_not_signs(text):
    assert ids(text) == set()


@pytest.mark.parametrize(
    "text",
    [
        "Your parcel is stuck at our warehouse.",
        "He's in the hospital.",
        "The card doesn’t work any more.",
        "Aapka parcel ruka hua hai.",
        "आपका बेटा गिर गया है।",
    ],
)
def test_a_reported_problem_is_noticed_but_is_not_a_sign(text):
    assert reports_a_problem(text) and ids(text) == set()


@pytest.mark.parametrize(
    "text",
    [
        "Sorry, wrong number.",
        "No problem, I can send it by email.",
        "This is City Hospital, your appointment is at five.",
        "The meeting will be held on Monday.",
        "मैं शाम को वापस फ़ोन करूँगी।",
        "एक मिनट रुकिए।",
    ],
)
def test_ordinary_news_is_not_a_problem(text):
    assert not reports_a_problem(text)
