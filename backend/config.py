"""
Runtime settings, read from backend/.env (and the process environment).

Keys are only ever read from the environment; nothing here logs them.
"""

import os

from dotenv import load_dotenv

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BACKEND_DIR, ".env"))

# Groq retired llama-3.1-8b-instant and no longer serves a Llama chat model,
# so the default is Qwen. Any Groq chat model id works here.
GROQ_MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")


def _default_reasoning_effort(model: str):
    if model.startswith("qwen/"):
        return "none"   # skip the thinking phase: it only adds latency here
    if model.startswith("openai/gpt-oss"):
        return "low"    # gpt-oss cannot turn reasoning off
    return None


GROQ_REASONING_EFFORT = os.getenv("GROQ_REASONING_EFFORT") or _default_reasoning_effort(GROQ_MODEL)
GROQ_MAX_TOKENS = int(os.getenv("GROQ_MAX_TOKENS", "150"))


def groq_extra_args() -> dict:
    """Extra keyword arguments for chat.completions.create for the chosen model."""
    args = {}
    if GROQ_REASONING_EFFORT:
        args["reasoning_effort"] = GROQ_REASONING_EFFORT
    if GROQ_MODEL.startswith("openai/gpt-oss"):
        args["include_reasoning"] = False
    return args


# Guardian Relay: seconds of silence before contacts are alerted. 0 turns it off.
INACTIVITY_CALL_SECONDS = float(os.getenv("INACTIVITY_CALL_SECONDS", "10"))
# Countdown shown before an AI-requested call ([SIGNAL:TIMER]).
CALL_COUNTDOWN_SECONDS = float(os.getenv("CALL_COUNTDOWN_SECONDS", "5"))
