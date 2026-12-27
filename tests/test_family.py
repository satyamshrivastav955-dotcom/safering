"""The family app: on a screen, on a phone, and both at once."""

import time
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_app import (
    CHANGE,
    OWNER,
    PHONE,
    URL,
    demo,  # noqa: F401
    hear,
    hook,
    phone,  # noqa: F401
    ring,
    say,
    screen_clinic,
    second_call,
    settings,  # noqa: F401
    twilio,  # noqa: F401
    until_end,
)

from safering.app import create_app, create_practice_site
from safering.config import Settings
from safering.dialer import TwilioDialer
from safering.lines import line
from safering.practice import BY_ID, MAX_ACTIVE_SCRIPTED


def key(client):
    link = client.get("/api/state", auth=OWNER).json()["family_link"]
    assert link.startswith(f"{URL}/family#")
    return {"X-Family-Key": link.split("#")[1]}


def suspicious(ws, setup):
    ws.send_json(setup)
    for text in ("I'm calling from the bank.", "It's urgent.", "Just connect me to her."):
        say(ws, text)
        hear(ws)


def do(client, call_id, what, text=""):
    response = client.post(
        f"/api/family/calls/{call_id}",
        json={"do": what, "text": text},
        headers=CHANGE | key(client),
    )
    assert response.is_success, response.text
    return response.json()


def asking(client):
    return client.get("/api/family/state", headers=key(client)).json()


def test_the_family_link_is_needed_and_keeps_working(phone, settings, twilio):  # noqa: F811
    for headers in ({}, {"X-Family-Key": "guess"}):
        assert phone.get("/api/family/state", headers=headers).status_code == 401
        assert phone.post("/api/practice", json={}, headers=CHANGE | headers).status_code == 401
    assert phone.get("/api/family/state", headers=key(phone)).is_success
    app = create_app(settings, phone=True, dialer=TwilioDialer(settings, twilio))
    with TestClient(app, base_url=URL) as restarted:
        assert key(restarted) == key(phone)


def test_the_family_does_not_see_ordinary_calls(phone, twilio):  # noqa: F811
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as caller:
        screen_clinic(caller, setup)
        second_call(twilio)
        call = phone.get("/api/state", auth=OWNER).json()["calls"][0]
        assert asking(phone)["calls"] == [] and asking(phone)["asking"] is None
        state = phone.get(f"/api/family/state?call={call['id']}", headers=key(phone)).json()
        assert state["call"] is None
        url = f"/api/family/calls/{call['id']}"
        blocked = phone.post(url, json={"do": "answer"}, headers=CHANGE | key(phone))
        assert blocked.status_code == 404


def test_answering_in_the_app_stops_the_phone_and_can_take_the_call(phone, twilio):  # noqa: F811
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as caller:
        suspicious(caller, setup)
        second_call(twilio)
        call_id = asking(phone)["asking"]
        assert do(phone, call_id, "answer")["consult"]["state"] == "live"
        deadline = time.monotonic() + 5
        while "CA-out-1" not in twilio.ended:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        # Twilio reports that the unanswered phone call is over. The caller must stay on hold.
        hook(phone, "/twilio/person/status", CallSid="CA-out-1", CallStatus="canceled")
        do(phone, call_id, "say", "Ask him which bank he is calling from.")
        # On hold, the caller hears a tone and then the question.
        while (message := caller.receive_json())["type"] != "text":
            pass
        assert "which bank you are calling from" in message["token"]
        assert do(phone, call_id, "press", "1")["outcome"] == "connected"
        assert until_end(caller)[1] == "connected"
    after = hook(phone, "/twilio/after", CallSid="CA1", SessionStatus="ended")
    assert ET.fromstring(after.text).find("Dial").text == PHONE.guardian_number


def test_screen_and_phone_can_be_used_together(phone, twilio):  # noqa: F811
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as caller:
        suspicious(caller, setup)
        _, _, person_setup = second_call(twilio)
        with phone.websocket_connect("/twilio/relay") as person:
            person.send_json(person_setup)
            say(person, "Hmm.")
            hear(person)
            call_id = asking(phone)["asking"]
            do(phone, call_id, "say", "Ask him which branch it is.")
            assert hear(person) == line("asking", "en")
            do(phone, call_id, "press", "2")
            told, outcome = until_end(person)
            assert (told, outcome) == (line("told_declined", "en"), "declined")
            assert until_end(caller)[1] == "declined"
    after = hook(phone, "/twilio/person/after", CallSid="CA-out-1", SessionStatus="ended")
    assert [node.tag for node in ET.fromstring(after.text)] == ["Hangup"]


# Practice calls


