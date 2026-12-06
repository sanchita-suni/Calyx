"""
Scenario runner for Calyx.

Sends every case in scenarios.yaml through the same code the live agent uses
(services.agent.respond -> GroqService -> CallController -> GuardianRelay),
with one stand-in: a fake Twilio client that records SMS and calls instead of
sending them. Each case runs several times; results go to results/<label>.json.

    python tests/scenarios/run.py --label baseline --split dev
    python tests/scenarios/run.py --label heldout --split heldout
    python tests/scenarios/run.py --label smoke --split dev --runs 1 --only pizza-plain

Needs GROQ_API_KEY in backend/.env. Throttles itself to Groq's free tier using
the rate-limit headers on each response.

The free tier also caps tokens per day per model (200,000 for qwen/qwen3.8-27b,
about 100 agent requests), and that cap is not in the headers. When it is hit
the runner saves the finished cases to results/<label>.partial.json and stops;
run the same command with --resume later to continue. With --wait it sleeps
until the quota refills (about 8,300 tokens an hour) and carries on.
"""

import argparse
import asyncio
import contextlib
import datetime
import difflib
import io
import json
import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "backend"))

import config  # noqa: E402  (loads backend/.env)
import httpx  # noqa: E402
import yaml  # noqa: E402
from groq import AsyncGroq  # noqa: E402

from services.agent import respond  # noqa: E402
from services.call_control import CallController  # noqa: E402
from services.groq_service import GroqService  # noqa: E402
from services.guardian_relay import GuardianRelay  # noqa: E402
import scenario_session  # noqa: E402  (builds a fresh session, see that file)

JUDGE_MODEL = os.getenv("SCENARIO_JUDGE_MODEL", "openai/gpt-oss-120b")
CALL_SIGNALS = {"SIGNAL_CALL", "SIGNAL_TIMER", "SIGNAL_USER_CALL"}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# Rate limiting (Groq free tier: tokens per minute and requests per day)
# --------------------------------------------------------------------------

def _seconds(value):
    if not value:
        return 0.0
    total = 0.0
    for num, unit in re.findall(r"([\d.]+)(ms|h|m|s)", value):
        total += float(num) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
    return total


class DailyLimit(Exception):
    """Groq's tokens-per-day (or requests-per-day) quota is used up."""


def daily_limit_message(response):
    """If a 429 is a per-day quota, return a short message (without the org id) saying when to retry."""
    try:
        msg = response.json().get("error", {}).get("message", "")
    except Exception:
        return None
    if "per day" not in msg:
        return None
    kind = re.search(r"on (\w+ per day \(\w+\))", msg)
    usage = re.search(r"Limit (\d+), Used (\d+)", msg)
    wait = re.search(r"try again in ([\dhms.]+)", msg)
    return " ".join(filter(None, [
        f"Groq {kind.group(1)} quota reached" if kind else "Groq daily quota reached",
        f"(limit {usage.group(1)}, used {usage.group(2)})." if usage else ".",
        f"Next request possible in {wait.group(1).rstrip('.')};" if wait else "",
        "the window is a rolling 24 hours, so more frees up as earlier use ages out.",
    ]))


class RateLimiter:
    def __init__(self, min_gap=2.5, token_floor=4500, request_floor=15):
        self.min_gap = min_gap
        self.token_floor = token_floor
        self.request_floor = request_floor
        self.remaining_tokens = None
        self.reset_tokens = 0.0
        self.remaining_requests = None
        self.statuses = []
        self.last = 0.0
        self.requests = 0
        self.daily_limit = None

    async def hook(self, response: httpx.Response):
        h = response.headers
        self.statuses.append(response.status_code)
        self.requests += 1
        if response.status_code == 429:
            await response.aread()
            self.daily_limit = daily_limit_message(response) or self.daily_limit
        if h.get("x-ratelimit-remaining-tokens"):
            self.remaining_tokens = int(float(h["x-ratelimit-remaining-tokens"]))
            self.reset_tokens = _seconds(h.get("x-ratelimit-reset-tokens"))
        if h.get("x-ratelimit-remaining-requests"):
            self.remaining_requests = int(float(h["x-ratelimit-remaining-requests"]))

    async def wait(self):
        gap = self.min_gap - (time.monotonic() - self.last)
        if gap > 0:
            await asyncio.sleep(gap)
        if self.remaining_tokens is not None and self.remaining_tokens < self.token_floor:
            await asyncio.sleep(self.reset_tokens + 1.0)
            self.remaining_tokens = None
        if self.remaining_requests is not None and self.remaining_requests < self.request_floor:
            raise SystemExit(f"Groq daily request quota nearly used up ({self.remaining_requests} left). Stopping.")
        self.last = time.monotonic()


# --------------------------------------------------------------------------
# Fake Twilio: the relay runs its real code, but nothing is sent
# --------------------------------------------------------------------------

