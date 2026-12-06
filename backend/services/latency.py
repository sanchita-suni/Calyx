"""
Latency instrumentation. One JSON line per voice turn (and per Guardian Relay
call) goes to backend/logs/latency.jsonl; tools/latency_report.py summarises it.

All stamps are time.monotonic() seconds taken on the server. The browser's
playback stamp is the moment its 'playback_started' message arrives.
"""

import hashlib
import json
import os
import threading
import time
from typing import Optional

import config

LOG_DIR = os.path.join(config.BACKEND_DIR, "logs")
LOG_PATH = os.path.join(LOG_DIR, "latency.jsonl")
_lock = threading.Lock()


def enabled() -> bool:
    return os.getenv("CALYX_LATENCY_LOG", "1") != "0"


def anon(session_id: str) -> str:
    """Short, one-way label for a session (the real id is a lookup key)."""
    return hashlib.sha256(session_id.encode()).hexdigest()[:8]


def _write(record: dict):
    if not enabled():
        return
    path = os.getenv("CALYX_LATENCY_LOG_PATH") or LOG_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _lock, open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


class StageTimer:
    """Collects first-occurrence timestamps and writes them once."""

    kind = "turn"

    def __init__(self, session_id: str, **fields):
        self.session = anon(session_id)
        self.fields = fields
        self.t = {}
        self.written = False

    def mark(self, stage: str, when: Optional[float] = None):
        if stage not in self.t:
            self.t[stage] = time.monotonic() if when is None else when

    def write(self, **extra):
        if self.written:
            return
        self.written = True
        _write({"kind": self.kind, "session": self.session, **self.fields, **extra,
                "t": {k: round(v, 4) for k, v in self.t.items()}})


class TurnTimer(StageTimer):
    kind = "turn"


class RelayTimer(StageTimer):
    kind = "relay"


class AudioClock:
    """Maps a position in the uploaded audio stream to the moment it arrived.

    Deepgram reports word times in stream seconds. We record when each audio
    chunk arrived, so the end of the last word can be placed on the server
    clock: arrival of the chunk holding it, minus the audio after it in that
    chunk.
    """

    def __init__(self, bytes_per_second: int):
        self.bps = bytes_per_second
        self.total = 0
        self.marks = []        # (stream seconds at end of chunk, monotonic arrival)

    def add(self, nbytes: int, when: Optional[float] = None):
        self.total += nbytes
        self.marks.append((self.total / self.bps, time.monotonic() if when is None else when))
        if len(self.marks) > 4000:
            self.marks = self.marks[-2000:]

    def to_monotonic(self, stream_seconds: float) -> Optional[float]:
        for end, arrived in self.marks:
            if end >= stream_seconds:
                return arrived - (end - stream_seconds)
        return None
