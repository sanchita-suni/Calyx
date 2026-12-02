import importlib.util
import os
import sys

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


def test_per_minute_limit_is_not_a_daily_stop():
    msg = "Rate limit reached ... on tokens per minute (TPM): Limit 8000, Used 7000, Requested 1900."
    assert run.daily_limit_message(response(msg)) is None
