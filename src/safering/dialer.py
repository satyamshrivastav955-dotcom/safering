"""Places the second phone call through Twilio."""

import asyncio
import logging

from requests import RequestException
from twilio.base.exceptions import TwilioException
from twilio.rest import Client
from twilio.twiml.voice_response import Connect, VoiceResponse

from .calls import Call
from .config import Settings
from .screener import DialError

log = logging.getLogger(__name__)
# Twilio's own limit is four hours. This is the most a forgotten line can cost.
LONGEST_CALL = 3600


def relay_twiml(
    settings: Settings, *, token: str, greeting: str, action: str, keypad: bool = False
) -> VoiceResponse:
    """The instructions that connect one phone line to SafeRing."""
    connect = Connect(action=f"{settings.public_url}{action}")
    relay = connect.conversation_relay(
        url=f"{settings.public_url.replace('https://', 'wss://', 1)}/twilio/relay",
        welcome_greeting=greeting,
        language=settings.language,
        echo_prompt_filtering=True,
        events="speaker-events",
        hints="OTP, KYC, CBI, UPI, AnyDesk, TeamViewer, CVV",
        **({"dtmf_detection": True} if keypad else {}),
    )
    relay.parameter(name="token", value=token)
    response = VoiceResponse()
    response.append(connect)
    return response


class TwilioDialer:
    def __init__(self, settings: Settings, client: Client | None = None) -> None:
        self.settings = settings
        self.client = client or Client(settings.twilio_account_sid, settings.twilio_auth_token)

    async def ring(self, call: Call, brief: str) -> None:
        consult = call.consult
        assert consult is not None
        twiml = relay_twiml(
            self.settings,
            token=consult.token,
            greeting=brief,
            action="/twilio/person/after",
            keypad=True,
        )
        try:
            # Twilio's client blocks, so it runs in a thread and other calls carry on.
            placed = await asyncio.to_thread(
                self.client.calls.create,
                to=consult.person.number,
                from_=self.settings.twilio_number,
                twiml=str(twiml),
                timeout=self.settings.ring_seconds,
                time_limit=LONGEST_CALL,
                status_callback=f"{self.settings.public_url}/twilio/person/status",
                status_callback_event=["completed"],
            )
        except (TwilioException, RequestException) as error:
            raise DialError(type(error).__name__) from error
        consult.call_sid = placed.sid

    async def drop(self, call_sid: str) -> None:
        """Hang up a call. It may already be over, which is fine."""
        try:
            await asyncio.to_thread(self.client.calls(call_sid).update, status="completed")
        except (TwilioException, RequestException) as error:
            log.info("Could not hang up a call, it may already be over: %s", type(error).__name__)
