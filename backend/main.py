"""
Calyx - Emotionally Adaptive Crisis Companion

FastAPI server with WebSocket endpoints for:
  /ws/chat   - Browser client (voice + text)
  /ws/twilio - Twilio phone call media stream
"""

import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=UserWarning)

import os
import sys
import json
import asyncio

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse

# Ensure backend directory is on the import path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config  # loads backend/.env before the services read their keys

from models import CalyxState
from session import SessionRegistry
from services import (
    DeepgramService,
    GroqService,
    MurfService,
    TwilioPhoneService,
    GuardianRelay,
    EvidenceVault,
)
from services.agent import respond
from services.latency import TurnTimer
from services.call_control import CallController

app = FastAPI(title="Calyx", description="Emotionally Adaptive Crisis Companion")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
FRONTEND_DIR = os.path.join(os.path.dirname(BASE_DIR), "frontend")

os.makedirs(STATIC_DIR, exist_ok=True)

# Evidence reports are not served as static files: only /download/{token}.
sessions = SessionRegistry()
vault = EvidenceVault(STATIC_DIR)
SWEEP_INTERVAL_SECONDS = 3600

# Pre-cached phone intro audio (generated at startup for instant playback)
PHONE_INTRO_AUDIO = None


@app.get("/")
async def get():
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse(content="Error: index.html not found.", status_code=500)


