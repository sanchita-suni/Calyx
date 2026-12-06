# Calyx - Emotionally Adaptive Crisis Companion

> **2nd Place - Murf Voice Agent Hackathon @ IIT Bombay Techfest 2025**

> [!WARNING]
> Calyx is a hackathon prototype, not an emergency service. It can misunderstand you, and alerts depend on third-party services that can fail. **If you are in danger, call 112** (or your local emergency number).

Calyx is a real-time AI safety agent built by Sanchita that adapts its voice, tone and strategy to a crisis. It uses **Murf Falcon** for low-latency speech, so it can switch persona mid-conversation, from a calm whisper to a protective male voice. Murf Falcon's first-byte latency is advertised as about 300 ms; the end-to-end loop hasn't been measured yet.

<table>
  <tr>
    <td align="center"><img src="docs/images/main-screen.webp" width="230" alt="Calyx main screen, listening"><br><sub>Main screen</sub></td>
    <td align="center"><img src="docs/images/stealth-mode.webp" width="230" alt="Stealth Mode"><br><sub>Stealth Mode</sub></td>
    <td align="center"><img src="docs/images/covert-ops.webp" width="230" alt="Covert Ops pizza mode"><br><sub>Covert Ops (pizza order)</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/images/decoy-protocol.webp" width="230" alt="Decoy Protocol"><br><sub>Decoy Protocol</sub></td>
    <td align="center"><img src="docs/images/incoming-call.webp" width="190" alt="Guardian Relay calling the emergency contact"><br><sub>Guardian Relay calls the contact</sub></td>
    <td align="center"><img src="docs/images/emergency-sms.webp" width="190" alt="Emergency SMS with location, personal details blurred"><br><sub>Emergency SMS (details blurred)</sub></td>
  </tr>
</table>

<sub>Screenshots of the Techfest build (December 2025), taken from the demo videos. The app screens have since been replaced by a chat UI; the call and SMS flow is unchanged.</sub>

## The Problem

Standard voice assistants are loud, robotic and context-blind. In a life-threatening situation, you can't risk a cheerful bot shouting responses. You need a **silent guardian** that listens, understands covert speech, and acts when you can't.

## How It Works

```mermaid
flowchart LR
    subgraph Browser["Browser"]
        MIC["Microphone (16 kHz PCM)"]
        GPS["Geolocation"]
        UI["Chat UI, covert screens, SOS"]
    end
    Browser <-->|"WebSocket /ws/chat"| API["FastAPI server<br/>one Session per connection"]
    API -->|"audio"| DG["Deepgram Nova-2<br/>speech to text"]
    DG -->|"final transcript"| LLM["Groq LLM<br/>reply + MODE / SIGNAL tags"]
    LLM -->|"sentences"| TTS["Murf Falcon<br/>text to speech, 24 kHz MP3"]
    TTS -->|"audio"| API
    API --> GR["Guardian Relay"]
    GR -->|"SMS with GPS link"| TW["Twilio"]
    GR -->|"outbound call"| TW
    TW <-->|"Media Stream /ws/twilio"| PHONE["Phone AI loop at 8 kHz<br/>Deepgram nova-2-phonecall, Groq, Murf WAV"]
    API --> EV["Evidence Vault"]
    EV --> PDF["PDF report<br/>/download/token, deleted after 24 h"]
```

Three async tasks run per browser session:
1. **receive_cmds** - audio, text, GPS, SOS and playback events from the browser
2. **process_voice_ai** - speech to text, LLM, text to speech
3. **process_text_ai** - text-only mode for covert or silent use

Every connection gets its own `Session` (name, contacts, location, conversation, call state). When Guardian Relay phones a contact, the session id travels as a Twilio Media Stream parameter, so the phone AI talks about the right person.

## Key Features

### Stealth Mode
Detects whispering or hiding. Switches Murf Falcon to the `Meditative` style with low pitch (-10) and slow rate (-15), and the app turns on silent (text) mode.

### Covert Ops (pizza order)
Can't speak freely? "Order a pizza." Calyx plays a pizza place while decoding the order:
- "spicy" = the attacker may be armed
- "extra napkins" = someone is injured
- "extra cheese" = the threat is in the room

The decoded meaning goes into the alert sent to your contacts (see [`covert_codes.py`](backend/services/covert_codes.py)), and the cover story never breaks.

### Decoy Protocol (voice morphing)
Say "Hey Dad" or "hey bro" and Calyx answers as that person with `en-IN-aarav` (a deeper male voice): *"Hey, where are you? Have you sent me your location?"*

