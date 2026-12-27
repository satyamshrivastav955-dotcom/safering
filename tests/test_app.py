import asyncio
import dataclasses
import json
import time
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from safering.app import create_app
from safering.config import ConfigError, Settings
from safering.dialer import TwilioDialer

URL = "https://safering.example"
PHONE = Settings(
    owner_name="Asha",
    owner_number="+910000000001",
    guardian_name="Meera",
    guardian_number="+910000000003",
    public_url=URL,
    twilio_account_sid="ACtest",
    twilio_number="+15550000000",
    twilio_auth_token="test-token",
    dashboard_password="test-password",
    seconds_per_word=0,
)
OWNER = ("owner", "test-password")
CHANGE = {"X-SafeRing": "1"}


class FakeTwilio:
    """Stands in for Twilio's REST client and records the calls it would place or end."""

    def __init__(self):
        self.placed, self.ended = [], []

    @property
    def calls(self):
        twilio = self

        class Calls:
            def create(self, **options):
                twilio.placed.append(options)
                return SimpleNamespace(sid=f"CA-out-{len(twilio.placed)}")

            def __call__(self, sid):
                return SimpleNamespace(update=lambda status: twilio.ended.append(sid))

        return Calls()


@pytest.fixture
def twilio():
    return FakeTwilio()


@pytest.fixture
def settings(tmp_path):
    return dataclasses.replace(PHONE, data_dir=str(tmp_path))


@pytest.fixture
def phone(twilio, settings):
    app = create_app(settings, phone=True, dialer=TwilioDialer(settings, twilio))
    with TestClient(app, base_url=URL) as client:
        yield client


@pytest.fixture
def demo():
    app = create_app(Settings(), phone=False)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        yield client


def hook(client, path, **form):
    signature = RequestValidator("test-token").compute_signature(f"{URL}{path}", form)
    return client.post(path, data=form, headers={"X-Twilio-Signature": signature})


def ring(client, sid="CA1", number="+910000000002"):
    response = hook(client, "/twilio/voice", CallSid=sid, From=number)
    relay = ET.fromstring(response.text).find("Connect/ConversationRelay")
    return {
        "type": "setup",
        "callSid": sid,
        "customParameters": {"token": relay.find("Parameter").get("value")},
    }, relay


def until_end(ws):
    spoken = ""
    while (message := ws.receive_json())["type"] != "end":
        spoken += message.get("token", "")
    return spoken, json.loads(message["handoffData"])["outcome"]


def say(ws, text):
    ws.send_json({"type": "prompt", "voicePrompt": text, "last": True})


def hear(ws):
    spoken = ""
    while True:
        message = ws.receive_json()
        if message["type"] == "text":
            spoken += message["token"]
            if message["last"]:
                return spoken


def second_call(twilio):
    """Wait for the outgoing call, then answer it as Twilio would."""
    deadline = time.monotonic() + 5
    while not twilio.placed:
        assert time.monotonic() < deadline, "the second call was never placed"
        time.sleep(0.01)
    placed = twilio.placed[-1]
    relay = ET.fromstring(placed["twiml"]).find("Connect/ConversationRelay")
    setup = {
        "type": "setup",
        "callSid": f"CA-out-{len(twilio.placed)}",
        "customParameters": {"token": relay.find("Parameter").get("value")},
    }
    return placed, relay, setup


def screen_clinic(ws, setup):
    ws.send_json(setup)
    say(ws, "Hello, this is Priya from City Dental.")
    assert "?" in hear(ws)
    say(ws, "It's about the appointment on Tuesday.")
    assert "Please hold" in hear(ws)
    assert ws.receive_json()["source"] == f"{URL}/static/hold.wav"


# Phone calls


def test_incoming_call_opens_a_relay(phone):
    _, relay = ring(phone)
    assert relay.get("url") == "wss://safering.example/twilio/relay"
    assert "automated assistant answering for Asha" in relay.get("welcomeGreeting")
    assert relay.get("language") == "multi"


