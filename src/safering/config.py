"""Settings, read from the environment or a .env file."""

import os
from dataclasses import dataclass
from typing import Literal, Self

from .calls import Person
from .lines import Language


class ConfigError(Exception):
    """A setting is missing or invalid."""


def _whole_number(name: str, default: int) -> int:
    value = os.getenv(name, "").strip() or str(default)
    if not value.isdecimal() or int(value) < 1:
        raise ConfigError(f"{name} must be a whole number above 0.")
    return int(value)


def _language(name: str) -> Language:
    value = os.getenv(name, "").strip().lower() or "en"
    if value not in ("en", "hi"):
        raise ConfigError(f"{name} must be 'en' or 'hi'.")
    return value


@dataclass(frozen=True)
class Settings:
    owner_name: str = ""
    owner_number: str = ""
    owner_language: Language = "en"
    # Someone the owner trusts, who is asked about suspicious callers instead of the owner.
    guardian_name: str = ""
    guardian_number: str = ""
    guardian_language: Language = "en"
    brain: Literal["offline", "local", "claude"] = "offline"
    model: str = "claude-opus-5-6"
    voice_model: str = ""
    # The free AI on this computer, through Ollama.
    local_model: str = "qwen3-vl:4b-instruct"
    local_url: str = "http://127.0.0.1:11434"
    # Phone mode only.
    public_url: str = ""
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_number: str = ""
    dashboard_password: str = ""
    language: str = "multi"
    max_active_calls: int = 3
    # A flood of calls must not use up the phone credit.
    max_calls_per_day: int = 100
    max_calls_per_number: int = 10
    # How long the caller may be silent before being asked, and then before being cut off.
    caller_silence: float = 8
    # Lets anyone who calls the number, or opens /practice, question a pretend caller.
    public_practice: bool = False
    # Where real calls are kept, and for how long.
    data_dir: str = "data"
    keep_days: int = 30
    seconds_per_word: float = 0.35
    ring_seconds: int = 20
    # How long the caller holds while nobody on the second call speaks, and at most.
    silent_seconds: float = 60
    hold_seconds: float = 150

    @classmethod
    def from_env(cls) -> Self:
        brain = os.getenv("SAFERING_BRAIN", "offline").strip().lower()
        if brain not in ("offline", "local", "claude"):
            raise ConfigError("SAFERING_BRAIN must be 'offline', 'local' or 'claude'.")
        return cls(
            owner_name=os.getenv("OWNER_NAME", ""),
            owner_number=os.getenv("OWNER_NUMBER", ""),
            owner_language=_language("OWNER_LANGUAGE"),
            guardian_name=os.getenv("GUARDIAN_NAME", ""),
            guardian_number=os.getenv("GUARDIAN_NUMBER", ""),
            guardian_language=_language("GUARDIAN_LANGUAGE"),
            brain=brain,
            model=os.getenv("SAFERING_MODEL") or cls.model,
            voice_model=os.getenv("SAFERING_VOICE_MODEL", ""),
            local_model=os.getenv("SAFERING_LOCAL_MODEL") or cls.local_model,
            local_url=(os.getenv("SAFERING_LOCAL_URL") or cls.local_url).rstrip("/"),
            public_url=os.getenv("PUBLIC_URL", "").rstrip("/"),
            twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", ""),
            twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", ""),
            twilio_number=os.getenv("TWILIO_NUMBER", ""),
            dashboard_password=os.getenv("DASHBOARD_PASSWORD", ""),
            language=os.getenv("CALL_LANGUAGE", cls.language),
            max_calls_per_day=_whole_number("MAX_CALLS_PER_DAY", cls.max_calls_per_day),
            public_practice=os.getenv("PUBLIC_PRACTICE", "").strip().lower()
            in ("1", "true", "yes", "on"),
            data_dir=os.getenv("SAFERING_DATA") or cls.data_dir,
            keep_days=_whole_number("KEEP_CALLS_DAYS", cls.keep_days),
        )

    @property
    def owner(self) -> Person:
        return Person("owner", self.owner_name, self.owner_number, self.owner_language)

    @property
    def guardian(self) -> Person | None:
        if not self.guardian_name:
            return None
        return Person("guardian", self.guardian_name, self.guardian_number, self.guardian_language)

    def check_phone_mode(self) -> None:
        missing = [
            name
            for name, value in (
                ("OWNER_NAME", self.owner_name),
                ("OWNER_NUMBER", self.owner_number),
                ("TWILIO_ACCOUNT_SID", self.twilio_account_sid),
                ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),
                ("TWILIO_NUMBER", self.twilio_number),
                ("DASHBOARD_PASSWORD", self.dashboard_password),
            )
            if not value
        ]
        if missing:
            raise ConfigError(f"Phone mode needs {', '.join(missing)}. See .env.example.")
        if bool(self.guardian_name) != bool(self.guardian_number):
            raise ConfigError("Set both GUARDIAN_NAME and GUARDIAN_NUMBER, or neither.")
        if not self.public_url.startswith("https://"):
            raise ConfigError("Phone mode needs PUBLIC_URL to start with https://.")