@app.get("/download/{token}")
async def download_file(token: str):
    path = vault.path_for(token)
    if not path:
        return JSONResponse({"error": "Not found"}, status_code=404)
    return FileResponse(path, media_type="application/pdf", filename="calyx-incident-report.pdf",
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


async def sweep_reports_forever():
    while True:
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
        vault.sweep()


@app.on_event("startup")
async def startup_event():
    global PHONE_INTRO_AUDIO
    print("[STARTUP] Calyx Safety Agent initialized")
    vault.sweep()
    app.state.sweeper = asyncio.create_task(sweep_reports_forever())
    if os.getenv("CALYX_SKIP_WARMUP") == "1":
        return
    print(f"[STARTUP] Pipeline: Deepgram Nova-2 -> Groq {config.GROQ_MODEL} -> Murf Falcon")

    # Pre-warm Groq connection pool
    try:
        print("[STARTUP] Warming up Groq LLM...")
        from groq import AsyncGroq
        groq_client = AsyncGroq()
        await groq_client.chat.completions.create(
            model=config.GROQ_MODEL,
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=1,
            **config.groq_extra_args(),
        )
        print("[STARTUP] Groq LLM warmed up")
    except Exception as e:
        print(f"[STARTUP] Groq warmup failed (will work on first request): {e}")

    # Verify Deepgram API key
    try:
        dg_key = os.getenv("DEEPGRAM_API_KEY")
        if dg_key and len(dg_key) > 10:
            print("[STARTUP] Deepgram API key verified")
        else:
            print("[STARTUP] WARNING: Deepgram API key missing or invalid!")
    except Exception as e:
        print(f"[STARTUP] Deepgram check failed: {e}")

    # Pre-generate phone intro audio for instant playback
    try:
        print("[STARTUP] Pre-generating phone intro audio...")
        temp_state = CalyxState()
        tts = MurfService(temp_state)
        intro_text = "Hello, this is Calyx, an AI safety companion. I'm calling to alert you about an emergency. Please hold on."
        async for chunk in tts.generate_phone_audio(intro_text):
            PHONE_INTRO_AUDIO = chunk
            break
        await tts.close()
        print("[STARTUP] Phone intro audio cached")
    except Exception as e:
        print(f"[STARTUP] Could not pre-cache intro audio: {e}")

    print("[STARTUP] Ready to accept connections")


# ---------------------------------------------------------------------------
# WebSocket: Browser client
# ---------------------------------------------------------------------------

@app.websocket("/ws/chat")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()

    # Everything about this user lives in their own Session: nothing is shared.
    session = sessions.create()
    calyx_state = session.state
    relay = GuardianRelay(calyx_state, session_id=session.id)
    print(f">>> [SESSION] New session started ({len(sessions)} live)")

    dg_service = DeepgramService(calyx_state)
    groq_service = GroqService(calyx_state)
    tts_service = MurfService(calyx_state)
    transcript_queue = asyncio.Queue()
    text_queue = asyncio.Queue()
    websocket_open = True
    silent_mode = False
    voice_turns = 0
    pending_turns = {}     # turn id -> TurnTimer waiting for the browser's playback_started

    async def notify(payload: dict):
        if websocket_open:
            await websocket.send_text(json.dumps(payload))

    calls = CallController(calyx_state, relay, notify)

    async def send_evidence(final: bool):
        pdf_file = vault.generate_pdf(groq_service.memory, session.profile, session.location)
        if not final:
            await relay.send_evidence_link(pdf_file)
        if pdf_file and websocket_open:
            await websocket.send_text(json.dumps({"type": "download", "file": pdf_file}))
            if final:
                await websocket.send_text(json.dumps({"type": "session_ended", "message": "Safe word confirmed. Session ended."}))

    async def handle_signal(signal: bytes):
        if signal == b"SIGNAL_SAFE":
            await send_evidence(final=True)
        else:
            await calls.handle_signal(signal)

    # -- Deepgram transcript callback --
    async def on_transcript(text, timing=None):
        calls.user_activity()
        if calls.countdown_pending():
            calls.cancel()
        # The safe word itself is handled by the LLM path (SIGNAL_SAFE). A plain
        # "safe" (e.g. "I don't feel safe") must not send the report out.
        if "end session" in text.lower():
            await send_evidence(final=False)
        await transcript_queue.put((text, timing or {}))

    try:
        dg_started = await dg_service.start(on_transcript, is_phone=False)
        if dg_started:
            print(">>> [SESSION] Deepgram started, voice mode ready")
        else:
            print(">>> [SESSION] Deepgram failed - TEXT MODE ONLY")

        # -- Task 1: Receive commands & audio from browser --
        async def receive_cmds():
            nonlocal websocket_open, silent_mode
            try:
                calls.start_inactivity()

                while websocket_open:
                    data = await websocket.receive()
                    if data.get("type") == "websocket.disconnect":
                        break
                    if data.get("bytes") is not None:
                        if not silent_mode and dg_started:
                            await dg_service.send_audio(data["bytes"])
                    if data.get("text") is not None:
                        try:
                            msg = json.loads(data["text"])
                            msg_type = msg.get("type", "")

                            if msg_type == "user_profile":
                                session.profile.set_name(msg.get("name", ""))
                                session.profile.set_contacts(msg.get("contacts", []))
                                groq_service._init_system_prompt()

                            elif msg_type == "location":
                                session.location.update(msg.get("coords", ""))

                            elif msg_type == "silent_mode":
                                silent_mode = msg.get("enabled", False)
                                calyx_state.silent_mode = silent_mode

                            elif msg_type == "text_message":
                                text_content = msg.get("content", "").strip()
                                if text_content:
                                    calls.user_activity()
                                    if "cancel" in text_content.lower():
                                        calls.cancel()
                                    await text_queue.put(text_content)

                            elif msg_type == "cancel_timer":
                                calls.cancel()

                            elif msg_type == "playback_started":
                                timer = pending_turns.pop(msg.get("turn_id"), None)
                                if timer:
                                    timer.mark("playback_started")
                                    timer.write(client_queue_ms=msg.get("client_queue_ms"),
                                                output_latency_ms=msg.get("output_latency_ms"))

                            elif msg_type == "sos":
                                await calls.trigger_call("SOS button")

                            elif msg_type == "end_session":
                                await send_evidence(final=False)

                        except json.JSONDecodeError:
                            # Legacy plain-text command handling
                            cmd = data["text"]
                            if cmd.startswith("LOC:"):
                                session.location.update(cmd.split("LOC:")[1])
                            elif cmd == "TRIGGER_SOS":
                                await calls.trigger_call("SOS button")
                            elif cmd == "END_SESSION":
                                await send_evidence(final=False)

            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                websocket_open = False

        # -- Task 2: Voice AI pipeline (STT -> LLM -> TTS) --
        async def process_voice_ai():
            nonlocal voice_turns
            try:
                while websocket_open:
                    user_text, timing = await transcript_queue.get()
                    if silent_mode:
                        continue

                    # Latency: one timer per voice turn; older turns that never
                    # started playing (interrupted) are written as they are.
                    for old in list(pending_turns.values()):
                        old.write(interrupted=True)
                    pending_turns.clear()
                    voice_turns += 1
                    turn = TurnTimer(session.id, turn=voice_turns, first_in_session=voice_turns == 1,
                                     model=config.GROQ_MODEL, endpointing_ms=timing.get("endpointing_ms"))
                    if timing.get("speech_end"):
                        turn.mark("speech_end", timing["speech_end"])
                    turn.mark("transcript_final", timing.get("transcript_final"))
                    calyx_state.current_turn = turn
                    audio_started = False

                    calls.begin_turn(user_text, is_voice=True)
                    if websocket_open:
                        await websocket.send_text(json.dumps({"type": "clear"}))

                    text_stream = respond(groq_service, user_text, is_text_mode=False)
                    audio_stream = tts_service.stream_audio(text_stream)

                    if calyx_state.mode_changed and websocket_open:
                        await websocket.send_text(json.dumps({"type": "mode", "mode": calyx_state.mode}))
                        calyx_state.mode_changed = False

                    async for chunk in audio_stream:
                        if chunk.startswith(b"SIGNAL_"):
                            await handle_signal(chunk)
                        elif websocket_open and not calyx_state.interrupted:
                            if not audio_started:
                                audio_started = True
                                await websocket.send_text(json.dumps({"type": "turn_audio", "turn_id": turn.fields["turn"]}))
                                turn.mark("first_audio_sent")
                                pending_turns[turn.fields["turn"]] = turn
                            await websocket.send_bytes(chunk)
                    calyx_state.current_turn = None
                    if not audio_started:
                        turn.write(no_audio=True)
            except (WebSocketDisconnect, RuntimeError):
                pass

        # -- Task 3: Text-only AI (silent/covert mode) --
        async def process_text_ai():
            try:
                while websocket_open:
                    user_text = await text_queue.get()
                    calls.begin_turn(user_text, is_voice=False)

                    full_response = ""
                    signals = []
                    try:
                        async for chunk in respond(groq_service, user_text, is_text_mode=True):
                            if isinstance(chunk, bytes):
                                if chunk == b"SIGNAL_USER_CALL":
                                    await handle_signal(chunk)
                                else:
                                    signals.append(chunk)
                            else:
                                full_response += chunk
                    except Exception as e:
                        print(f">>> [TEXT AI] Groq error: {e}")
                        full_response = "I'm here. Tell me what's happening."

                    if websocket_open and full_response.strip():
                        await websocket.send_text(json.dumps({
                            "type": "ai_text_response",
                            "content": full_response.strip(),
                            "latency": calyx_state.get_avg_latency()
                        }))

                    for signal in signals:
                        await handle_signal(signal)

                    if calyx_state.mode_changed and websocket_open:
                        await websocket.send_text(json.dumps({"type": "mode", "mode": calyx_state.mode}))
                        calyx_state.mode_changed = False

            except (WebSocketDisconnect, RuntimeError):
                pass

        # Run all three tasks concurrently
        tasks = [
            asyncio.create_task(receive_cmds()),
            asyncio.create_task(process_voice_ai()),
            asyncio.create_task(process_text_ai())
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.exception():
                    print(f">>> [MAIN] Task exception: {task.exception()}")
        except asyncio.CancelledError:
            pass
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
    except asyncio.CancelledError:
        pass
    finally:
        websocket_open = False
        await calls.close()
        for timer in pending_turns.values():
            timer.write(playback_not_reported=True)
        relay_timer = session.context.relay_timer
        if relay_timer and "call_placed" not in relay_timer.t:
            relay_timer.write()
        sessions.release(session.id)
        try:
            await dg_service.stop()
        except:
            pass
        try:
            await tts_service.close()
        except:
            pass


# ---------------------------------------------------------------------------
# WebSocket: Twilio phone call
# ---------------------------------------------------------------------------

@app.websocket("/ws/twilio")
async def twilio_endpoint(websocket: WebSocket):
    await websocket.accept()
    print("[Phone] Twilio WebSocket connected")

    # Built on the 'start' event, once we know which session the call belongs to.
    session = None
    phone_state = None
    dg_service = twilio_service = groq_service = tts_service = None

    async def on_phone_transcript(sentence):
        try:
            buffer = ""
            delims = [".", "?", "!"]

            async for chunk in groq_service.get_streaming_response(sentence):
                if isinstance(chunk, bytes):
                    continue
                buffer += chunk

                if any(buffer.strip().endswith(d) for d in delims) and len(buffer) > 10:
                    clean = buffer.strip()
                    print(f"[Phone AI]: {clean}")
                    async for pcm in tts_service.generate_phone_audio(clean):
                        msg = twilio_service.create_outgoing_audio_msg(pcm)
                        if msg:
                            await websocket.send_json(msg)
                    buffer = ""

            if buffer.strip():
                print(f"[Phone AI]: {buffer.strip()}")
                async for pcm in tts_service.generate_phone_audio(buffer.strip()):
                    msg = twilio_service.create_outgoing_audio_msg(pcm)
                    if msg:
                        await websocket.send_json(msg)
        except Exception as e:
            print(f"[Phone] Transcript handler error: {e}")

    dg_started = False
    first_media_received = False

    try:
        while True:
            data = await websocket.receive_text()
            msg = json.loads(data)
            event = msg.get('event', '')

            if event == 'start':
                params = msg['start'].get('customParameters') or {}
                session = sessions.get(params.get('session_id'))
                if session is None:
                    print("[Phone] Unknown or expired session: playing a generic message")
                phone_state = session.phone_state() if session else CalyxState()
                phone_state.is_phone_call = True
                dg_service = DeepgramService(phone_state)
                twilio_service = TwilioPhoneService(phone_state)
                groq_service = GroqService(phone_state)
                groq_service.set_phone_persona(phone_state.conversation_context.first_responder or "there")
                tts_service = MurfService(phone_state)
                twilio_service.stream_sid = msg['start']['streamSid']
                print("[Phone] Stream started")
                if session:
                    session.context.record_alert("call_answered", session.context.first_responder or "")
                    if session.context.relay_timer:
                        session.context.relay_timer.mark("call_answered")

                user_name = phone_state.profile.get_name()
                situation = phone_state.conversation_context.situation_summary or f"{user_name} triggered an emergency alert"

                relay_timer = session.context.relay_timer if session else None
                try:
                    if PHONE_INTRO_AUDIO:
                        msg_out = twilio_service.create_outgoing_audio_msg(PHONE_INTRO_AUDIO)
                        if msg_out:
                            await websocket.send_json(msg_out)
                            if relay_timer:
                                relay_timer.mark("first_ai_audio_sent")
                    else:
                        quick_intro = "Hello, this is Calyx. I'm calling about an emergency. Please hold on."
                        async for chunk in tts_service.generate_phone_audio(quick_intro):
                            msg_out = twilio_service.create_outgoing_audio_msg(chunk)
                            if msg_out:
                                await websocket.send_json(msg_out)
                                if relay_timer:
                                    relay_timer.mark("first_ai_audio_sent")

                    details = f"{user_name} needs your help. {situation[:140].rstrip('.')}. I've sent you a text with their location. How can I help you help them?"
                    async for chunk in tts_service.generate_phone_audio(details):
                        msg_out = twilio_service.create_outgoing_audio_msg(chunk)
                        if msg_out:
                            await websocket.send_json(msg_out)
                except Exception as e:
                    print(f"[Phone] Error playing intro: {e}")

            elif event == 'media' and twilio_service is not None:
                try:
                    if not first_media_received:
                        first_media_received = True
                        dg_started = await dg_service.start(on_phone_transcript, is_phone=True)

                    chunk = await twilio_service.process_incoming_audio(msg['media']['payload'])
                    if chunk and dg_started:
                        await dg_service.send_audio(chunk)
                except Exception as e:
                    print(f"[Phone] Media processing error: {e}")

            elif event == 'stop':
                print("[Phone] Stream stopped")
                break

    except WebSocketDisconnect:
        print("[Phone] Disconnected")
    except Exception as e:
        print(f"[Phone] Error: {e}")
    finally:
        if session:
            session.state.call_active = False
            if session.context.relay_timer:
                session.context.relay_timer.write()
        if dg_service:
            try:
                await dg_service.stop()
            except Exception:
                pass
        if tts_service:
            try:
                await tts_service.close()
            except Exception:
                pass


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