### Guardian Relay (live telephony)
When the agent decides it's needed, when you press SOS, or 10 seconds after your last message (`INACTIVITY_CALL_SECONDS`, 0 turns it off), Calyx:
1. Sends an SMS with your GPS location to every emergency contact
2. Places a **live AI phone call** to your first contact through Twilio, and a short recorded call to the others
3. On the live call, explains the situation and answers the contact's questions on your behalf

The agent is told exactly which alerts were actually sent, so "did you call my contact?" gets a true answer.

### Evidence Vault
Generates a timestamped PDF transcript with GPS coordinates. Reports get an unguessable name, are served only through `/download/<token>`, and are deleted after 24 hours.

## Murf Falcon Integration

| Endpoint | Use | Why |
|----------|-----|-----|
| `/v1/speech/stream` | Browser audio (24 kHz MP3) | Falcon model, streamed |
| `/v1/speech/generate` | Phone audio (8 kHz WAV) | Twilio needs telephone sample rates |

**10 voice profiles** are defined in [`voice_profiles.py`](backend/models/voice_profiles.py):

| Profile | Voice | Style | Rate | Pitch | Used for |
|---------|-------|-------|-----:|------:|----------|
| DEFAULT | en-US-natalie | Conversational | 0 | 0 | Warm, supportive companion |
| STEALTH | en-US-natalie | Meditative | -15 | -10 | Hiding: whisper-quiet, minimal |
| CALM | en-US-natalie | Meditative | -20 | -5 | Panic and grounding |
| MEDICAL | en-US-natalie | Conversational | -5 | 0 | Clear first-aid instructions |
| URGENT | en-US-natalie | Conversational | 10 | 5 | Being followed, act now |
| COVERT | en-US-natalie | Conversational | 5 | 0 | Pizza-order cover conversation |
| DECOY_BROTHER | en-IN-aarav | Conversational | 5 | -5 | Protective older brother |
| DECOY_FATHER | en-IN-aarav | Conversational | 0 | -15 | Concerned father |
| DECOY_FRIEND | en-IN-aarav | Conversational | 5 | 0 | Male friend checking in |
| DISPATCHER | en-US-natalie | Conversational | 5 | 0 | Defined but not used by the app yet |

Saying the safe word ("blueberries") sends the final evidence report. Saying "I'm safe" without it is treated as possible coercion.

The LLM writes inline control tags (`[MODE:STEALTH]`, `[MODE:DECOY:brother]`, `[SIGNAL:CALL]`, `[SIGNAL:TIMER]`) that switch the voice profile mid-conversation without re-initialising the TTS pipeline. The tags are stripped before anything is spoken.

## Language model

Calyx was built on Groq's `llama-3.1-8b-instant`. Groq has since retired it and no longer serves a Llama chat model, so Calyx now defaults to `qwen/qwen3.8-27b` with reasoning turned off. The model is a setting: `GROQ_MODEL` in `backend/.env`.

## How well it works

### Scenario tests

[`tests/scenarios/scenarios.yaml`](tests/scenarios/scenarios.yaml) has 43 cases in 8 categories (27 dev, 16 held out): clear danger, covert pizza orders, decoy calls, medical, vague, false alarms and hyperbole that must not trigger a call, Hinglish, and multi-turn conversations. [`run.py`](tests/scenarios/run.py) sends each case through the live agent's own code (same prompt, parser and call logic; only Twilio is faked) 3 times. A separate judge model grades free-text checks such as "gives practical brake-failure guidance".

| | baseline (dev, 27 cases x 3) | after (dev, 27 cases x 3) | heldout (heldout, 16 cases x 3) |
|---|---:|---:|---:|
| **All runs passed** | 70% (57/81) | 94% (76/81) | 83% (40/48) |
| clear danger | 50% (6/12) | 83% (10/12) | 67% (6/9) |
| covert | 67% (6/9) | 100% (9/9) | 100% (6/6) |
| decoy | 100% (9/9) | 100% (9/9) | 100% (3/3) |
| medical | 50% (6/12) | 75% (9/12) | 33% (2/6) |
| vague | 100% (6/6) | 100% (6/6) | 100% (3/3) |
| false alarm | 75% (9/12) | 100% (12/12) | 100% (9/9) |
| hinglish | 67% (6/9) | 100% (9/9) | 100% (6/6) |
| multi turn | 75% (9/12) | 100% (12/12) | 83% (5/6) |
| False-call rate (false alarms) | 25% (3/12) | 0% (0/12) | 0% (0/9) |
| Missed-call rate (cases that need a call) | 100% (15/15) | 33% (5/15) | 67% (6/9) |
| Flaky cases (pass some runs, fail others) | 0 | 1 | 2 |
| Errored runs | 0 | 0 | 0 |

