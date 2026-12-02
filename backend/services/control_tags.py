"""
Parsing of the inline control tags the LLM writes into its replies,
e.g. "[MODE:STEALTH] Stay quiet. [SIGNAL:TIMER]".

Tags never reach the user: the parser strips them from the text stream and
reports them as separate events.
"""

import re
from typing import List, Optional, Tuple

MODE_RE = re.compile(r"\[MODE:([A-Z]+)(?::(\w+))?\]")
SIGNAL_RE = re.compile(r"\[SIGNAL:([A-Z]+)\]")
ANY_TAG_RE = re.compile(r"\[(?:MODE|SIGNAL):[^\]]+\]")

# Signals that drive the app. Other [SIGNAL:X] tags are stripped and ignored.
KNOWN_SIGNALS = ("CALL", "TIMER")

# Event shapes: ("text", str) | ("mode", MODE, persona_or_None) | ("signal", NAME)
Event = Tuple


def strip_tags(text: str) -> str:
    """Remove every control tag from a finished reply."""
    return ANY_TAG_RE.sub("", text).strip()


def find_modes(text: str) -> List[Tuple[str, Optional[str]]]:
    return [(m, p or None) for m, p in MODE_RE.findall(text)]


def find_signals(text: str) -> List[str]:
    return [s for s in KNOWN_SIGNALS if f"[SIGNAL:{s}]" in text]


class TagStreamParser:
    """Turns streamed LLM text into text / mode / signal events.

    Text is held back while an opening bracket is unmatched, so a tag split
    across two chunks is never spoken.
    """

    def __init__(self):
        self.buffer = ""

    def feed(self, chunk: str) -> List[Event]:
        self.buffer += chunk
        events: List[Event] = []
        if "]" in self.buffer:
            for mode, persona in find_modes(self.buffer):
                events.append(("mode", mode, persona))
            for sig in find_signals(self.buffer):
                events.append(("signal", sig))
            self.buffer = MODE_RE.sub("", self.buffer)
            self.buffer = SIGNAL_RE.sub("", self.buffer)
        if self.buffer and "[" not in self.buffer:
            events.append(("text", self.buffer))
            self.buffer = ""
        return events

    def flush(self) -> List[Event]:
        events = [("text", self.buffer)] if self.buffer else []
        self.buffer = ""
        return events
