"""
Evidence Vault - Generates timestamped PDF incident reports.

Creates a transcript of the conversation with user/AI messages,
GPS coordinates, and metadata for post-incident documentation.

Reports are stored as <token>.pdf where token = secrets.token_urlsafe(16),
served only through /download/<token>, and deleted after 24 hours.
"""

import datetime
import os
import re
import secrets
import time

from fpdf import FPDF

from models import LocationStore, UserProfile

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")   # secrets.token_urlsafe(16)
MAX_AGE_SECONDS = 24 * 3600


class EvidenceVault:
    def __init__(self, static_dir: str = None):
        default = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static")
        self.static_dir = os.path.normpath(static_dir or default)
        os.makedirs(self.static_dir, exist_ok=True)

    # -- lookup and cleanup -------------------------------------------------

    def path_for(self, token: str):
        """Absolute path of the report for this token, or None if the token is
        malformed, points outside the folder, or the report does not exist."""
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            return None
        path = os.path.realpath(os.path.join(self.static_dir, token + ".pdf"))
        if os.path.dirname(path) != os.path.realpath(self.static_dir):
            return None
        return path if os.path.isfile(path) else None

    def sweep(self, max_age_seconds: float = MAX_AGE_SECONDS, now: float = None) -> int:
        """Delete reports older than max_age_seconds. Returns how many were removed."""
        now = time.time() if now is None else now
        removed = 0
        for name in os.listdir(self.static_dir):
            if not name.endswith(".pdf"):
                continue
            path = os.path.join(self.static_dir, name)
            try:
                if now - os.path.getmtime(path) > max_age_seconds:
                    os.remove(path)
                    removed += 1
            except OSError:
                pass
        if removed:
            print(f">>> [VAULT] Removed {removed} expired report(s)")
        return removed

    # -- generation -----------------------------------------------------------

    def generate_pdf(self, memory, profile: UserProfile = None, location: LocationStore = None,
                     user_name: str = None):
        """Write the report and return its download token (None on failure)."""
        try:
            profile = profile or UserProfile()
            location = location or LocationStore()
            user_name = user_name or profile.get_name()

            pdf = FPDF()
            pdf.add_page()
            pdf.set_font("Arial", "B", 16)
            pdf.cell(200, 10, "CALYX INCIDENT REPORT", ln=1, align='C')
            pdf.set_font("Arial", "", 11)
            pdf.cell(200, 7, f"User: {user_name}", ln=1, align='C')
            pdf.cell(200, 7, f"Date: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", ln=1, align='C')

            lat, lng = location.get_coords()
            if lat is not None and lng is not None:
                pdf.cell(200, 7, f"Location: {lat}, {lng}", ln=1, align='C')
                pdf.cell(200, 7, f"Map: https://maps.google.com/maps?q={lat},{lng}", ln=1, align='C')
            pdf.ln(8)

            pdf.set_font("Arial", "B", 12)
            pdf.cell(200, 8, "TRANSCRIPT", ln=1)
            pdf.set_font("Arial", "", 10)

            for msg in memory or []:
                role = msg.get('role', '').upper()
                if role == "SYSTEM":
                    continue

                content = msg.get('content', '')
                content = re.sub(r"\[(?:MODE|SIGNAL|TEXT|CONTACT)[^\]]*\]", "", content).strip()
                if not content:
                    continue

                content = content.encode('latin-1', 'replace').decode('latin-1')

                pdf.set_text_color(0, 100, 0) if role == "ASSISTANT" else pdf.set_text_color(0, 0, 0)
                prefix = "CALYX: " if role == "ASSISTANT" else f"{user_name}: "
                pdf.multi_cell(0, 5, f"{prefix}{content}")
                pdf.ln(2)

            token = secrets.token_urlsafe(16)
            filepath = os.path.join(self.static_dir, token + ".pdf")
            pdf.output(filepath)
            print(">>> [VAULT] Report generated")
            return token

        except Exception as e:
            print(f">>> [VAULT] Error generating PDF: {e}")
            return None