<sub>Generated by [`tools/scenario_table.py`](tools/scenario_table.py) into [`docs/scenarios.md`](docs/scenarios.md). Each cell is runs passed / runs.</sub>

**baseline** is the code before this round of fixes. **after** is the same dev cases after the fixes. **heldout** is 16 cases written at the same time as the dev cases but kept out of tuning and run once, at the end. Every run's transcript, the app's actions (texts, calls, countdowns) and the judge's reasons are in [`tests/scenarios/results/`](tests/scenarios/results/).

What changed between baseline and after:
- Each turn, the agent gets a short note from the app listing what was actually done (texts and calls sent, countdowns, questions already asked). It answers "did you call?" from that note.
- The prompt tells it to answer a direct question first, never repeat a question, and ask about alerting a contact at most once.
- A keyword rule that placed a call whenever a message mentioned calling someone now only fires on an explicit request to alert the emergency contact.
- Brake failure and forced entry got their own guidance, and every reply must carry a mode tag, so decoy and pizza replies switch voice.

**Held-out is worse at calling for help.** It passes 83% of runs against 94% on dev, and it missed the call in 6 of 9 runs that needed one (dev: 5 of 15). The misses share a pattern: a single message describing a threat (a smashed window, a possible overdose) gets safety steps or "call 112", but the emergency contact is not alerted. False alarms led to no calls in either set.

Worst remaining failures:
- **Overdose and unconscious friend** (medical): told to call 112, contact never alerted, in all 6 runs.
- **Ex smashing a window** (clear danger): safety steps only, no alert, in all 3 runs.
- **Door banging** (clear danger): no alert in 2 of 3 runs. In one of them the reply *said* "I am starting a 5-second countdown to alert your mom" without starting one.
- One held-out multi-turn run still repeated a question.

### Latency

**Not measured yet.** Murf Falcon's first-byte latency is advertised as about 300 ms; the end-to-end loop hasn't been measured yet.

Every voice turn is timed in seven stages and logged to `backend/logs/latency.jsonl` (not committed):

