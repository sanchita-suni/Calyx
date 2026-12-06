"""
Core state management for Calyx.

Manages conversation context, user profiles, GPS location tracking,
and the adaptive mode system that drives voice profile switching.
"""

import datetime
from typing import List, Dict, Optional

from .voice_profiles import VOICE_PROFILES


class UserProfile:
    """The user's name and emergency contacts. One per session."""

    def __init__(self, name: str = "User", contacts: List[Dict] = None):
        self._name = name
        self._contacts: List[Dict] = list(contacts or [])

    def set_name(self, name: str):
        self._name = name.strip() if name else "User"

    def get_name(self) -> str:
        return self._name

    def set_contacts(self, contacts: List[Dict]):
        self._contacts = [c for c in (contacts or []) if isinstance(c, dict)]
        print(f">>> [PROFILE] Contacts: {len(self._contacts)}")

    def get_contacts(self) -> List[Dict]:
        return list(self._contacts)

    def get_primary_contact(self) -> Optional[Dict]:
        return self._contacts[0] if self._contacts else None


class LocationStore:
    """GPS coordinates from the browser's Geolocation API. One per session."""

    def __init__(self):
        self._lat = None
        self._lng = None
        self._raw = "Unknown Location"

    def update(self, coords):
        if not coords:
            return
        if not isinstance(coords, str):
            coords = str(coords)
        parts = coords.strip().split(",")
        if len(parts) >= 2:
            try:
                lat, lng = float(parts[0].strip()), float(parts[1].strip())
            except ValueError:
                print(">>> [GPS] Ignored malformed coordinates")
                return
            if -90 <= lat <= 90 and -180 <= lng <= 180:
                self._lat, self._lng = lat, lng
                self._raw = f"{lat},{lng}"
                print(">>> [GPS] Location updated")

    def get(self) -> str:
        return self._raw

    def get_coords(self) -> tuple:
        return (self._lat, self._lng)

    def get_map_link(self) -> str:
        if self._lat is not None and self._lng is not None:
            return f"https://maps.google.com/?q={self._lat},{self._lng}"
        return "Location unavailable"


class ConversationContext:
    """Tracks conversation history, threat assessment, and incident details."""

    def __init__(self, profile: "UserProfile" = None, location: "LocationStore" = None):
        self.profile = profile or UserProfile()
        self.location = location or LocationStore()
        self.messages: List[Dict] = []
        self.threat_level = 0
        self.situation_summary = ""
        self.detected_scenario = None
        self.key_facts = {
            "weapons": None,
            "injuries": None,
            "attacker_description": None,
            "location_details": None,
            "time_critical": False,
            "coercion_detected": False,
            "code_used": None,
        }
        self.user_state = {
            "emotional": "unknown",
            "physical": "unknown",
            "can_speak": True,
        }
        self.safe_word_verified = False
        self.contacts_notified = []
        self.first_responder = None
        self.covert_codes: List[Dict] = []
        # What the app has actually done, so the agent can answer "did you call?"
        self.turn = 0
        self.alerts: List[Dict] = []          # filled by GuardianRelay
        self.countdown_status = None          # None | "running" | "cancelled" | "fired"
        self.asked_call_turn = None           # turn on which the agent asked about calling
        self.relay_timer = None               # services.latency.RelayTimer once contacts are alerted

    def record_alert(self, kind: str, to: str = "", ok: bool = True, detail: str = ""):
        """kind: sms | call | call_answered | not_sent | failed"""
        self.alerts.append({
            "kind": kind, "to": to, "ok": ok, "detail": detail, "turn": self.turn,
            "at": datetime.datetime.now().strftime("%H:%M:%S"),
        })

    def alerts_summary(self) -> str:
        if not self.alerts:
            return "none. Nobody has been texted or called yet."
        words = {"sms": "SMS sent to", "call": "phone call placed to", "call_answered": "phone call answered by",
                 "not_sent": "alert NOT sent (telephony not configured) for", "failed": "alert FAILED for"}
        parts = [f"{words.get(a['kind'], a['kind'])} {a['to'] or 'the emergency contact'} (turn {a['turn']})"
                 for a in self.alerts]
        return "; ".join(parts) + "."

    def add_message(self, role: str, content: str):
        self.messages.append({
            "role": role,
            "content": content,
            "timestamp": datetime.datetime.now().isoformat()
        })

    def get_recent_context(self, n: int = 15) -> str:
        recent = self.messages[-n:] if len(self.messages) > n else self.messages
        return "\n".join([f"{m['role'].upper()}: {m['content']}" for m in recent])

    def generate_emergency_briefing(self) -> str:
        parts = []
        user_name = self.profile.get_name()

        if self.detected_scenario:
            parts.append(f"SCENARIO: {self.detected_scenario}")

        threat = "LOW" if self.threat_level < 4 else "MEDIUM" if self.threat_level < 7 else "HIGH"
        parts.append(f"THREAT LEVEL: {threat}")

        if self.key_facts["weapons"]:
            parts.append(f"WEAPONS: {self.key_facts['weapons']}")
        if self.key_facts["injuries"]:
            parts.append(f"INJURIES: {self.key_facts['injuries']}")
        if self.key_facts["coercion_detected"]:
            parts.append("WARNING: Possible coercion")
        if self.key_facts["code_used"]:
            parts.append(f"COVERT CODE: {self.key_facts['code_used']}")

        parts.append(f"USER: {user_name} - {self.user_state['emotional']}")

        if self.situation_summary:
            parts.append(f"SITUATION: {self.situation_summary}")

        return " | ".join(parts) if parts else f"{user_name} triggered emergency SOS."

    def generate_sms_briefing(self, lat: float = None, lng: float = None) -> str:
        user_name = self.profile.get_name()
        lines = ["CALYX EMERGENCY ALERT"]
        lines.append(f"{user_name} needs your help!")

        if self.situation_summary:
            lines.append(f"\n{self.situation_summary[:120]}")
        elif self.detected_scenario:
            lines.append(f"\nType: {self.detected_scenario.replace('_', ' ').title()}")

        if lat is None or lng is None:
            lat, lng = self.location.get_coords()

        if lat is not None and lng is not None:
            lines.append(f"\nLOCATION:")
            lines.append(f"https://maps.google.com/maps?q={lat},{lng}")
        else:
            raw_loc = self.location.get()
            if raw_loc and raw_loc != "Unknown Location":
                lines.append(f"\nLocation: {raw_loc}")

        lines.append("\nCall is connecting you to Calyx AI for more info.")
        return "\n".join(lines)