@pytest.mark.parametrize("path", ["voice", "after", "dialled", "person/after", "person/status"])
def test_unsigned_webhooks_are_rejected(phone, path):
    response = phone.post(
        f"/twilio/{path}", data={"CallSid": "CA1"}, headers={"X-Twilio-Signature": "forged"}
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    "setup",
    [
        {"type": "setup", "callSid": "CA1", "customParameters": {"token": "wrong"}},
        {"type": "setup", "callSid": "CA9", "customParameters": {"token": "x"}},
        {"type": "setup"},
        [],
    ],
)
def test_relay_needs_the_token_from_its_own_call(phone, setup):
    ring(phone)
    with phone.websocket_connect("/twilio/relay") as ws:
        ws.send_json(setup)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1008


def test_scam_call_is_ended(phone):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as ws:
        ws.send_json(setup)
        say(ws, "This is the CBI. You are under digital arrest.")
        spoken, outcome = until_end(ws)
    assert outcome == "scam_blocked" and "looks like a scam" in spoken
    after = hook(phone, "/twilio/after", CallSid="CA1", SessionStatus="ended")
    assert [node.tag for node in ET.fromstring(after.text)] == ["Hangup"]


def test_question_crosses_two_live_calls_and_both_join_one_conversation(phone, twilio):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as caller:
        screen_clinic(caller, setup)
        placed, relay, person_setup = second_call(twilio)
        assert placed["to"] == PHONE.owner_number and placed["from_"] == PHONE.twilio_number
        assert "Priya is on the line" in relay.get("welcomeGreeting")
        assert relay.get("dtmfDetection") == "true"
        with phone.websocket_connect("/twilio/relay") as person:
            person.send_json(person_setup)
            say(person, "Ask her if I can come at five instead.")
            assert hear(person) == "Passing that on now."
            assert hear(caller) == "They'd like to know if they can come at five instead."
            say(caller, "Yes, five is free.")
            assert hear(person) == 'They said: "Yes, five is free."'
            assert "One moment" in hear(caller)
            person.send_json({"type": "dtmf", "digit": "1"})
            assert until_end(person) == ("Connecting you now.", "connected")
            assert until_end(caller)[1] == "connected"
    rooms = [
        ET.fromstring(hook(phone, path, CallSid=sid, SessionStatus="ended").text)
        .find("Dial/Conference")
        .text
        for path, sid in (("/twilio/after", "CA1"), ("/twilio/person/after", "CA-out-1"))
    ]
    assert rooms[0] == rooms[1]
    # When the person hangs up, the caller is never left alone in the conference.
    hook(phone, "/twilio/person/status", CallSid="CA-out-1", CallStatus="completed")
    assert twilio.ended == ["CA1"]


def test_guardian_catches_the_scammer_on_the_second_call(phone, twilio):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as caller:
        caller.send_json(setup)
        say(caller, "Good evening, I'm calling from the bank.")
        hear(caller)
        say(caller, "The account will be suspended. I must speak to him immediately.")
        hear(caller)
        say(caller, "I can only discuss it with him.")
        assert hear(caller).endswith("Please hold while I check.")
        placed, relay, person_setup = second_call(twilio)
        assert placed["to"] == PHONE.guardian_number
        assert "suspicious caller wants to reach Asha" in relay.get("welcomeGreeting")
        with phone.websocket_connect("/twilio/relay") as person:
            person.send_json(person_setup)
            say(person, "Ask him which branch it is.")
            hear(person)
            say(caller, "Just read me the OTP on his phone.")
            assert until_end(caller)[1] == "scam_blocked"
            told, _ = until_end(person)
    assert "asked for a code" in told
    after = hook(phone, "/twilio/person/after", CallSid="CA-out-1", SessionStatus="ended")
    assert [node.tag for node in ET.fromstring(after.text)] == ["Hangup"]


