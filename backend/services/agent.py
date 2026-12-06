"""
One conversational turn, shared by the live WebSocket handler and the
scenario runner (tests/scenarios/run.py), so both exercise the same
prompt, rules and parsing.
"""

from typing import AsyncGenerator, Union

from services.call_control import user_requested_call
from services.groq_service import GroqService


async def respond(groq: GroqService, user_text: str, is_text_mode: bool) -> AsyncGenerator[Union[str, bytes], None]:
    """Yield reply text chunks and control signals (bytes) for one user message.

    Signals: SIGNAL_USER_CALL (rule-based request), SIGNAL_CALL, SIGNAL_TIMER,
    SIGNAL_SAFE (safe word heard).
    """
    if user_requested_call(user_text):
        yield b"SIGNAL_USER_CALL"
    async for chunk in groq.get_streaming_response(user_text, is_text_mode=is_text_mode):
        yield chunk