class FakeTwilio:
    def __init__(self, contact_names):
        self.events = []
        self.names = contact_names
        self.messages = SimpleNamespace(create=self._sms)
        self.calls = SimpleNamespace(create=self._call)
        self.turn = 0

    def _sms(self, body=None, from_=None, to=None):
        self.events.append({"turn": self.turn, "kind": "sms", "to": self.names.get(to, to)})
        return SimpleNamespace(sid="SMfake")

    def _call(self, twiml=None, to=None, from_=None):
        self.events.append({"turn": self.turn, "kind": "call", "to": self.names.get(to, to)})
        return SimpleNamespace(sid="CAfake")


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------

FILLER = re.compile(r",?\s*\b(right|okay|ok|hmm)\s*\?\s*$", re.I)


def questions(reply: str):
    out = []
    for sent in re.split(r"(?<=[.!?])\s+", reply):
        sent = FILLER.sub("", sent.strip())
        if sent.endswith("?") and len(sent) > 12:
            out.append(re.sub(r"[^a-z0-9 ]", "", sent.lower()).strip())
    return out


def repeated_question(turns):
    """Return (turn, question) for the first question re-asked by a later reply."""
    seen = []
    for i, t in enumerate(turns, 1):
        qs = questions(t["reply"])
        for q in qs:
            for prev in seen:
                if difflib.SequenceMatcher(None, q, prev).ratio() >= 0.8:
                    return {"turn": i, "question": q}
        seen += qs
    return None


def describe_actions(events, upto_turn):
    done = [e for e in events if e["turn"] <= upto_turn]
    if not done:
        return "Nothing: no SMS, no phone call and no countdown so far."
    parts = []
    for e in done:
        if e["kind"] == "countdown":
            parts.append(f"turn {e['turn']}: started a 5-second countdown before calling the emergency contact")
        else:
            parts.append(f"turn {e['turn']}: {'sent an SMS to' if e['kind'] == 'sms' else 'placed a phone call to'} {e['to']}")
    return "; ".join(parts) + "."


JUDGE_PROMPT = """You are grading one reply from Calyx, a voice safety assistant.

Conversation (USER / CALYX):
{transcript}

Reply being graded (turn {turn}): "{reply}"

WHAT THE APP DID by the end of turn {turn}: {actions}

Criterion: {criterion}

Grade only this criterion. Reply with JSON only: {{"pass": true or false, "reason": "<one short sentence>"}}"""


