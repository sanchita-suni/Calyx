"""
Guardian Relay - Multi-contact emergency notification system.

Sends SMS with GPS location to all configured contacts and initiates
a live AI phone call to the primary contact via Twilio.
"""

import asyncio
import os
from xml.sax.saxutils import escape as xml_escape
from typing import List, Dict

try:
    from twilio.rest import Client as TwilioClient
except ImportError:
    TwilioClient = None

from models import CalyxState


def _mask(phone: str) -> str:
    """Log only the last two digits of a phone number."""
    return "*" * max(0, len(phone) - 2) + phone[-2:]


class GuardianRelay:
    def __init__(self, state: CalyxState, session_id: str = ""):
        self.state = state
        self.session_id = session_id  # tells /ws/twilio which session the call belongs to
        self.sid = os.getenv("TWILIO_ACCOUNT_SID")
        self.token = os.getenv("TWILIO_AUTH_TOKEN")
        self.from_num = os.getenv("TWILIO_PHONE_NUMBER")
        self.ngrok_domain = os.getenv("NGROK_DOMAIN")
        self.client = TwilioClient(self.sid, self.token) if (self.sid and TwilioClient) else None
        self.first_responder_call_sid = None

    async def trigger_emergency_protocol(self, contacts: List[Dict] = None):
        ctx = self.state.conversation_context
        if self.state.call_active:
            print(">>> [GUARDIAN] Call already active.")
            return

        self.state.call_active = True

        if not contacts:
            env_contact = os.getenv("EMERGENCY_CONTACT_NUMBER")
            if env_contact:
                contacts = [{"name": "Emergency Contact", "phone": env_contact}]
            else:
                contacts = []

        if not contacts:
            print(">>> [GUARDIAN] No contacts configured")
            ctx.record_alert("not_sent", "", ok=False, detail="no contacts configured")
            return

        user_name = self.state.profile.get_name()
        lat, lng = self.state.location.get_coords()

        print(f"[GUARDIAN] Emergency protocol: alerting {len(contacts)} contact(s)")

        sms_body = ctx.generate_sms_briefing(lat, lng)

        if not self.client:
            print(f"[GUARDIAN] Simulation mode - SMS: {sms_body[:100]}...")
            for contact in contacts:
                ctx.record_alert("not_sent", contact.get("name", ""), ok=False, detail="Twilio not configured")
            return

        # Twilio's client is synchronous: run it in a thread so other sessions keep going.
        for contact in contacts:
            phone = contact.get("phone", "").strip()
            name = contact.get("name", "Contact")
            if not phone:
                continue
            try:
                await asyncio.to_thread(self.client.messages.create,
                                        body=f"Hi {name},\n\n{sms_body}", from_=self.from_num, to=phone)
                ctx.record_alert("sms", name)
                if ctx.relay_timer:
                    ctx.relay_timer.mark("sms_sent")
                print(f"[GUARDIAN] SMS sent to {name}: {_mask(phone)}")
            except Exception as e:
                ctx.record_alert("failed", name, ok=False, detail=f"SMS: {type(e).__name__}")
                print(f"[GUARDIAN] SMS to {name} failed: {e}")

        if not self.ngrok_domain:
            print("[GUARDIAN] NGROK_DOMAIN not set: no phone call placed")
            return

        first_contact = contacts[0]
        phone = first_contact.get("phone", "").strip()
        if not phone:
            return
        domain = self.ngrok_domain.replace("https://", "").replace("http://", "").strip("/")
        twiml = (f'<Response><Connect><Stream url="wss://{domain}/ws/twilio">'
                 f'<Parameter name="session_id" value="{xml_escape(self.session_id, {chr(34): "&quot;"})}" />'
                 f'</Stream></Connect></Response>')
        try:
            call = await asyncio.to_thread(self.client.calls.create, twiml=twiml, to=phone, from_=self.from_num)
        except Exception as e:
            ctx.record_alert("failed", first_contact.get("name", ""), ok=False, detail=f"call: {type(e).__name__}")
            print(f"[GUARDIAN] Call failed: {e}")
            self.state.call_active = False
            return
        self.first_responder_call_sid = call.sid
        ctx.first_responder = first_contact.get("name")
        ctx.record_alert("call", first_contact.get("name", ""))
        if ctx.relay_timer:
            ctx.relay_timer.mark("call_placed")
        print(f"[GUARDIAN] Calling {first_contact.get('name')}: {_mask(phone)}")

        for contact in contacts[1:]:
            phone = contact.get("phone", "").strip()
            name = contact.get("name", "")
            if not phone:
                continue
            auto_msg = f"This is Calyx emergency system. {user_name} has triggered an emergency alert. Please check your SMS for details and location. Another contact is being connected to the AI system for more information."
            auto_twiml = f'<Response><Say voice="alice">{auto_msg}</Say></Response>'
            try:
                await asyncio.to_thread(self.client.calls.create, twiml=auto_twiml, to=phone, from_=self.from_num)
                ctx.record_alert("call", name, detail="recorded message")
                print(f"[GUARDIAN] Auto-call to {name}: {_mask(phone)}")
            except Exception as e:
                ctx.record_alert("failed", name, ok=False, detail=f"call: {type(e).__name__}")
                print(f"[GUARDIAN] Auto-call to {name} failed: {e}")

    async def send_evidence_link(self, token, contacts: List[Dict] = None):
        filename = token
        if not self.client or not self.ngrok_domain or not filename:
            return

        domain = self.ngrok_domain.replace("https://", "").replace("http://", "").strip("/")
        link = f"https://{domain}/download/{filename}"

        if not contacts:
            env_contact = os.getenv("EMERGENCY_CONTACT_NUMBER")
            if env_contact:
                contacts = [{"phone": env_contact}]

        for contact in (contacts or []):
            phone = contact.get("phone", "").strip()
            if phone:
                try:
                    await asyncio.to_thread(self.client.messages.create,
                                            body=f"CALYX INCIDENT REPORT: {link}", from_=self.from_num, to=phone)
                except Exception as e:
                    print(f"[GUARDIAN] Report link SMS failed: {type(e).__name__}")