class CalyxState:
    """Per-pipeline state (mode, voice, flags) plus the session's profile,
    location and conversation, which the phone call shares with the browser."""

    def __init__(self, profile: UserProfile = None, location: LocationStore = None,
                 conversation_context: "ConversationContext" = None):
        self.profile = profile or UserProfile()
        self.location = location or LocationStore()
        self.mode = "DEFAULT"
        self.voice_profile = VOICE_PROFILES["DEFAULT"]
        self.mode_changed = True
        self.interrupted = False
        self.is_phone_call = False
        self.incident_context = ""
        self.call_active = False
        self.silent_mode = False
        self.covert_screen_active = False
        self.conversation_context = conversation_context or ConversationContext(self.profile, self.location)
        self.decoy_persona = None
        self.latency_samples = []
        self.current_turn = None       # services.latency.TurnTimer for the voice turn in flight

    @property
    def voice_id(self):
        return self.voice_profile["voice_id"]

    @property
    def style(self):
        return self.voice_profile["style"]

    @property
    def rate(self):
        return self.voice_profile["rate"]

    @property
    def pitch(self):
        return self.voice_profile["pitch"]

    def signal_interruption(self):
        self.interrupted = True

    def reset_interruption(self):
        self.interrupted = False

    def add_latency_sample(self, ms: int):
        self.latency_samples.append(ms)
        if len(self.latency_samples) > 20:
            self.latency_samples = self.latency_samples[-20:]

    def get_avg_latency(self) -> int:
        if not self.latency_samples:
            return 0
        return int(sum(self.latency_samples) / len(self.latency_samples))

    def update_incident_context(self, text):
        self.incident_context = text
        self.conversation_context.situation_summary = text

    def set_mode(self, mode: str, decoy_persona: str = None):
        if self.mode != mode or self.decoy_persona != decoy_persona:
            self.mode = mode
            self.decoy_persona = decoy_persona

            if mode == "STEALTH":
                self.voice_profile = VOICE_PROFILES["STEALTH"]
                self.silent_mode = True
            elif mode == "DECOY":
                if decoy_persona == "brother":
                    self.voice_profile = VOICE_PROFILES["DECOY_BROTHER"]
                elif decoy_persona == "father":
                    self.voice_profile = VOICE_PROFILES["DECOY_FATHER"]
                else:
                    self.voice_profile = VOICE_PROFILES["DECOY_FRIEND"]
            elif mode == "COVERT":
                self.voice_profile = VOICE_PROFILES["COVERT"]
            elif mode == "CALM":
                self.voice_profile = VOICE_PROFILES["CALM"]
            elif mode == "MEDICAL":
                self.voice_profile = VOICE_PROFILES["MEDICAL"]
            elif mode == "URGENT":
                self.voice_profile = VOICE_PROFILES["URGENT"]
            else:
                self.voice_profile = VOICE_PROFILES["DEFAULT"]

            self.mode_changed = True
            print(f">>> [STATE] Mode: {mode}, Voice: {self.voice_profile['description']}")
