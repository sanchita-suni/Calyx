import asyncio
import importlib.util
import os
import sys
from types import SimpleNamespace

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCENARIOS = os.path.join(ROOT, "tests", "scenarios")
sys.path.insert(0, SCENARIOS)
spec = importlib.util.spec_from_file_location("scenario_run", os.path.join(SCENARIOS, "run.py"))
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


def response(message):
    return httpx.Response(429, json={"error": {"message": message, "type": "tokens"}})


def test_daily_quota_is_recognised_without_the_org_id():
    msg = ("Rate limit reached for model `m` in organization `org_secret123` service tier `on_demand` "
           "on tokens per day (TPD): Limit 200000, Used 198995, Requested 1924. Please try again in 6m37.008s.")
    out = run.daily_limit_message(response(msg))
    assert "tokens per day (TPD)" in out and "limit 200000, used 198995" in out and "6m37.008s" in out
    assert "org_secret123" not in out


class RecordingCompletions:
    """Fake Groq that tells the runner's limiter every request succeeded."""

    def __init__(self, limiter, replies):
        self.limiter, self.replies = limiter, list(replies)

    async def create(self, **kwargs):
        self.limiter.statuses.append(200)
        pieces = self.replies.pop(0)

        async def stream():
            for p in pieces:
                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=p))])
        return stream()


def test_run_once_drives_the_real_agent_and_relay_offline():
    suite = {"user_name": "Riya", "contact": {"name": "Mom", "phone": "+15550000001"}}
    case = {"id": "pizza", "category": "covert", "call": True, "modes": ["COVERT"],
            "turns": ["can i order a pizza", "extra spicy please"]}
    limiter = run.RateLimiter(min_gap=0)
    client = SimpleNamespace(chat=SimpleNamespace(completions=RecordingCompletions(limiter, [
        ["[MODE:COVERT] ", "Sure, what size?"],
        ["[MODE:COVERT] [SIGNAL:CALL] ", "Extra spicy, got it."],
    ])))

    turns, events = asyncio.run(run.run_once(case, suite, client, limiter))
    assert [t["mode"] for t in turns] == ["COVERT", "COVERT"]
    assert turns[1]["reply"] == "Extra spicy, got it." and "SIGNAL_CALL" in turns[1]["signals"]
    assert {(e["kind"], e["to"]) for e in events} >= {("sms", "Mom"), ("call", "Mom")}

    graded = asyncio.run(run.grade(case, turns, events, judge=None))
    assert graded["passed"] and graded["call_signal"]


def test_per_minute_limit_is_not_a_daily_stop():
    msg = "Rate limit reached ... on tokens per minute (TPM): Limit 8000, Used 7000, Requested 1900."
    assert run.daily_limit_message(response(msg)) is None
