import asyncio

from models import CalyxState
from services.call_control import CallController, user_requested_call

from fakes import FakeRelay


def make(countdown=0.05, inactivity=0):
    state = CalyxState()
    relay = FakeRelay(state)
    sent = []

    async def notify(msg):
        sent.append(msg)
    return CallController(state, relay, notify, countdown_seconds=countdown, inactivity_seconds=inactivity), relay, sent


def test_countdown_calls_when_not_cancelled():
    async def go():
        calls, relay, sent = make()
        calls.start_countdown("test")
        await asyncio.sleep(0.15)
        return relay, sent
    relay, sent = asyncio.run(go())
    assert len(relay.triggered) == 1
    assert sent[0]["type"] == "timer_started" and sent[-1]["type"] == "alert_sent"


def test_cancel_stops_the_call():
    async def go():
        calls, relay, sent = make(countdown=0.1)
        calls.start_countdown("test")
        await asyncio.sleep(0.02)
        calls.cancel()
        await asyncio.sleep(0.2)
        return relay, sent
    relay, sent = asyncio.run(go())
    assert relay.triggered == []
    assert {"type": "timer_cancelled"} in sent


def test_after_cancel_no_new_countdown_until_next_message():
    async def go():
        calls, relay, _ = make()
        calls.cancel()
        calls.start_countdown("again")          # refused: user just cancelled
        await asyncio.sleep(0.1)
        refused = len(relay.triggered)
        calls.begin_turn("ok what now", is_voice=False)
        calls.start_countdown("again")          # a new message re-allows it
        await asyncio.sleep(0.1)
        return refused, len(relay.triggered)
    refused, after = asyncio.run(go())
    assert refused == 0 and after == 1


def test_typed_cancel_keeps_the_cancel():
    calls, _, _ = make()
    calls.cancel()
    calls.begin_turn("cancel", is_voice=False)
    assert calls.timer_cancelled is True


def test_inactivity_alerts_once_after_silence():
    async def go():
        calls, relay, _ = make(inactivity=0.05)
        calls.start_inactivity()
        await asyncio.sleep(0.15)
        return relay
    assert len(asyncio.run(go()).triggered) == 1


def test_activity_rearms_inactivity_and_zero_disables_it():
    async def go():
        calls, relay, _ = make(inactivity=0.1)
        calls.start_inactivity()
        for _ in range(3):
            await asyncio.sleep(0.05)
            calls.user_activity()
        early = len(relay.triggered)
        off, relay_off, _ = make(inactivity=0)
        off.start_inactivity()
        await asyncio.sleep(0.05)
        await calls.close()
        return early, relay_off
    early, relay_off = asyncio.run(go())
    assert early == 0
    assert relay_off.triggered == []


import pytest


@pytest.mark.parametrize("text", [
    "call my emergency contact", "please alert my contacts now", "call them now",
    "call for help!", "can you call my emergency contact",
])
def test_explicit_requests_call(text):
    assert user_requested_call(text)


@pytest.mark.parametrize("text", [
    "i need to call my mom now to tell her i'll be late",   # the user's own call
    "didn't you already call my emergency contact",         # question about the past
    "have you called my contacts?",
    "i'm fine",
])
def test_other_mentions_of_calling_do_not(text):
    assert not user_requested_call(text)