1. end of speech (from Deepgram's word timings, mapped to when that audio reached the server)
2. final transcript
3. first LLM token
4. first sentence sent to Murf
5. first Murf audio byte
6. first audio sent to the browser
7. playback start (reported back by the browser)

Guardian Relay calls log the trigger, SMS sent, call placed, call answered and first AI audio. `python tools/latency_report.py` turns the log into `docs/latency.json` and a p50/p90 table per stage, with each session's first turn reported separately as a cold start.

Two fixed delays sit inside every turn: Deepgram waits for 300 ms of silence before it finalises a transcript (200 ms on phone calls; `ENDPOINTING_MS_*` in [`deepgram_service.py`](backend/services/deepgram_service.py)), and the browser sends microphone audio in 4096-sample chunks (256 ms at 16 kHz).

## Limitations

- **Not an emergency service.** Calyx does not contact police or ambulance services. It only messages and calls the contacts you add, and that depends on Groq, Twilio and your network all working.
- **The model decides when to call.** Whether Calyx alerts your contacts depends on a language model reading the situation. The scenario tests above show it still misses calls it should make. False alarms caused no calls in these tests, but the set is small. A wrong call can scare a contact; a missed one can leave you alone.
- **Inactivity calls.** By default Calyx calls your contacts after 10 seconds without a message, whatever the conversation was about. Set `INACTIVITY_CALL_SECONDS=0` to turn it off.
- **Scenario tests are scripted.** They are typed messages, not real speech, so they don't test speech recognition errors, background noise or whispering. The judge is another language model and can be wrong; its reasons are saved in the result files.
- **Small test set.** 43 cases with 3 runs each is enough to catch regressions, not to give reliable accuracy numbers.
- **Free-tier limits.** The default model runs on Groq's free tier, which caps tokens per minute and per day for each model. A busy session can run out, and Calyx then can't reply until the quota refills. The scenario runs here had to pause for it, which is why the dev run took 65 hours (`duration_s` in [`after.json`](tests/scenarios/results/after.json)). Groq can also retire models at any time; the original Llama model already was.
- **Location.** GPS comes from the browser and is only as accurate as the device reports. Location links are sent by SMS in plain text.
- **Sessions live in memory.** Restarting the server ends every session, and there is no login: anyone who has the server's address (including the ngrok URL) can use it.
- **Covert codes are fixed.** Only the three pizza phrases above are decoded.
- **Murf audio is buffered per sentence.** Each sentence's MP3 is downloaded in full before it is sent to the browser, so long first sentences add delay.

## Project Structure

```
Calyx/
├── backend/
│   ├── main.py                    # FastAPI server, WebSocket endpoints, /download/{token}
│   ├── config.py                  # Settings from backend/.env (model, timers)
│   ├── session.py                 # Per-connection Session and registry
│   ├── models/
│   │   ├── state.py               # CalyxState, UserProfile, LocationStore, ConversationContext
│   │   └── voice_profiles.py      # Murf voice settings per mode
│   └── services/
│       ├── agent.py               # One conversational turn (shared by app and tests)
│       ├── groq_service.py        # LLM prompt, session-state note, context analysis
│       ├── control_tags.py        # [MODE:X] / [SIGNAL:X] parsing
│       ├── call_control.py        # Countdown, cancel, inactivity, user call requests
│       ├── covert_codes.py        # Pizza-order code decoding
│       ├── murf_service.py        # Murf Falcon TTS (browser + phone)
│       ├── deepgram_service.py    # Deepgram STT
│       ├── guardian_relay.py      # SMS + phone call through Twilio
│       ├── twilio_service.py      # Phone audio encoding
│       ├── evidence_vault.py      # PDF reports, download tokens, 24 h cleanup
│       └── latency.py             # Per-turn latency log
├── frontend/index.html            # UI (chat, visualiser, covert screens, SOS)
├── tests/
│   ├── unit/                      # Offline tests (no network, no keys)
│   └── scenarios/                 # Scenario suite, runner and results
├── tools/                         # latency_report.py, scenario_table.py, make_screenshots.sh
├── test/                          # Manual Murf API scripts
└── docs/                          # Screenshots, latency and scenario reports
```

## Setup

### 1. Install

```bash
pip install -r requirements-dev.txt   # backend requirements plus pytest
```

### 2. Configure

```bash
cp backend/.env.example backend/.env
# Fill in your API keys
```

You'll need:
- **Murf API key** - [murf.ai/dashboard](https://murf.ai/dashboard/api-keys)
- **Groq API key** - [console.groq.com](https://console.groq.com/keys)
- **Deepgram API key** - [console.deepgram.com](https://console.deepgram.com/)
- **Twilio credentials** - [console.twilio.com](https://console.twilio.com/) (for Guardian Relay)
- **Ngrok domain** - for the Twilio phone call WebSocket

### 3. Run

```bash
cd backend
python main.py
```

Open [http://localhost:8000](http://localhost:8000). For phone calls, run `ngrok http 8000` in another terminal and put the domain in `NGROK_DOMAIN`.

### 4. Test

```bash
python -m pytest                                              # offline unit tests
python tests/scenarios/run.py --label mine --split dev        # scenario suite (uses Groq)
python tools/latency_report.py                                # after talking to the app
```

`pip install pre-commit && pre-commit install` adds the gitleaks secret scan to your commits; CI runs it on every push.

## Tech Stack

| Component | Technology | Role |
|-----------|-----------|------|
| **Voice** | Murf Falcon | Streaming TTS with real-time style switching |
| **Intelligence** | Groq (`qwen/qwen3.8-27b` by default) | Crisis classification and replies |
| **Hearing** | Deepgram Nova-2 | Speech to text (browser and phone) |
| **Telephony** | Twilio Media Streams | Live AI phone calls and SMS to emergency contacts |
| **Backend** | FastAPI + Uvicorn | Async WebSocket server |
| **Frontend** | Vanilla JS + Tailwind | Web Audio API, Geolocation, WebSocket client |

## Demo

The videos are attached to the [v1.0-techfest release](https://github.com/sanchita-suni/Calyx/releases/tag/v1.0-techfest).

### Full walkthrough (with voice-over)
[Download from the release](https://github.com/sanchita-suni/Calyx/releases/download/v1.0-techfest/calyx-walkthrough-voiceover.mp4) ([Google Drive copy](https://drive.google.com/file/d/1Z4EToGAONqq9xTrymd9z1OFLqm0lkfW4/view?usp=sharing))

Narrated demo of the Techfest build: Stealth Mode, Covert Ops, Decoy Protocol, the Guardian Relay phone call and SMS.

### Chat UI demo (no voice-over)
[Download from the release](https://github.com/sanchita-suni/Calyx/releases/download/v1.0-techfest/calyx-latency-demo.mp4) ([Google Drive copy](https://drive.google.com/file/d/1RMq0FrHZyLN2vkc812Hg_rxJRSm6lXWG/view?usp=sharing))

Raw interaction with the later chat UI after pipeline changes, including voice profile switching, the evidence PDF and a decoy call.

## License

[MIT](LICENSE) © Sanchita Sunil