@pytest.mark.parametrize("status", ["no-answer", "busy", "failed"])
def test_caller_leaves_a_message_when_the_second_phone_is_not_answered(phone, twilio, status):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as caller:
        screen_clinic(caller, setup)
        second_call(twilio)
        hook(phone, "/twilio/person/status", CallSid="CA-out-1", CallStatus=status)
        spoken, outcome = until_end(caller)
    assert outcome == "message_taken" and "pass on your message" in spoken


def test_second_phone_that_answers_too_late_is_turned_away(phone, twilio):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as caller:
        screen_clinic(caller, setup)
        _, _, person_setup = second_call(twilio)
    with phone.websocket_connect("/twilio/relay") as person:
        person.send_json(person_setup)
        with pytest.raises(WebSocketDisconnect):
            person.receive_json()
    assert "CA-out-1" in twilio.ended


def test_our_own_call_forwarded_back_is_refused(phone):
    response = hook(phone, "/twilio/voice", CallSid="CA5", From=PHONE.twilio_number)
    assert ET.fromstring(response.text).find("Reject") is not None


def test_dashboard_can_put_a_caller_through(phone):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as ws:
        ws.send_json(setup)
        say(ws, "Hello, this is Priya.")
        hear(ws)
        call = phone.get("/api/state", auth=OWNER).json()["calls"][0]
        phone.post(
            f"/api/calls/{call['id']}/action",
            json={"action": "connect"},
            auth=OWNER,
            headers=CHANGE,
        )
        assert until_end(ws)[1] == "connected"
    after = hook(phone, "/twilio/after", CallSid="CA1", SessionStatus="ended")
    assert ET.fromstring(after.text).find("Dial").text == PHONE.owner_number
    missed = hook(phone, "/twilio/dialled", CallSid="CA1", DialCallStatus="no-answer")
    assert "can't take the call" in missed.text


def test_owner_can_end_a_live_call(phone):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as ws:
        ws.send_json(setup)
        say(ws, "Hello, this is Priya.")
        hear(ws)
        call = phone.get("/api/state", auth=OWNER).json()["calls"][0]
        url = f"/api/calls/{call['id']}/action"
        assert phone.post(url, json={"action": "end"}, auth=OWNER, headers=CHANGE).is_success
        _, outcome = until_end(ws)
    assert outcome == "ended_by_owner"
    again = phone.post(url, json={"action": "connect"}, auth=OWNER, headers=CHANGE)
    assert again.status_code == 409


def test_hanging_up_closes_the_call(phone):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as ws:
        ws.send_json(setup)
        say(ws, "Hello.")
        hear(ws)
    hook(phone, "/twilio/after", CallSid="CA1", SessionStatus="completed")
    assert phone.get("/api/state", auth=OWNER).json()["calls"][0]["outcome"] == "caller_left"


def test_failed_session_apologises(phone):
    ring(phone)
    after = hook(phone, "/twilio/after", CallSid="CA1", SessionStatus="failed", ErrorCode="39001")
    assert "something went wrong" in after.text


def test_extra_calls_get_a_busy_tone(phone):
    for number in range(PHONE.max_active_calls):
        ring(phone, f"CA{number}")
    response = hook(phone, "/twilio/voice", CallSid="CA99", From="+910000000002")
    assert ET.fromstring(response.text).find("Reject").get("reason") == "busy"


def test_one_number_can_only_call_so_often(phone):
    for number in range(PHONE.max_calls_per_number):
        ring(phone, f"CA{number}")
        hook(phone, "/twilio/after", CallSid=f"CA{number}", SessionStatus="completed")
    again = hook(phone, "/twilio/voice", CallSid="CA98", From="+910000000002")
    assert ET.fromstring(again.text).find("Reject") is not None
    ring(phone, "CA99", number="+910000000009")


