import json
import time
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

import main
import services.groq_service as groq_module
from services.latency import AudioClock, TurnTimer
from services.murf_service import MurfService
from session import SessionRegistry

STAGES = ["speech_end", "transcript_final", "llm_first_token", "first_sentence_to_tts",
          "tts_first_byte", "first_audio_sent", "playback_started"]


def test_audio_clock_maps_stream_time_to_arrival():
    clock = AudioClock(bytes_per_second=32000)       # 16 kHz, 16-bit mono
    clock.add(8192, when=100.000)                    # stream 0.000-0.256 s arrived at t=100.000
    clock.add(8192, when=100.300)                    # stream 0.256-0.512 s arrived at t=100.300
    assert abs(clock.to_monotonic(0.4) - (100.300 - 0.112)) < 1e-9
    assert clock.to_monotonic(5.0) is None


def test_timer_keeps_first_stamp_and_writes_once(tmp_path, monkeypatch):
    log = tmp_path / "latency.jsonl"
    monkeypatch.setenv("CALYX_LATENCY_LOG", "1")
    monkeypatch.setenv("CALYX_LATENCY_LOG_PATH", str(log))
    t = TurnTimer("session-id", turn=1)
    t.mark("llm_first_token", 1.0)
    t.mark("llm_first_token", 2.0)
    t.write()
    t.write()
    lines = log.read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["t"]["llm_first_token"] == 1.0
    assert json.loads(lines[0])["session"] != "session-id"      # anonymised


class FakeDeepgram:
    """Emits one final transcript once some audio has arrived."""

    def __init__(self, state):
        self.cb = None
        self.sent = False

    async def start(self, callback, is_phone=False):
        self.cb = callback
        return True

    async def send_audio(self, data):
        if not self.sent:
            self.sent = True
            now = time.monotonic()
            await self.cb("hello there", {"speech_end": now - 0.3, "transcript_final": now, "endpointing_ms": 300})

    async def stop(self):
        pass


class MockedMurf(MurfService):
    """The real MurfService, with Murf's HTTP API mocked."""

    def __init__(self, state):
        super().__init__(state)
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"ID3fake-mp3-bytes")))


class OkayCompletions:
    async def create(self, **kwargs):
        async def stream():
            for piece in ["[MODE:CALM] ", "Okay."]:
                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=piece))])
        return stream()


class FakeAsyncGroq:
    def __init__(self, *a, **k):
        self.chat = SimpleNamespace(completions=OkayCompletions())


def test_voice_turn_logs_every_stage_in_order(tmp_path, monkeypatch):
    log = tmp_path / "latency.jsonl"
    monkeypatch.setenv("CALYX_LATENCY_LOG", "1")
    monkeypatch.setenv("CALYX_LATENCY_LOG_PATH", str(log))
    monkeypatch.setattr(main, "DeepgramService", FakeDeepgram)
    monkeypatch.setattr(main, "MurfService", MockedMurf)
    monkeypatch.setattr(groq_module, "AsyncGroq", FakeAsyncGroq)
    monkeypatch.setattr(main, "sessions", SessionRegistry(linger_seconds=0))

    with TestClient(main.app).websocket_connect("/ws/chat") as ws:
        ws.send_bytes(b"\x00\x00" * 1600)
        turn_id = None
        while True:
            msg = ws.receive()
            if msg.get("text"):
                data = json.loads(msg["text"])
                if data.get("type") == "turn_audio":
                    turn_id = data["turn_id"]
            elif msg.get("bytes"):
                assert msg["bytes"].startswith(b"ID3") and turn_id == 1
                break
        ws.send_json({"type": "playback_started", "turn_id": turn_id, "client_queue_ms": 12, "output_latency_ms": 40})
        ws.send_json({"type": "silent_mode", "enabled": False})      # make sure the message was handled

    records = [json.loads(line) for line in log.read_text().splitlines()]
    turns = [r for r in records if r["kind"] == "turn"]
    assert len(turns) == 1
    rec = turns[0]
    assert rec["first_in_session"] is True and rec["endpointing_ms"] == 300 and rec["client_queue_ms"] == 12
    stamps = [rec["t"][s] for s in STAGES]
    assert stamps == sorted(stamps)
