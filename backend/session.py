"""
Per-connection session state.

Every /ws/chat connection gets its own Session: the user's name and contacts,
their location, the conversation and the call state. Nothing is shared
between users. When Guardian Relay phones a contact, the session id travels
as a Twilio Media Stream custom parameter, so /ws/twilio finds the right
person and situation.
"""

import asyncio
import secrets
from typing import Dict, Optional

from models import CalyxState, ConversationContext, LocationStore, UserProfile


class Session:
    def __init__(self):
        self.id = secrets.token_urlsafe(16)
        self.profile = UserProfile()
        self.location = LocationStore()
        self.context = ConversationContext(self.profile, self.location)
        self.state = CalyxState(self.profile, self.location, self.context)

    def phone_state(self) -> CalyxState:
        """State for the phone call to a contact: same person, location and
        conversation, but its own mode and voice."""
        phone = CalyxState(self.profile, self.location, self.context)
        phone.is_phone_call = True
        phone.incident_context = self.state.incident_context
        phone.mode = self.state.mode
        return phone


class SessionRegistry:
    """Live sessions by id. A session outlives its browser socket for a while,
    because the phone call to a contact may still be connecting."""

    def __init__(self, linger_seconds: float = 900):
        self.linger_seconds = linger_seconds
        self._sessions: Dict[str, Session] = {}
        self._expiry: Dict[str, asyncio.Task] = {}

    def create(self) -> Session:
        session = Session()
        self._sessions[session.id] = session
        return session

    def get(self, session_id: Optional[str]) -> Optional[Session]:
        if not isinstance(session_id, str):
            return None
        return self._sessions.get(session_id)

    def release(self, session_id: str):
        """The browser left: forget the session after linger_seconds."""
        if self.linger_seconds <= 0:
            self._sessions.pop(session_id, None)
            return

        async def expire():
            await asyncio.sleep(self.linger_seconds)
            self._sessions.pop(session_id, None)
            self._expiry.pop(session_id, None)

        self._expiry[session_id] = asyncio.create_task(expire())

    def __len__(self):
        return len(self._sessions)