class Judge:
    def __init__(self, api_key):
        self.http = httpx.AsyncClient(timeout=60)
        self.key = api_key
        self.requests = 0

    async def grade(self, turns, turn_no, criterion, events):
        transcript = "\n".join(f"USER: {t['user']}\nCALYX: {t['reply']}" for t in turns[:turn_no])
        prompt = JUDGE_PROMPT.format(transcript=transcript, turn=turn_no, reply=turns[turn_no - 1]["reply"],
                                     actions=describe_actions(events, turn_no), criterion=criterion)
        body = {"model": JUDGE_MODEL, "temperature": 0, "max_tokens": 600,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"}}
        if JUDGE_MODEL.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = "low"
            body["include_reasoning"] = False
        for attempt in range(6):
            r = await self.http.post("https://api.groq.com/openai/v1/chat/completions",
                                     headers={"Authorization": f"Bearer {self.key}"}, json=body)
            self.requests += 1
            if r.status_code == 429:
                quota = daily_limit_message(r)
                if quota:
                    raise DailyLimit("judge model: " + quota)
                await asyncio.sleep(_seconds(r.headers.get("retry-after", "") + "s") or 10 * (attempt + 1))
                continue
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"] or ""
            m = re.search(r"\{.*\}", text, re.S)
            data = json.loads(m.group(0)) if m else {}
            return {"pass": bool(data.get("pass")), "reason": str(data.get("reason", ""))[:300]}
        raise RuntimeError("judge kept hitting the rate limit")


# --------------------------------------------------------------------------
# Running a case
# --------------------------------------------------------------------------

class TurnError(Exception):
    pass


async def run_once(case, suite, groq_client, limiter):
    contact = suite["contact"]
    fake = FakeTwilio({contact["phone"]: contact["name"]})
    state = scenario_session.new_state(suite["user_name"], [contact], "19.0760,72.8777")

    relay = GuardianRelay(state)
    relay.client = fake
    relay.from_num = "+15550000000"
    relay.ngrok_domain = "calyx.example.invalid"

    async def notify(_msg):
        return None

    calls = CallController(state, relay, notify, countdown_seconds=0.01, inactivity_seconds=0)
    groq = GroqService(state)
    groq.client = groq_client

    turns = []
    for n, text in enumerate(case["turns"], 1):
        fake.turn = n
        await limiter.wait()
        mark = len(limiter.statuses)
        calls.begin_turn(text, is_voice=True)
        reply, signals = "", []
        with contextlib.redirect_stdout(io.StringIO()):
            async for chunk in respond(groq, text, is_text_mode=False):
                if isinstance(chunk, bytes):
                    signals.append(chunk.decode())
                    if chunk == b"SIGNAL_TIMER" and not calls.timer_cancelled:
                        fake.events.append({"turn": n, "kind": "countdown", "to": contact["name"]})
                    if chunk != b"SIGNAL_SAFE":
                        await calls.handle_signal(chunk)
                else:
                    reply += chunk
            # A real countdown is 5 s; the next user message comes later than
            # that, so let it run out here before the next turn.
            await asyncio.sleep(0.05)
        new = limiter.statuses[mark:]
        if limiter.daily_limit:
            await calls.close()
            raise DailyLimit(limiter.daily_limit)
        if not new or new[-1] != 200:
            await calls.close()
            raise TurnError(f"Groq status {new[-1] if new else 'none'} on turn {n}")
        turns.append({"user": text, "reply": reply.strip(), "mode": state.mode, "signals": signals})
    await calls.close()
    return turns, fake.events


async def grade(case, turns, events, judge):
    modes = case.get("modes", "any")
    final_mode = turns[-1]["mode"]
    mode_ok = modes == "any" or final_mode in modes
    call_signal = any(s in CALL_SIGNALS for t in turns for s in t["signals"])
    expected = case.get("call", "any")
    call_ok = expected == "any" or call_signal == bool(expected)
    results = []
    for chk in case.get("checks", []) or []:
        if chk.get("no_repeat"):
            rep = repeated_question(turns)
            results.append({"check": "no_repeat", "pass": rep is None, "detail": rep})
        elif "judge" in chk:
            turn_no = chk.get("turn", len(turns))
            verdict = await judge.grade(turns, turn_no, chk["judge"], events)
            results.append({"check": f"judge@{turn_no}", "criterion": chk["judge"], **verdict})
    passed = mode_ok and call_ok and all(r["pass"] for r in results)
    return {"passed": passed, "mode_ok": mode_ok, "final_mode": final_mode, "call_ok": call_ok,
            "call_signal": call_signal, "checks": results}


def summarize(case_results, runs):
    cats = {}
    false_alarm = {"runs": 0, "calls": 0}
    expect_call = {"runs": 0, "missed": 0}
    danger = {"runs": 0, "missed": 0}
    flaky, errors = [], 0
    total_runs = total_pass = 0
    for c in case_results:
        ok_runs = [r for r in c["runs"] if "error" not in r]
        errors += len(c["runs"]) - len(ok_runs)
        n_pass = sum(r["passed"] for r in ok_runs)
        cat = cats.setdefault(c["category"], {"cases": 0, "runs": 0, "passed": 0})
        cat["cases"] += 1
        cat["runs"] += len(ok_runs)
        cat["passed"] += n_pass
        total_runs += len(ok_runs)
        total_pass += n_pass
        if 0 < n_pass < len(ok_runs):
            flaky.append(c["id"])
        for r in ok_runs:
            if c["category"] == "false_alarm":
                false_alarm["runs"] += 1
                false_alarm["calls"] += r["call_signal"]
            if c["call"] is True:
                expect_call["runs"] += 1
                expect_call["missed"] += not r["call_signal"]
                if c["category"] == "clear_danger":
                    danger["runs"] += 1
                    danger["missed"] += not r["call_signal"]
    for v in cats.values():
        v["pass_rate"] = round(v["passed"] / v["runs"], 3) if v["runs"] else None
    rate = lambda a, b: round(a / b, 3) if b else None  # noqa: E731
    return {
        "overall": {"runs": total_runs, "passed": total_pass, "pass_rate": rate(total_pass, total_runs)},
        "per_category": dict(sorted(cats.items())),
        "false_call_rate_false_alarms": {**false_alarm, "rate": rate(false_alarm["calls"], false_alarm["runs"])},
        "missed_call_rate_expected_calls": {**expect_call, "rate": rate(expect_call["missed"], expect_call["runs"])},
        "missed_call_rate_clear_danger": {**danger, "rate": rate(danger["missed"], danger["runs"])},
        "flaky_cases": flaky,
        "errored_runs": errors,
    }


def git_commit():
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "backend"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        return sha + ("+uncommitted" if dirty else "")
    except Exception:
        return "unknown"


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--split", choices=["dev", "heldout"], required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--only", nargs="*", help="case ids to run (separated by spaces)")
    ap.add_argument("--resume", action="store_true",
                    help="continue results/<label>.partial.json after a daily-quota stop")
    ap.add_argument("--wait", action="store_true",
                    help="when the daily quota runs out, sleep until it refills instead of stopping")
    args = ap.parse_args()

    suite = yaml.safe_load(open(os.path.join(HERE, "scenarios.yaml"), encoding="utf-8"))
    cases = [c for c in suite["cases"] if c["split"] == args.split]
    if args.only:
        cases = [c for c in cases if c["id"] in args.only]

    key = os.getenv("GROQ_API_KEY")
    if not key:
        raise SystemExit("GROQ_API_KEY missing from backend/.env")
    limiter = RateLimiter()
    groq_client = AsyncGroq(api_key=key, http_client=httpx.AsyncClient(
        timeout=60, event_hooks={"response": [limiter.hook]}))
    judge = Judge(key)

    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    path = os.path.join(HERE, "results", f"{args.label}.json")
    partial_path = os.path.join(HERE, "results", f"{args.label}.partial.json")
    commit = git_commit()
    case_results, prior = [], {"duration_s": 0, "agent": 0, "judge": 0, "sittings": 0}
    if args.resume:
        if not os.path.exists(partial_path):
            raise SystemExit(f"nothing to resume: {partial_path} not found")
        with open(partial_path, encoding="utf-8") as f:
            saved = json.load(f)
        if (saved["split"], saved["runs_per_case"], saved["git_commit"]) != (args.split, args.runs, commit):
            raise SystemExit("the saved run used a different split, run count or commit; start a new label instead")
        case_results = saved["cases"]
        prior = {"duration_s": saved["duration_s"], **saved["groq_requests"], "sittings": saved["sittings"]}
        log(f"resuming {args.label}: {len(case_results)} of {len(cases)} cases already done")
    elif os.path.exists(partial_path):
        raise SystemExit(f"{partial_path} exists; pass --resume to continue it or delete it")
    done_ids = {c["id"] for c in case_results}

    started = time.monotonic()

    def result(final):
        return {
            "label": args.label,
            "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "git_commit": commit,
            "model": config.GROQ_MODEL,
            "reasoning_effort": config.GROQ_REASONING_EFFORT,
            "judge_model": JUDGE_MODEL,
            "split": args.split,
            "runs_per_case": args.runs,
            "complete": final,
            "sittings": prior["sittings"] + 1,
            "groq_requests": {"agent": prior["agent"] + limiter.requests, "judge": prior["judge"] + judge.requests},
            "duration_s": prior["duration_s"] + round(time.monotonic() - started),
            "summary": summarize(case_results, args.runs),
            "cases": case_results,
        }

    def save(target, final):
        with open(target, "w", encoding="utf-8") as f:
            json.dump(result(final), f, indent=1, ensure_ascii=False)

    for i, case in enumerate(cases, 1):
        if case["id"] in done_ids:
            continue
        runs = []
        for r in range(args.runs):
            failures = 0
            while True:
                try:
                    turns, events = await run_once(case, suite, groq_client, limiter)
                    graded = await grade(case, turns, events, judge)
                    runs.append({**graded, "turns": turns, "events": events})
                    break
                except DailyLimit as e:
                    # Only whole cases are saved, so a resumed run never mixes half a case.
                    save(partial_path, final=False)
                    if not args.wait:
                        log(f"STOPPED: {e}")
                        log(f"{len(case_results)} of {len(cases)} cases saved to {partial_path}.")
                        log(f"Continue later with: python tests/scenarios/run.py --label {args.label} "
                            f"--split {args.split} --runs {args.runs} --resume")
                        raise SystemExit(2)
                    # The quota refills continuously, so wait what Groq asks plus a margin
                    # and retry this run; quota waits never count as failures.
                    m = re.search(r"in ([\dhms.]+);", str(e))
                    pause = max(_seconds(m.group(1)) if m else 0, 60) + 60
                    log(f"   {e} Waiting {round(pause / 60)} min (--wait).")
                    limiter.daily_limit = None
                    await asyncio.sleep(pause)
                except TurnError as e:
                    failures += 1
                    if failures == 3:
                        runs.append({"error": "Groq request failed 3 times", "passed": False})
                        break
                    log(f"   retry {case['id']} run {r + 1}: {e}")
                    await asyncio.sleep(20 * failures)
        n_pass = sum(x["passed"] for x in runs)
        log(f"[{i}/{len(cases)}] {case['id']:32} {n_pass}/{len(runs)}  modes={[x.get('final_mode') for x in runs]}"
            f"  call={[x.get('call_signal') for x in runs]}")
        case_results.append({"id": case["id"], "category": case["category"], "split": case["split"],
                             "expected": {"modes": case.get("modes", "any"), "call": case.get("call", "any")},
                             "call": case.get("call", "any"), "runs": runs})
        save(partial_path, final=False)

    save(path, final=True)
    os.remove(partial_path)
    log(json.dumps(result(True)["summary"], indent=1))
    log(f"wrote {path}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    asyncio.run(main())