def test_practice_call_on_a_screen(demo):  # noqa: F811
    view = demo.post("/api/practice", json={"seen": []}, headers=CHANGE).json()
    url = f"/api/practice/{view['call']['id']}"
    assert view["call"]["consult"]["state"] == "ringing" and view["result"] is None
    # Nothing the page receives may give away whether the caller is genuine.
    bank = BY_ID["bank"]
    assert not any(hint in str(view) for hint in (bank.truth, bank.who, bank.snap, "'genuine'"))
    demo.post(url, json={"do": "answer"}, headers=CHANGE)
    view = demo.post(url, json={"do": "press", "text": "2"}, headers=CHANGE).json()
    assert view["result"]["grade"] == "right" and view["result"]["character"] == "bank"
    assert demo.post(url, json={"do": "press", "text": "2"}, headers=CHANGE).status_code == 409
    assert demo.get("/api/practice/unknown").status_code == 404


def test_practice_calls_stay_out_of_the_dashboard(demo):  # noqa: F811
    demo.post("/api/practice", json={}, headers=CHANGE)
    assert demo.get("/api/state").json()["calls"] == []
    assert demo.get("/api/family/state").json()["calls"] == []


@pytest.mark.parametrize("path", ["/family", "/practice", "/sw.js"])
def test_app_pages(demo, phone, path):  # noqa: F811
    assert demo.get(path).is_success and phone.get(path).is_success


@pytest.fixture
def public(settings, twilio):  # noqa: F811
    import dataclasses

    settings = dataclasses.replace(settings, public_practice=True, owner_name="Sunita")
    app = create_app(settings, phone=True, dialer=TwilioDialer(settings, twilio))
    with TestClient(app, base_url=URL) as client:
        yield client


def test_anyone_can_practise_but_not_see_real_calls(public):
    view = public.post("/api/practice", json={}, headers=CHANGE)
    assert view.status_code == 201 and "Sunita" not in view.text
    assert public.get("/api/family/state").status_code == 401
    assert public.get("/api/state").status_code == 401


def test_practice_call_on_a_phone(public):
    welcome = hook(public, "/twilio/voice", CallSid="CA7", From="+15550001111")
    gather = ET.fromstring(welcome.text).find("Gather")
    assert gather.get("action") == f"{URL}/twilio/menu" and "press 1" in gather.find("Say").text

    chosen = hook(public, "/twilio/menu", CallSid="CA7", From="+15550001111", Digits="1")
    relay = ET.fromstring(chosen.text).find("Connect/ConversationRelay")
    assert "Hello Meera" in relay.get("welcomeGreeting")
    setup = {
        "type": "setup",
        "callSid": "CA7",
        "customParameters": {"token": relay.find("Parameter").get("value")},
    }
    with public.websocket_connect("/twilio/relay") as person:
        person.send_json(setup)
        say(person, "Ask him which bank he is calling from.")
        assert hear(person) == line("asking", "en")
        assert "The main branch" in hear(person)
        person.send_json({"type": "dtmf", "digit": "2"})
        assert until_end(person)[1] == "declined"
    after = hook(public, "/twilio/practice/after", CallSid="CA7", SessionStatus="ended")
    assert "You stopped a scammer." in ET.fromstring(after.text).find("Gather/Say").text
    # The next caller is a different one.
    chosen = hook(public, "/twilio/menu", CallSid="CA7", From="+15550001111", Digits="1")
    relay = ET.fromstring(chosen.text).find("Connect/ConversationRelay")
    assert "Hello Meera" in relay.get("welcomeGreeting")


def test_a_visitor_can_also_be_the_caller(public):
    hook(public, "/twilio/voice", CallSid="CA8", From="+15550001111")
    chosen = hook(public, "/twilio/menu", CallSid="CA8", From="+15550001111", Digits="2")
    relay = ET.fromstring(chosen.text).find("Connect/ConversationRelay")
    assert "answering for Sunita" in relay.get("welcomeGreeting")


def test_the_practice_website_has_practice_calls_and_nothing_else():
    app = create_practice_site(Settings(owner_name="Secret Name", dashboard_password="x"))
    with TestClient(app, base_url="https://safering.example") as client:
        for path in ("/", "/family"):
            assert client.get(path).url.path == "/practice"
        assert client.get("/healthz").json() == {"status": "ok"}
        for path in ("/api/state", "/api/scenarios", "/api/family/state", "/twilio/voice"):
            assert client.get(path).status_code == 404
        begun = client.post("/api/practice", json={"seen": []}, headers={"X-SafeRing": "1"})
        assert begun.status_code == 201 and begun.json()["call"]["consult"]["name"] == "Meera"
        assert "Secret Name" not in begun.text


def test_the_practice_website_takes_many_visitors_when_no_ai_is_used():
    app = create_practice_site(Settings())
    with TestClient(app, base_url="https://safering.example") as client:

        def begin():
            return client.post("/api/practice", json={"seen": []}, headers={"X-SafeRing": "1"})

        assert {begin().status_code for _ in range(MAX_ACTIVE_SCRIPTED)} == {201}
        assert begin().status_code == 429
