"""Two users at once must never see each other's location, contacts or transcript."""

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main
import services.groq_service as groq_module
import services.guardian_relay as relay_module
from session import SessionRegistry


class FakeDeepgram:
    def __init__(self, state):
        pass

    async def start(self, callback, is_phone=False):
        return False      # text-only session

    async def send_audio(self, data):
        pass

    async def stop(self):
        pass


class FakeMurf:
    spoken = []

    def __init__(self, state):
        pass

    async def stream_audio(self, text_stream):
        async for chunk in text_stream:
            if isinstance(chunk, bytes):
                yield chunk

    async def generate_phone_audio(self, text):
        FakeMurf.spoken.append(text)
        yield b"\x00\x00" * 80

    async def close(self):
        pass


class EchoCompletions:
    """Replies with the user name from the system prompt and the last message."""

    async def create(self, messages, **kwargs):
        system = messages[0]["content"]
        name = re.search(r"The user's name is (\w+)", system)
        reply = f"Hello {name.group(1) if name else '?'}. You said: {messages[-1]['content']}"

        async def stream():
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=reply))])
        return stream()


class FakeAsyncGroq:
    def __init__(self, *a, **k):
        self.chat = SimpleNamespace(completions=EchoCompletions())


class RecordingTwilio:
    sms, calls = [], []

    def __init__(self, *a, **k):
        self.messages = SimpleNamespace(create=self._sms)
        self.calls_api = SimpleNamespace(create=self._call)

    @property
    def calls(self):  # noqa: F811  (Twilio exposes .calls.create)
        return self.calls_api

    def _sms(self, body, from_, to):
        RecordingTwilio.sms.append({"to": to, "body": body})

    def _call(self, twiml, to, from_):
        RecordingTwilio.calls_log.append({"to": to, "twiml": twiml})
        return SimpleNamespace(sid="CA1")


RecordingTwilio.calls_log = []


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "DeepgramService", FakeDeepgram)
    monkeypatch.setattr(main, "MurfService", FakeMurf)
    monkeypatch.setattr(groq_module, "AsyncGroq", FakeAsyncGroq)
    monkeypatch.setattr(relay_module, "TwilioClient", RecordingTwilio)
    monkeypatch.setenv("NGROK_DOMAIN", "calyx.test")
    monkeypatch.setattr(main, "sessions", SessionRegistry(linger_seconds=0))
    RecordingTwilio.sms.clear()
    RecordingTwilio.calls_log.clear()
    FakeMurf.spoken.clear()
    return TestClient(main.app)


def recv(ws, kind):
    while True:
        msg = ws.receive_json()
        if msg.get("type") == kind:
            return msg


def by_name(name):
    return next(s for s in main.sessions._sessions.values() if s.profile.get_name() == name)


def test_two_concurrent_users_are_isolated(client):
    with client.websocket_connect("/ws/chat") as a, client.websocket_connect("/ws/chat") as b:
        a.send_json({"type": "user_profile", "name": "Asha", "contacts": [{"name": "Anil", "phone": "+15550000011"}]})
        b.send_json({"type": "user_profile", "name": "Bela", "contacts": [{"name": "Bina", "phone": "+15550000022"}]})
        a.send_json({"type": "location", "coords": "12.97,77.59"})
        b.send_json({"type": "location", "coords": "28.61,77.20"})
        a.send_json({"type": "text_message", "content": "alpha message"})
        b.send_json({"type": "text_message", "content": "bravo message"})

        ra = recv(a, "ai_text_response")["content"]
        rb = recv(b, "ai_text_response")["content"]
        assert "Asha" in ra and "alpha" in ra and "Bela" not in ra and "bravo" not in ra
        assert "Bela" in rb and "bravo" in rb and "Asha" not in rb and "alpha" not in rb

        # Server-side state is separate too.
        sa, sb = by_name("Asha"), by_name("Bela")
        assert sa is not sb and sa.id != sb.id
        assert sa.location.get_coords() == (12.97, 77.59)
        assert sb.location.get_coords() == (28.61, 77.20)
        assert [c["name"] for c in sa.profile.get_contacts()] == ["Anil"]
        assert [c["name"] for c in sb.profile.get_contacts()] == ["Bina"]
        a_said = " ".join(m["content"] for m in sa.context.messages)
        b_said = " ".join(m["content"] for m in sb.context.messages)
        assert "alpha" in a_said and "bravo" not in a_said
        assert "bravo" in b_said and "alpha" not in b_said

        # Asha's SOS reaches only Asha's contact, with Asha's location and session.
        a.send_json({"type": "sos"})
        recv(a, "alert_sent")
        assert [m["to"] for m in RecordingTwilio.sms] == ["+15550000011"]
        assert "12.97" in RecordingTwilio.sms[0]["body"] and "28.61" not in RecordingTwilio.sms[0]["body"]
        assert len(RecordingTwilio.calls_log) == 1
        assert f'value="{sa.id}"' in RecordingTwilio.calls_log[0]["twiml"]
        assert not sb.state.call_active

        # The phone call finds Asha's session from the stream's custom parameter.
        with client.websocket_connect("/ws/twilio") as phone:
            phone.send_json({"event": "start", "start": {"streamSid": "MZ1", "customParameters": {"session_id": sa.id}}})
            first = phone.receive_json()
            assert first["event"] == "media" and first["streamSid"] == "MZ1"
            phone.receive_json()
            phone.send_json({"event": "stop"})
        spoken = " ".join(FakeMurf.spoken)
        assert "Asha needs your help" in spoken and "Bela" not in spoken
        assert any(al["kind"] == "call_answered" for al in sa.context.alerts)
        assert not sb.context.alerts


def test_unknown_session_gets_a_generic_call(client):
    with client.websocket_connect("/ws/twilio") as phone:
        phone.send_json({"event": "start", "start": {"streamSid": "MZ2", "customParameters": {"session_id": "nope"}}})
        assert phone.receive_json()["event"] == "media"
        phone.receive_json()
        phone.send_json({"event": "stop"})
    assert "User needs your help" in " ".join(FakeMurf.spoken)
