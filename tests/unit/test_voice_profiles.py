import asyncio

import pytest

from models import CalyxState
from models.voice_profiles import VOICE_PROFILES
from services.groq_service import GroqService

from fakes import FakeGroqClient


@pytest.mark.parametrize("mode,persona,profile", [
    ("STEALTH", None, "STEALTH"),
    ("COVERT", None, "COVERT"),
    ("CALM", None, "CALM"),
    ("MEDICAL", None, "MEDICAL"),
    ("URGENT", None, "URGENT"),
    ("DECOY", "brother", "DECOY_BROTHER"),
    ("DECOY", "father", "DECOY_FATHER"),
    ("DECOY", "friend", "DECOY_FRIEND"),
    ("DEFAULT", None, "DEFAULT"),
])
def test_set_mode_picks_profile(mode, persona, profile):
    state = CalyxState()
    state.set_mode(mode, persona)
    assert state.voice_profile is VOICE_PROFILES[profile]
    assert state.voice_id == VOICE_PROFILES[profile]["voice_id"]


def test_stealth_turns_on_silent_mode():
    state = CalyxState()
    state.set_mode("STEALTH")
    assert state.silent_mode is True


def test_every_profile_has_valid_murf_fields():
    for name, p in VOICE_PROFILES.items():
        assert set(p) >= {"voice_id", "style", "rate", "pitch", "description"}, name
        assert -50 <= p["rate"] <= 50 and -50 <= p["pitch"] <= 50, name


def _stream(groq, text):
    async def go():
        out = []
        async for chunk in groq.get_streaming_response(text, is_text_mode=True):
            out.append(chunk)
        return out
    return asyncio.run(go())


def test_streamed_mode_tag_switches_voice_and_reaches_no_one():
    state = CalyxState()
    groq = GroqService(state)
    groq.client = FakeGroqClient([["[MODE:", "DECOY:brother] Hey, where ", "are you?"]])
    out = _stream(groq, "hey bro")
    assert state.mode == "DECOY"
    assert state.voice_profile is VOICE_PROFILES["DECOY_BROTHER"]
    assert "".join(c for c in out if isinstance(c, str)).strip() == "Hey, where are you?"


def test_covert_mode_records_code_use():
    state = CalyxState()
    groq = GroqService(state)
    groq.client = FakeGroqClient([["[MODE:COVERT] Large pizza?"]])
    _stream(groq, "can i order a pizza")
    assert state.mode == "COVERT"
    assert state.conversation_context.key_facts["code_used"] == "covert"


def test_signal_tag_becomes_control_bytes():
    state = CalyxState()
    groq = GroqService(state)
    groq.client = FakeGroqClient([["Get out now. [SIGNAL:CALL]"]])
    out = _stream(groq, "there's a fire")
    assert b"SIGNAL_CALL" in out
    assert state.conversation_context.key_facts["time_critical"] is True
