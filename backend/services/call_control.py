"""
Call decisions for one browser session: the user-requested call rule, the
AI-requested countdown ([SIGNAL:TIMER]), the inactivity timer and cancel.

Lives outside the WebSocket handler so the scenario runner and the unit
tests drive exactly the code the live agent uses.
"""

import asyncio
import re
from typing import Awaitable, Callable, Optional

import config
from models import CalyxState
from services.latency import RelayTimer

Notify = Callable[[dict], Awaitable[None]]


# "call my emergency contact", "alert my contacts", "call them now", "call for help"
_REQUEST = re.compile(
    r"\b(?:call|alert|ring|phone|text)\s+(?:my\s+)?(?:emergency\s+)?(?:contacts?|guardian)\b"
    r"|\bcall\s+(?:them|someone|for\s+help)\b", re.I)
# The user talking about a call they will make themselves.
_OWN_CALL = re.compile(
    r"\b(?:i|we)\s*(?:'ll|will|need|have|want|got|gotta|am going|'m going|should|must|can)\s+(?:to\s+)?(?:\w+\s+)?call\b", re.I)
# A question about the past ("did you call my contact?"), not a request.
_PAST_QUESTION = re.compile(r"\b(?:did|didn'?t|have|haven'?t|has|hasn'?t|were|was)\s+(?:you|u|they)\b", re.I)


def user_requested_call(text: str) -> bool:
    """The user explicitly asks Calyx to alert their emergency contact.

    Narrow on purpose: everything else is left to the LLM's [SIGNAL:CALL].
    """
    return bool(_REQUEST.search(text)) and not _OWN_CALL.search(text) and not _PAST_QUESTION.search(text)


class CallController:
    def __init__(self, state: CalyxState, relay, notify: Notify,
                 countdown_seconds: float = None, inactivity_seconds: float = None):
        self.state = state
        self.relay = relay
        self.notify = notify
        self.countdown_seconds = config.CALL_COUNTDOWN_SECONDS if countdown_seconds is None else countdown_seconds
        self.inactivity_seconds = config.INACTIVITY_CALL_SECONDS if inactivity_seconds is None else inactivity_seconds
        self.timer_cancelled = False
        self.countdown_task: Optional[asyncio.Task] = None
        self.inactivity_task: Optional[asyncio.Task] = None
        self.closed = False

    # -- the call itself ---------------------------------------------------

    def _incident_summary(self, reason: str) -> str:
        user_name = self.state.profile.get_name()
        ctx = self.state.conversation_context
        if ctx.situation_summary:
            return ctx.situation_summary
        user_msgs = [m["content"] for m in ctx.messages[-5:] if m["role"] == "user" and len(m["content"]) > 5]
        if user_msgs:
            return f"{user_name}: " + ". ".join(user_msgs[-2:])[:150]
        return f"{user_name} triggered {reason}"

    async def trigger_call(self, reason: str = "emergency"):
        print(f">>> [CALL] Triggering call. Reason: {reason}")
        ctx = self.state.conversation_context
        if ctx.relay_timer is None and not self.state.call_active:
            ctx.relay_timer = RelayTimer(getattr(self.relay, "session_id", "") or "none", reason=reason)
            ctx.relay_timer.mark("triggered")
            if reason == "no response detected":
                ctx.relay_timer.mark("silence_detected", ctx.relay_timer.t["triggered"])
        self.state.update_incident_context(self._incident_summary(reason))
        contacts = self.state.profile.get_contacts()
        await self.relay.trigger_emergency_protocol(contacts if contacts else None)
        contact_count = len(contacts) if contacts else 1
        await self.notify({
            "type": "alert_sent",
            "message": f"Calling {contact_count} contact(s)...",
            "contacts": contact_count,
        })

    # -- per-turn bookkeeping ----------------------------------------------

    def begin_turn(self, text: str, is_voice: bool):
        """A new user message arrived: a fresh message re-allows countdowns,
        unless the message itself is a cancel."""
        if is_voice or "cancel" not in text.lower():
            self.timer_cancelled = False
        self.state.reset_interruption()

    async def handle_signal(self, signal: bytes):
        if signal == b"SIGNAL_CALL":
            await self.trigger_call("AI requested call")
        elif signal == b"SIGNAL_TIMER":
            self.start_countdown("AI safety protocol")
        elif signal == b"SIGNAL_USER_CALL":
            await self.trigger_call("user requested")

    # -- countdown ([SIGNAL:TIMER]) ----------------------------------------

    def start_countdown(self, reason: str):
        if self.countdown_task and not self.countdown_task.done():
            self.countdown_task.cancel()
        if not self.timer_cancelled:
            self.countdown_task = asyncio.create_task(self._countdown(reason))

    async def _countdown(self, reason: str):
        try:
            print(f">>> [TIMER] {self.countdown_seconds}s countdown. Reason: {reason}")
            self.state.conversation_context.countdown_status = "running"
            await self.notify({"type": "timer_started", "seconds": int(self.countdown_seconds)})
            await asyncio.sleep(self.countdown_seconds)
            if not self.timer_cancelled:
                self.state.conversation_context.countdown_status = "fired"
                await self.trigger_call(reason)
        except asyncio.CancelledError:
            self.timer_cancelled = True
            self.state.conversation_context.countdown_status = "cancelled"
            if not self.closed:
                await self.notify({"type": "timer_cancelled"})

    def cancel(self):
        """User pressed cancel (or typed 'cancel')."""
        self.timer_cancelled = True
        if self.countdown_task and not self.countdown_task.done():
            self.countdown_task.cancel()

    def countdown_pending(self) -> bool:
        return bool(self.countdown_task and not self.countdown_task.done())

    # -- inactivity (Guardian Relay on silence) ----------------------------

    def start_inactivity(self):
        if self.inactivity_seconds <= 0:
            return
        if self.inactivity_task and not self.inactivity_task.done():
            self.inactivity_task.cancel()
        self.inactivity_task = asyncio.create_task(self._inactivity())

    async def _inactivity(self):
        try:
            await asyncio.sleep(self.inactivity_seconds)
            if not self.timer_cancelled and not self.closed and not self.state.call_active:
                print(f">>> [INACTIVITY] No response for {self.inactivity_seconds:g}s, alerting contacts")
                await self.trigger_call("no response detected")
        except asyncio.CancelledError:
            pass

    def user_activity(self):
        """Any user message or transcript re-arms the silence timer."""
        self.start_inactivity()

    async def close(self):
        self.closed = True
        for task in (self.countdown_task, self.inactivity_task):
            if task and not task.done():
                task.cancel()