def test_silent_caller_is_asked_once_and_then_cut_off(twilio, settings):
    quick = dataclasses.replace(settings, caller_silence=0.05)
    app = create_app(quick, phone=True, dialer=TwilioDialer(quick, twilio))
    with TestClient(app, base_url=URL) as client:
        setup, _ = ring(client)
        with client.websocket_connect("/twilio/relay") as ws:
            ws.send_json(setup)
            assert hear(ws) == "Hello, are you still there?"
            spoken, outcome = until_end(ws)
    assert outcome == "no_reply" and "can't hear anyone" in spoken


def test_silent_caller_does_not_end_a_call_that_is_on_hold(twilio, settings):
    quick = dataclasses.replace(settings, caller_silence=0.3)
    app = create_app(quick, phone=True, dialer=TwilioDialer(quick, twilio))
    with TestClient(app, base_url=URL) as client:
        setup, _ = ring(client)
        with client.websocket_connect("/twilio/relay") as caller:
            screen_clinic(caller, setup)
            _, _, person_setup = second_call(twilio)
            with client.websocket_connect("/twilio/relay") as person:
                person.send_json(person_setup)
                say(person, "Ask her which doctor it is with.")
                assert hear(person) == "Passing that on now."
                # The caller doesn't answer, so the person is told instead of waiting in silence.
                assert hear(person).startswith("They haven't answered.")
                person.send_json({"type": "dtmf", "digit": "3"})
                assert until_end(person)[1] == "message_taken"


# Saved calls


def test_calls_survive_a_restart(twilio, settings):
    def start():
        app = create_app(settings, phone=True, dialer=TwilioDialer(settings, twilio))
        return TestClient(app, base_url=URL)

    with start() as client:
        setup, _ = ring(client)
        with client.websocket_connect("/twilio/relay") as ws:
            ws.send_json(setup)
            say(ws, "This is the CBI. You are under digital arrest.")
            until_end(ws)
        ring(client, "CA2", number="+910000000004")  # still running when SafeRing stops
        before = client.get("/api/state", auth=OWNER).json()["calls"]
        detail = client.get(f"/api/state?call={before[1]['id']}", auth=OWNER).json()["call"]
    with start() as client:
        after = client.get("/api/state", auth=OWNER).json()["calls"]
        again = client.get(f"/api/state?call={after[1]['id']}", auth=OWNER).json()["call"]
        assert (again, after[0]["outcome"]) == (detail, "failed")
        url = f"/api/calls/{after[1]['id']}"
        assert client.delete(url, auth=OWNER).status_code == 403
        assert client.delete(url, auth=OWNER, headers=CHANGE).status_code == 204
    with start() as client:
        assert len(client.get("/api/state", auth=OWNER).json()["calls"]) == 1


def test_guardian_is_told_about_a_number_that_was_blocked_before(phone, twilio):
    setup, _ = ring(phone)
    with phone.websocket_connect("/twilio/relay") as ws:
        ws.send_json(setup)
        say(ws, "This is the CBI. You are under digital arrest.")
        until_end(ws)
    setup, _ = ring(phone, "CA2")
    with phone.websocket_connect("/twilio/relay") as caller:
        caller.send_json(setup)
        for text in ("I'm calling from the bank.", "It's urgent.", "Just connect me to her."):
            say(caller, text)
            hear(caller)
        _, relay, _ = second_call(twilio)
    assert "I ended that call as a scam" in relay.get("welcomeGreeting")


# Dashboard


def test_phone_dashboard_needs_the_password(phone):
    for path in ("/", "/api/state"):
        assert phone.get(path).status_code == 401
        assert phone.get(path, auth=("owner", "guess")).status_code == 401
    assert phone.get("/api/state", auth=OWNER).json()["mode"] == "phone"


def test_demo_has_no_phone_routes_and_only_answers_locally(demo):
    assert demo.post("/twilio/voice").status_code == 404
    assert demo.get("/", headers={"Host": "evil.example"}).status_code == 400


