import asyncio

from models import CalyxState
from services.groq_service import GroqService

from fakes import FakeGroqClient


def turn(groq, text):
    async def go():
        return [c async for c in groq.get_streaming_response(text)]
    return asyncio.run(go())


def test_note_is_sent_before_the_user_message_but_not_stored():
    state = CalyxState()
    groq = GroqService(state)
    groq.client = FakeGroqClient([["Okay."]])
    turn(groq, "hello")
    sent = groq.client.chat.completions.calls[0]["messages"]
    assert sent[-1] == {"role": "user", "content": "hello"}
    assert sent[-2]["role"] == "system" and sent[-2]["content"].startswith("SESSION STATE")
    assert not any(m["content"].startswith("SESSION STATE") for m in groq.memory)


def test_note_reports_real_alerts_only():
    state = CalyxState()
    groq = GroqService(state)
    assert "Nobody has been texted or called yet" in groq.session_state_note()
    state.conversation_context.record_alert("sms", "Mom")
    state.conversation_context.record_alert("call", "Mom")
    note = groq.session_state_note()
    assert "SMS sent to Mom" in note and "phone call placed to Mom" in note


def test_asking_about_calling_is_remembered_once():
    state = CalyxState()
    groq = GroqService(state)
    groq.client = FakeGroqClient([["I'm not sure what's happening. Should I call your emergency contact?"],
                                  ["Okay. Tell me where you are?"]])
    turn(groq, "help")
    assert state.conversation_context.asked_call_turn == 1
    turn(groq, "i don't know")
    assert state.conversation_context.asked_call_turn == 1
    note = groq.session_state_note()
    assert "Do NOT ask again" in note and "Should I call your emergency contact?" in note


def test_countdown_status_is_reported():
    state = CalyxState()
    groq = GroqService(state)
    state.conversation_context.countdown_status = "cancelled"
    assert "cancelled the alert countdown" in groq.session_state_note()
