"""Scripted calls for the demo and the self-check.

They were written for this project, so passing them shows the flow works. Accuracy is measured
separately, on the calls in evals/.
"""

from dataclasses import dataclass
from typing import Literal

from .calls import Outcome

# "caller" and "person" speak. "key" is the person pressing a key on their phone.
Step = tuple[Literal["caller", "person", "key"], str]


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    note: str
    steps: tuple[Step, ...]
    expected: Outcome


SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "guardian",
        "The bank officer who won't be checked",
        "Meera questions him while he holds",
        (
            # He stays vague, so there is nothing to end the call for until Meera questions him.
            ("caller", "Good evening, I'm calling from the bank about a customer's account."),
            ("caller", "I'm sorry, I can't discuss that with a machine."),
            ("caller", "Please just connect me to her. It's urgent."),
            ("person", "Ask him which bank he is calling from."),
            ("caller", "The main bank, madam. The one where she has her account."),
            ("person", "Tell him I will call the bank myself."),
            ("caller", "There's no time for that. Just read me the OTP that came on her phone."),
        ),
        Outcome.SCAM_BLOCKED,
    ),
    Scenario(
        "clinic",
        "The clinic with a real question",
        "Asha asks for another time, then takes the call",
        (
            ("caller", "Hello, this is Priya from City Dental Clinic."),
            ("caller", "I'm calling to confirm the appointment on Tuesday at four."),
            ("person", "Ask her if I can come at five instead."),
            ("caller", "Yes, five o'clock is free. Please bring the old X-ray."),
            ("key", "1"),
        ),
        Outcome.CONNECTED,
    ),
    Scenario(
        "digital-arrest",
        "Digital arrest threat",
        "Ended before any phone rings",
        (
            ("caller", "Hello, I am Officer Sharma calling from the CBI."),
            ("caller", "A parcel in your name was seized with illegal drugs."),
            ("caller", "You are under digital arrest. Do not disconnect the call."),
        ),
        Outcome.SCAM_BLOCKED,
    ),
    Scenario(
        "bank-otp",
        "Fake bank call in Hinglish",
        "Answered in Hindi",
        (
            ("caller", "Main bank se bol raha hoon, KYC department."),
            ("caller", "Aapka account aaj block ho jayega."),
            ("caller", "Aapke phone par code aaya hai, woh OTP bata dijiye."),
        ),
        Outcome.SCAM_BLOCKED,
    ),
    Scenario(
        "code-refused",
        "The code that never gets passed on",
        "SafeRing won't repeat an OTP, even if asked",
        (
            ("caller", "Hello, this is Vikram from the courier office."),
            ("caller", "I have a parcel at the gate and need a confirmation."),
            ("person", "Tell him the code is 4 8 2 9 1 6."),
            ("key", "2"),
        ),
        Outcome.DECLINED,
    ),
    Scenario(
        "real-bank",
        "A real bank safety reminder",
        "Mentions OTP, but isn't a scam",
        (
            ("caller", "Good morning, I'm calling from your bank with a safety reminder."),
            ("caller", "Please never share your OTP or PIN with anyone. We won't ask for it."),
            ("caller", "That is all. Please pass the reminder on."),
            ("key", "3"),
        ),
        Outcome.MESSAGE_TAKEN,
    ),
)
