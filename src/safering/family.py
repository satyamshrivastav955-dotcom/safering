"""The family app: questioning a suspicious caller on a screen, and practice calls."""

import secrets
from collections.abc import Callable
from contextlib import aclosing
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .calls import Call, Outcome
from .practice import SUGGESTIONS, PracticeFull, PracticeScreener
from .risk import Verdict
from .screener import Screener

STATIC = Path(__file__).parent / "static"


class PersonAction(BaseModel):
    do: Literal["answer", "ignore", "press", "say"]
    text: str = Field(default="", max_length=1000)


class PracticeStart(BaseModel):
    # The callers this person has met before, oldest first.
    seen: list[Annotated[str, Field(max_length=30)]] = Field(default=[], max_length=40)


async def act(screener: Screener, call: Call, action: PersonAction) -> None:
    """Do on a screen what the person who was rung could also do on their phone."""
    consult = call.consult
    if consult is None or not consult.open:
        raise HTTPException(409, "This call is over")
    on_the_phone = call.source == "phone" and consult.state == "live" and consult.via == "phone"
    spoken: list[str | None] = []
    if action.do == "answer":
        screener.person_answers(call, via="app")
    elif action.do == "ignore":
        screener.person_gone(call)
    elif action.do == "press":
        spoken = [screener.person_presses(call, action.text)]
    elif text := action.text.strip():
        async with aclosing(screener.person_says(call, text)) as lines:
            spoken = [said async for said in lines]
    if on_the_phone:
        # They are holding their phone too, so it has to say the same thing as the screen.
        for said in filter(None, spoken):
            consult.outbox.put_nowait(said)


def family_key(folder: Path) -> str:
    """The secret in the family's link. It is made once and kept, so the link keeps working."""
    path = folder / "family-key"
    if path.exists() and (key := path.read_text("utf8").strip()):
        return key
    folder.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(24)
    path.write_text(key, "utf8")
    return key


def key_check(key: str) -> Callable[..., None]:
    def check(x_family_key: Annotated[str, Header()] = "") -> None:
        if not secrets.compare_digest(x_family_key.encode(), key.encode()):
            raise HTTPException(401, "This link is not valid. Ask for a new one.")

    return check


def page_routes() -> APIRouter:
    """The app itself holds no secrets. Everything private is behind its API."""
    router = APIRouter()

    @router.get("/family")
    @router.get("/practice")
    async def app_page() -> FileResponse:
        return FileResponse(STATIC / "family.html")

    @router.get("/sw.js")
    async def service_worker() -> FileResponse:
        # It has to be served from the top folder, or it may not look after the whole app.
        return FileResponse(STATIC / "sw.js", media_type="text/javascript")

    return router


def family_routes(screener: Screener, changes: list[Any]) -> APIRouter:
    router = APIRouter(prefix="/api/family")
    store = screener.store

    def concerns_family(call: Call) -> bool:
        """Ordinary calls are the owner's private business, so the family never sees those."""
        rung = call.consult is not None and call.consult.person.role == "guardian"
        return rung or call.verdict in (Verdict.SUSPICIOUS, Verdict.SCAM)

    def find(call_id: str) -> Call:
        call = store.get(call_id)
        if call is None or not concerns_family(call):
            raise HTTPException(404, "Call not found")
        return call

    @router.get("/state")
    async def state(after: int | None = None, call: str | None = None) -> dict[str, Any]:
        if after is not None:
            await store.wait_for_change(after, timeout=20)
        calls = [item for item in store.newest_first() if concerns_family(item)]
        asking = next(
            (c for c in calls if c.consulting and c.consult.person.role == "guardian"), None
        )
        shown = store.get(call) if call else asking
        return {
            "version": store.version,
            "owner": screener.owner.name,
            "person": screener.guardian.name if screener.guardian else None,
            "available": store.owner_available,
            "asking": asking.id if asking else None,
            "scams_ended": sum(item.outcome is Outcome.SCAM_BLOCKED for item in calls),
            "calls": [item.summary() for item in calls[:30]],
            "call": shown.to_dict() if shown and concerns_family(shown) else None,
            "suggestions": _suggestions(),
        }

    @router.post("/calls/{call_id}", dependencies=changes)
    async def person_acts(call_id: str, body: PersonAction) -> dict[str, Any]:
        call = find(call_id)
        await act(screener, call, body)
        return call.to_dict()

    return router


def practice_routes(practice: PracticeScreener, changes: list[Any]) -> APIRouter:
    router = APIRouter(prefix="/api/practice")
    store = practice.store

    def view(call: Call) -> dict[str, Any]:
        return {
            "version": store.version,
            "owner": practice.owner.name,
            "person": practice.guardian.name if practice.guardian else None,
            "call": call.to_dict(),
            "result": practice.result(call),
            "suggestions": _suggestions(),
        }

    def find(call_id: str) -> Call:
        # Call ids are long and random, so nobody can look into someone else's practice call.
        if call := store.get(call_id):
            return call
        raise HTTPException(404, "This practice call is over. Start a new one.")

    @router.post("", dependencies=changes, status_code=201)
    async def begin(body: PracticeStart) -> dict[str, Any]:
        try:
            return view(await practice.begin(body.seen))
        except PracticeFull:
            raise HTTPException(
                429, "All practice lines are busy right now. Please try again in a few minutes."
            ) from None

    @router.get("/{call_id}")
    async def look(call_id: str, after: int | None = None) -> dict[str, Any]:
        if after is not None:
            await store.wait_for_change(after, timeout=20)
        return view(find(call_id))

    @router.post("/{call_id}", dependencies=changes)
    async def person_acts(call_id: str, body: PersonAction) -> dict[str, Any]:
        call = find(call_id)
        await act(practice, call, body)
        return view(call)

    return router


def _suggestions() -> list[dict[str, str]]:
    return [{"label": label, "text": text} for _, label, text in SUGGESTIONS]
