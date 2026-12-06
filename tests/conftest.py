"""Shared test setup: backend on the import path, dummy keys, no network."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "backend")
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

# Set before anything imports config: load_dotenv never overrides existing
# variables, so offline tests can never pick up real keys from backend/.env.
for _key in ("GROQ_API_KEY", "MURF_API_KEY", "DEEPGRAM_API_KEY",
             "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"):
    os.environ.setdefault(_key, "test-key-not-real")
for _key in ("TWILIO_PHONE_NUMBER", "NGROK_DOMAIN", "EMERGENCY_CONTACT_NUMBER"):
    os.environ.setdefault(_key, "")

# Never call Groq or Murf while the app starts up under test.
os.environ.setdefault("CALYX_SKIP_WARMUP", "1")
os.environ.setdefault("INACTIVITY_CALL_SECONDS", "0")
os.environ.setdefault("CALYX_LATENCY_LOG", "0")   # tests never write the real latency log
