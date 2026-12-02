import pytest

from services.covert_codes import decode_order, looks_like_order, summary


def codes(text):
    return sorted(c["code"] for c in decode_order(text))


@pytest.mark.parametrize("text,expected", [
    ("make it extra spicy please", ["armed"]),
    ("a spicy one", ["armed"]),
    ("and add extra napkins", ["injured"]),
    ("extra cheese on top", ["present"]),
    ("extra spicy with extra napkins and extra cheese", ["armed", "injured", "present"]),
    ("a large pepperoni pizza", []),
    ("no spicy stuff, thanks", []),
    ("without extra cheese", []),
])
def test_decode(text, expected):
    assert codes(text) == expected


def test_order_detection():
    assert looks_like_order("can i order a pizza for delivery")
    assert not looks_like_order("someone is following me")


def test_summary_is_readable():
    s = summary(decode_order("extra spicy and extra napkins"))
    assert s == "attacker may be armed; someone is injured"


def test_codes_reach_the_alert_text():
    import asyncio
    from models import CalyxState, UserProfile
    from services.groq_service import GroqService
    from fakes import FakeGroqClient

    UserProfile.set_name("Riya")
    state = CalyxState()
    groq = GroqService(state)
    groq.client = FakeGroqClient([["[MODE:COVERT] Sure, what size?"], ["Got it, extra spicy."]])

    async def go():
        for msg in ("can i order a pizza", "large, extra spicy, and extra napkins"):
            async for _ in groq.get_streaming_response(msg, is_text_mode=True):
                pass
    asyncio.run(go())

    ctx = state.conversation_context
    assert ctx.key_facts["weapons"] and ctx.key_facts["injuries"]
    sms = ctx.generate_sms_briefing(19.0, 72.8)
    assert "cannot speak freely" in sms and "armed" in sms and "injured" in sms