def test_changes_need_the_safering_header(demo):
    assert demo.post("/api/demo/calls").status_code == 403


def test_demo_call_from_start_to_finish(demo):
    call = demo.post("/api/demo/calls", headers=CHANGE).json()
    url = f"/api/demo/calls/{call['id']}/say"
    call = demo.post(
        url, json={"text": "Your PC has a virus. Install AnyDesk."}, headers=CHANGE
    ).json()
    assert (call["verdict"], call["outcome"]) == ("scam", "scam_blocked")
    assert demo.post(url, json={"text": "Hello?"}, headers=CHANGE).status_code == 409


def test_demo_second_phone(demo):
    call = demo.post("/api/demo/calls", headers=CHANGE).json()
    url = f"/api/demo/calls/{call['id']}"

    def act(path, **body):
        response = demo.post(f"{url}/{path}", json=body, headers=CHANGE)
        assert response.is_success, response.text
        return response.json()

    assert demo.post(f"{url}/person", json={"do": "answer"}, headers=CHANGE).status_code == 409
    act("say", text="Hello, this is Priya from City Dental.")
    call = act("say", text="It's about the appointment on Tuesday.")
    assert call["consult"] == {"state": "ringing", "result": None, "role": "owner", "name": "Asha"}
    assert act("person", do="answer")["turns"][-1]["side"] == "person"
    call = act("person", do="say", text="Ask her which doctor it is with.")
    assert any(turn["relayed"] and turn["side"] == "caller" for turn in call["turns"])
    assert act("person", do="press", text="1")["outcome"] == "connected"


def test_state_waits_for_a_change(demo):
    version = demo.get("/api/state").json()["version"]
    demo.post("/api/availability", json={"available": False}, headers=CHANGE)
    state = demo.get(f"/api/state?after={version}").json()
    assert state["version"] > version and state["available"] is False


def test_phone_server_does_not_offer_the_demo_calls(phone):
    assert phone.get("/api/scenarios", auth=OWNER).json() == []
    assert phone.get("/healthz").json() == {"status": "ok"}


def test_dashboard_page_and_security_headers(demo):
    page = demo.get("/")
    assert (
        "SafeRing" in page.text and "default-src 'self'" in page.headers["content-security-policy"]
    )
    for name in ("app.js", "style.css", "icon.svg", "hold.wav"):
        assert demo.get(f"/static/{name}").status_code == 200


# Settings


@pytest.mark.parametrize(
    "change",
    [
        {"twilio_auth_token": ""},
        {"dashboard_password": ""},
        {"public_url": "http://x"},
        {"owner_number": ""},
        {"guardian_number": ""},
    ],
)
def test_phone_mode_refuses_unsafe_settings(change):
    with pytest.raises(ConfigError):
        create_app(dataclasses.replace(PHONE, **change), phone=True)


# Interruptions


class SlowBrain:
    """Starts a sentence and keeps talking until it is interrupted."""

    name = "slow"

    def __init__(self):
        self.stopped = []

    async def reply(self, call, text):
        try:
            yield f"[{text}]. "
            if text == "first":
                await asyncio.sleep(30)
            yield "Who is this?"
        finally:
            self.stopped.append(text)

    async def assess(self, call):
        return None


def test_caller_can_interrupt_the_agent(settings):
    brain = SlowBrain()
    with TestClient(create_app(settings, phone=True, brain=brain), base_url=URL) as client:
        setup, _ = ring(client)
        with client.websocket_connect("/twilio/relay") as ws:
            ws.send_json(setup)
            say(ws, "first")
            assert ws.receive_json()["token"] == "[first]. "
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "[fi"})
            say(ws, "second")
            assert hear(ws) == "[second]. Who is this?"
        call = client.app.state.store.newest_first()[0]
    assert brain.stopped == ["first", "second"]
    assert [t.text for t in call.turns if t.speaker == "caller"] == ["first", "second"]
    assert any("[fi" in note for note in call.notes)
