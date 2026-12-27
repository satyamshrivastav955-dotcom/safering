"""Web server: Twilio webhooks, the call WebSocket and the owner's dashboard."""

import asyncio
import dataclasses
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import Dial, VoiceResponse

from .brain import Brain, OfflineBrain
from .calls import Call, CallStore, Outcome, Person
from .config import ConfigError, Settings
from .dialer import LONGEST_CALL, TwilioDialer, relay_twiml
from .family import (
    STATIC,
    PersonAction,
    act,
    family_key,
    family_routes,
    key_check,
    page_routes,
    practice_routes,
)
from .local import LocalBrain
from .practice import MAX_ACTIVE_SCRIPTED, PracticeFull, PracticeScreener
from .records import Archive
from .relay import CallerLeg, Leg, PersonLeg
from .scenarios import SCENARIOS
from .screener import CallEnded, Dialer, Screener

log = logging.getLogger(__name__)
DEMO_CALLER = "Unknown number"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class Speech(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class OwnerAction(BaseModel):
    action: Literal["connect", "end"]


class Availability(BaseModel):
    available: bool


def make_brain(settings: Settings) -> Brain:
    if settings.brain == "local":
        return LocalBrain(settings.owner_name, settings.local_model, settings.local_url)
    if settings.brain == "claude":
        from .claude import ClaudeBrain

        brain = ClaudeBrain(settings.owner_name, settings.model, settings.voice_model)
        client = brain.client
        if not (client.api_key or client.auth_token or client.credentials):
            raise ConfigError(
                "Claude needs a key. Put ANTHROPIC_API_KEY in the .env file, from "
                "https://platform.claude.com."
            )
        return brain
    return OfflineBrain()


def make_screener(
    settings: Settings, brain: Brain | None = None, dialer: Dialer | None = None
) -> Screener:
    """Without a dialer, both phones are simulated on this computer."""
    if dialer:
        return Screener(
            CallStore(Archive(Path(settings.data_dir) / "calls", settings.keep_days)),
            brain or make_brain(settings),
            settings.owner,
            settings.guardian,
            dialer=dialer,
            silent_for=settings.silent_seconds,
            hold_for=settings.hold_seconds,
        )
    names = {"owner_name": settings.owner_name or "Asha"}
    settings = dataclasses.replace(settings, **names)
    guardian = settings.guardian or Person("guardian", "Meera")
    return Screener(CallStore(), brain or make_brain(settings), settings.owner, guardian)


def create_app(
    settings: Settings,
    *,
    phone: bool,
    brain: Brain | None = None,
    dialer: Dialer | None = None,
) -> FastAPI:
    """Build the server.

    Demo mode (phone=False) is for this computer only: it has no password and no Twilio routes.
    Phone mode is reachable from the internet, so it needs a password and signed webhooks.
    """
    if phone:
        settings.check_phone_mode()
        dialer = dialer or TwilioDialer(settings)
    screener = make_screener(settings, brain, dialer if phone else None)
    practice = PracticeScreener(screener.brain)
    app = _new_app(screener.brain)
    app.state.store = screener.store

    if phone:
        assert dialer is not None
        app.include_router(_twilio_routes(settings, screener, practice, dialer))
        guard = [Depends(_password_check(settings.dashboard_password))]
        key = family_key(Path(settings.data_dir))
        family = [Depends(key_check(key))]
        family_link = f"{settings.public_url}/family#{key}"
    else:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
        guard, family, family_link = [], [], "/family"
    app.include_router(_dashboard_routes(screener, phone, family_link), dependencies=guard)
    app.include_router(page_routes())
    changes = [Depends(_same_site)]
    app.include_router(family_routes(screener, changes), dependencies=family)
    app.include_router(
        practice_routes(practice, changes), dependencies=[] if settings.public_practice else family
    )
    return app


def create_practice_site(settings: Settings, brain: Brain | None = None) -> FastAPI:
    """A public website with practice calls only.

    It has no dashboard, no phone and no family app, and it needs no names, numbers or keys, so there
    is nothing private on the server it runs on.
    """
    brain = brain or make_brain(settings)
    scripted = not hasattr(brain, "for_owner")
    practice = (
        PracticeScreener(brain, at_once=MAX_ACTIVE_SCRIPTED, per_day=None)
        if scripted
        else PracticeScreener(brain)
    )
    app = _new_app(brain)
    app.state.store = practice.store

    @app.get("/")
    @app.get("/family")
    async def to_practice() -> RedirectResponse:
        return RedirectResponse("/practice")

    app.include_router(page_routes())
    app.include_router(practice_routes(practice, [Depends(_same_site)]))
    return app


def _new_app(brain: Brain) -> FastAPI:
    """What every SafeRing server has: pictures and scripts, a health check and safe headers."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        keep_ready = getattr(brain, "keep_ready", None)
        task = asyncio.create_task(keep_ready()) if keep_ready else None
        yield
        if task:
            task.cancel()

    app = FastAPI(
        title="SafeRing", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    return app


def _password_check(password: str):
    def check(credentials: Annotated[HTTPBasicCredentials, Depends(HTTPBasic())]) -> None:
        if not secrets.compare_digest(credentials.password.encode(), password.encode()):
            raise HTTPException(401, "Wrong password", {"WWW-Authenticate": "Basic"})

    return check


def _same_site(x_safering: Annotated[str | None, Header()] = None) -> None:
    """Other websites cannot send this header, so they cannot trigger actions here."""
    if x_safering != "1":
        raise HTTPException(403, "Missing X-SafeRing header")


def _dashboard_routes(screener: Screener, phone: bool, family_link: str) -> APIRouter:
    router = APIRouter()
    store = screener.store
    changes = [Depends(_same_site)]

    def find(call_id: str) -> Call:
        if call := store.get(call_id):
            return call
        raise HTTPException(404, "Call not found")

    @router.get("/")
    async def dashboard() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    def find_demo(call_id: str) -> Call:
        call = find(call_id)
        if call.source != "demo":
            raise HTTPException(409, "Only demo calls can be played from the dashboard")
        return call

    @router.get("/api/state")
    async def state(after: int | None = None, call: str | None = None) -> dict[str, Any]:
        """Everything the dashboard shows. With `after`, wait until something has changed."""
        if after is not None:
            await store.wait_for_change(after, timeout=20)
        selected = store.get(call) if call else None
        people = [screener.owner, *([screener.guardian] if screener.guardian else [])]
        return {
            "version": store.version,
            "mode": "phone" if phone else "demo",
            "brain": screener.brain.name,
            "available": store.owner_available,
            "family_link": family_link,
            "people": [{"role": person.role, "name": person.name} for person in people],
            "calls": [item.summary() for item in store.newest_first()],
            "call": selected.to_dict() if selected else None,
        }

    @router.get("/api/scenarios")
    async def scenarios() -> list[dict[str, Any]]:
        if phone:
            return []
        return [
            {
                "id": s.id,
                "title": s.title,
                "note": s.note,
                "steps": [{"who": who, "text": text} for who, text in s.steps],
            }
            for s in SCENARIOS
        ]

    @router.post("/api/availability", dependencies=changes)
    async def set_availability(body: Availability) -> dict[str, bool]:
        store.owner_available = body.available
        store.touch()
        return {"available": store.owner_available}

    @router.post("/api/calls/{call_id}/action", dependencies=changes)
    async def owner_action(call_id: str, body: OwnerAction) -> dict[str, Any]:
        call = find(call_id)
        if body.action == "connect" and call.consulting:
            raise HTTPException(409, "Answer the second call to decide")
        outcome = Outcome.CONNECTED if body.action == "connect" else Outcome.ENDED_BY_OWNER
        try:
            screener.owner_action(call, outcome)
        except CallEnded:
            raise HTTPException(409, "This call has already ended") from None
        return call.to_dict()

    @router.delete("/api/calls/{call_id}", dependencies=changes, status_code=204)
    async def delete_call(call_id: str) -> None:
        call = find(call_id)
        if call.outcome is None:
            raise HTTPException(409, "End the call before deleting it")
        store.delete(call)

    @router.post("/api/demo/calls", dependencies=changes, status_code=201)
    async def start_demo_call() -> dict[str, Any]:
        for old in store.newest_first():
            if old.source == "demo":
                screener.caller_left(old)
        call = Call(caller=DEMO_CALLER, source="demo")
        screener.start(call)
        return call.to_dict()

    @router.post("/api/demo/calls/{call_id}/say", dependencies=changes)
    async def say(call_id: str, body: Speech) -> dict[str, Any]:
        call = find_demo(call_id)
        if call.outcome:
            raise HTTPException(409, "This call has already ended")
        async with aclosing(screener.respond(call, body.text)) as tokens:
            async for _ in tokens:
                pass
        return call.to_dict()

    @router.post("/api/demo/calls/{call_id}/person", dependencies=changes)
    async def person_acts(call_id: str, body: PersonAction) -> dict[str, Any]:
        """Play the second phone: answer it, let it ring out, press a key or speak."""
        call = find_demo(call_id)
        await act(screener, call, body)
        return call.to_dict()

    return router


def _twilio_routes(
    settings: Settings, screener: Screener, practice: PracticeScreener, dialer: Dialer
) -> APIRouter:
    router = APIRouter(prefix="/twilio")
    store = screener.store
    hold_sound = f"{settings.public_url}/static/hold.wav"
    validator = RequestValidator(settings.twilio_auth_token)

    async def signed_form(request: Request) -> dict[str, str]:
        form = {key: str(value) for key, value in (await request.form()).items()}
        # Use the configured address: behind a tunnel the request's own URL looks different.
        url = settings.public_url + request.url.path
        if not validator.validate(url, form, request.headers.get("X-Twilio-Signature", "")):
            raise HTTPException(403, "Invalid Twilio signature")
        return form

    SignedForm = Annotated[dict[str, str], Depends(signed_form)]

    def twiml(response: VoiceResponse) -> Response:
        return Response(str(response), media_type="application/xml")

    def join_conference(response: VoiceResponse, call: Call) -> Response:
        """Both phone lines get the same instruction, which puts them in one conversation."""
        dial = Dial()
        dial.conference(
            f"safering-{call.id}",
            beep="false",
            start_conference_on_enter=True,
            end_conference_on_exit=True,
            max_participants=2,
            wait_url=hold_sound,
            wait_method="GET",
        )
        response.append(dial)
        return twiml(response)

    @router.post("/voice")
    async def incoming_call(form: SignedForm) -> Response:
        response = VoiceResponse()
        # If the owner's phone forwards our own call back to us, answering would loop forever.
        caller = form.get("From", "Unknown number")
        if (
            caller == settings.twilio_number
            or store.active("phone") >= settings.max_active_calls
            or store.today("phone") >= settings.max_calls_per_day
            or store.today("phone", caller) >= settings.max_calls_per_number
        ):
            response.reject(reason="busy")
            return twiml(response)
        if settings.public_practice:
            return twiml(menu(response, "Welcome to SafeRing."))
        return screen(response, form)

    def menu(response: VoiceResponse, first: str) -> VoiceResponse:
        gather = response.gather(
            num_digits=1, timeout=8, action=f"{settings.public_url}/twilio/menu"
        )
        gather.say(
            f"{first} To question a suspicious caller yourself, press 1. "
            "To be the caller, and try to get past SafeRing, press 2."
        )
        response.hangup()
        return response

    @router.post("/menu")
    async def chosen(form: SignedForm) -> Response:
        response = VoiceResponse()
        if form.get("Digits") == "2":
            return screen(response, form)
        number = form.get("From", "Unknown number")
        try:
            call = await practice.begin(practice.met_by(number), number)
        except PracticeFull:
            response.say("All practice lines are busy right now. Please try again later.")
            response.hangup()
            return twiml(response)
        consult = call.consult
        assert consult is not None
        consult.call_sid = form.get("CallSid")
        return twiml(
            relay_twiml(
                settings,
                token=consult.token,
                greeting=practice.brief(call, consult.person),
                action="/twilio/practice/after",
                keypad=True,
            )
        )

    @router.post("/practice/after")
    async def after_practice(form: SignedForm) -> Response:
        """Tell the person who the caller really was, and offer the next one."""
        response = VoiceResponse()
        call = practice.store.by_consult_sid(form.get("CallSid"))
        result = practice.result(call) if call else None
        if result is None:
            response.hangup()
            return twiml(response)
        return twiml(menu(response, f"{result['headline']} {result['text']} {result['truth']}"))

    def screen(response: VoiceResponse, form: dict[str, str]) -> Response:
        call = Call(
            caller=form.get("From", "Unknown number"), source="phone", call_sid=form.get("CallSid")
        )
        greeting = screener.start(call)
        return twiml(
            relay_twiml(settings, token=call.token, greeting=greeting, action="/twilio/after")
        )

    @router.websocket("/relay")
    async def relay_socket(ws: WebSocket) -> None:
        await ws.accept()
        try:
            setup = await asyncio.wait_for(ws.receive_json(), timeout=10)
            call_sid = str(setup["callSid"])
            token = str(setup["customParameters"]["token"])
            found = store.by_token(token) or practice.store.by_token(token)
        except (TimeoutError, ValueError, KeyError, TypeError):
            found = None
        if found is None:
            await ws.close(code=1008)
            return
        call, side = found
        desk = practice if call.source == "practice" else screener
        consult = call.consult
        leg: Leg | None = None
        if side == "caller" and call.outcome is None and call.call_sid == call_sid:
            leg = CallerLeg(
                ws,
                call,
                screener,
                settings.seconds_per_word,
                hold_sound=hold_sound,
                silence=settings.caller_silence,
            )
        elif (
            side == "person"
            and consult
            and consult.call_sid in (None, call_sid)
            # The call can end while this phone is still ringing. Then there is nothing to ask.
            and consult.state == "ringing"
        ):
            desk.person_answers(call)
            leg = PersonLeg(ws, call, desk, settings.seconds_per_word)
        if leg is None:
            await ws.close(code=1008)
            return
        await leg.run()

    @router.post("/after")
    async def after_screening(form: SignedForm) -> Response:
        response = VoiceResponse()
        call = store.by_sid(form.get("CallSid"))
        if call and call.outcome is Outcome.CONNECTED:
            consult = call.consult
            chose = consult is not None and consult.result == "connect"
            if chose and consult.via == "phone":
                return join_conference(response, call)
            # Put through from a screen, so nobody is on the phone yet.
            response.dial(
                consult.person.number if chose else settings.owner_number,
                timeout=settings.ring_seconds,
                time_limit=LONGEST_CALL,
                action=f"{settings.public_url}/twilio/dialled",
            )
            return twiml(response)
        if call and call.outcome is None:
            call.finish(Outcome.FAILED)
        if form.get("SessionStatus") == "failed":
            log.error("Twilio session failed: %s", form.get("ErrorCode"))
            response.say("Sorry, something went wrong. Please call again later.")
        response.hangup()
        return twiml(response)

    @router.post("/dialled")
    async def after_dial(form: SignedForm) -> Response:
        response = VoiceResponse()
        if form.get("DialCallStatus") != "completed":
            response.say("They can't take the call right now, but they will see your message.")
        response.hangup()
        return twiml(response)

    @router.post("/person/after")
    async def after_asking(form: SignedForm) -> Response:
        response = VoiceResponse()
        call = store.by_consult_sid(form.get("CallSid"))
        if call and call.consult and call.consult.result == "connect":
            return join_conference(response, call)
        response.hangup()
        return twiml(response)

    @router.post("/person/status")
    async def second_call_over(form: SignedForm) -> Response:
        """Twilio reports this once, whether the call was answered, busy, ignored or finished."""
        call = store.by_consult_sid(form.get("CallSid"))
        # Their phone also stops ringing when they answer in the family app instead.
        if call and call.consult and call.consult.via == "phone":
            screener.person_gone(call)
            if call.consult.result == "connect" and call.call_sid:
                # Never leave the caller alone in the conference.
                await dialer.drop(call.call_sid)
        return Response(status_code=204)

    return router
