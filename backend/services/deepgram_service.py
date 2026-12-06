"""
Deepgram Nova-2 Speech-to-Text service.

Handles real-time audio transcription over WebSocket for both
browser sessions (16kHz) and Twilio phone calls (8kHz mulaw).

Endpointing: Deepgram waits for this much silence after the last word before
it sends the final transcript, so it adds directly to the response time.
"""

import os
import time

from deepgram import DeepgramClient, LiveOptions, LiveTranscriptionEvents

from models import CalyxState
from services.latency import AudioClock

ENDPOINTING_MS_BROWSER = 300
ENDPOINTING_MS_PHONE = 200


class DeepgramService:
    def __init__(self, state: CalyxState):
        self.api_key = os.getenv("DEEPGRAM_API_KEY")
        self.state = state
        self.client = DeepgramClient(self.api_key)
        self.connection = None
        self.is_connected = False
        self.clock = None
        self.endpointing_ms = None

    async def start(self, callback, is_phone=False):
        try:
            mode = 'phone' if is_phone else 'user'
            print(f"[DEEPGRAM] Connecting ({mode})...")

            sample_rate = 8000 if is_phone else 16000
            self.endpointing_ms = ENDPOINTING_MS_PHONE if is_phone else ENDPOINTING_MS_BROWSER
            self.clock = AudioClock(bytes_per_second=sample_rate * 2)   # 16-bit mono PCM

            self.client = DeepgramClient(self.api_key)
            self.connection = self.client.listen.asyncwebsocket.v("1")

            async def on_msg(sender, result, **kwargs):
                try:
                    final_at = time.monotonic()
                    alt = result.channel.alternatives[0]
                    text = alt.transcript
                    if text and result.is_final:
                        print(f"[{'Phone' if is_phone else 'User'}]: {text}")
                        if not is_phone:
                            self.state.signal_interruption()
                        words = getattr(alt, "words", None) or []
                        speech_end_s = words[-1].end if words else (result.start + result.duration)
                        timing = {"speech_end": self.clock.to_monotonic(speech_end_s),
                                  "transcript_final": final_at,
                                  "endpointing_ms": self.endpointing_ms}
                        await callback(text, timing)
                except Exception as e:
                    print(f"[DEEPGRAM] Transcript error: {e}")

            self.connection.on(LiveTranscriptionEvents.Transcript, on_msg)

            opts = LiveOptions(
                model="nova-2-phonecall" if is_phone else "nova-2",
                language="en-US",
                encoding="linear16",
                sample_rate=sample_rate,
                channels=1,
                interim_results=False,
                endpointing=self.endpointing_ms,
            )

            self.is_connected = await self.connection.start(opts)
            if self.is_connected:
                print(f"[DEEPGRAM] Ready ({mode})")
                return True

        except Exception as e:
            print(f"[DEEPGRAM] Error: {e}")

        return False

    async def send_audio(self, data: bytes):
        if self.connection and self.is_connected:
            if self.clock:
                self.clock.add(len(data))   # stamp arrival before forwarding
            try:
                await self.connection.send(data)
            except Exception:
                pass

    async def stop(self):
        self.is_connected = False
        if self.connection:
            try:
                await self.connection.finish()
            except Exception:
                pass
