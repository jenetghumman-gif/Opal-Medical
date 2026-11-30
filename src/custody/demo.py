"""Isolated synthetic portfolio clinic and one-click example credentials.

Everything here is invented: people, notes, images and reports. The seed is
written to look like a few weeks of real clinic activity so an evaluator can
see the calendar, notes, imaging release, questionnaires, messages,
automations and the access trail without creating anything first.
"""
import hashlib
import math
import os
import struct
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from .clinical import Step, Workflow, clinical_db, emit, save
from .media_security import encrypt_media
from .pilot import PRIVATE, password_hash, token_digest

router = APIRouter(prefix="/pilot")
CLINIC = "portfolio-clinic"
PHYSICIAN = "portfolio-physician"
COLLEAGUE = "portfolio-colleague"
PATIENT = "DEMO-1042"
OTHER_PATIENT = "DEMO-1043"
PENDING = "portfolio-pending"
PASSWORD = "Portfolio-Demo-2026!"
REVIEWER = "portfolio-demo-reviewer"
# Accounts whose shared credentials are published by /pilot/demo or used in the walkthrough.
PEOPLE = {
    "physician": (PHYSICIAN, "physician", "avery@portfolio.example.test", "Dr. Avery Morgan"),
    "colleague": (COLLEAGUE, "physician", "samira@portfolio.example.test", "Dr. Samira Haddad"),
    "patient": (PATIENT, "patient", "jordan@portfolio.example.test", "Jordan Ellis"),
    "same-name": (OTHER_PATIENT, "patient", "jordan.two@portfolio.example.test", "Jordan Ellis"),
    "pending": (PENDING, "physician", "taylor@portfolio.example.test", "Dr. Taylor Chen"),
}
PRIYA, MARCUS, ELENA, SAM = "DEMO-1044", "DEMO-1045", "DEMO-1046", "DEMO-1047"
OTHER_PATIENTS = {
    PRIYA: ("priya@portfolio.example.test", "Priya Nair"),
    MARCUS: ("marcus@portfolio.example.test", "Marcus Okafor"),
    ELENA: ("elena@portfolio.example.test", "Elena Rossi"),
    SAM: ("sam@portfolio.example.test", "Sam Whitaker"),  # invited, not yet activated
}
BIRTH_DATES = {PATIENT: "1988-04-12", OTHER_PATIENT: "1995-09-27", PRIYA: "1979-11-03",
               MARCUS: "1962-02-18", ELENA: "2001-07-30", SAM: "1990-12-05"}
DAY = 86400


def enabled():
    destination = Path(os.environ.get("CUSTODY_DATA_DIR", ".custody-data")).resolve()
    return os.environ.get("CUSTODY_PORTFOLIO_DEMO") == "1" and destination.name == ".custody-demo"


# ---------------------------------------------------------------------------
# Synthetic media
# ---------------------------------------------------------------------------

def grayscale_png(size, pixel):
    """Encode an 8-bit grayscale PNG from ``pixel(x, y) -> 0..255``."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(bytes([0, *(max(0, min(255, int(pixel(x, y)))) for x in range(size))])
                    for y in range(size))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def noise(x, y):
    """Deterministic speckle so images look acquired rather than drawn."""
    return (math.sin(x * 12.9898 + y * 78.233) * 43758.5453) % 1


def phantom():
    """CT-style axial slice: body, two lungs and a bright vertebra."""
    def pixel(x, y):
        radius = (x - 64) ** 2 + (y - 64) ** 2
        value = 12 if radius > 55 ** 2 else 142 if radius > 43 ** 2 else 82
        if (x - 41) ** 2 + (y - 61) ** 2 < 13 ** 2 or (x - 87) ** 2 + (y - 61) ** 2 < 13 ** 2:
            value = 38
        if (x - 64) ** 2 + (y - 91) ** 2 < 11 ** 2:
            value = 226
        return value

    return grayscale_png(128, pixel)


def chest_xray():
    """PA chest radiograph look-alike: dark lungs, spine, ribs and heart shadow."""
    def pixel(x, y):
        value = 40 + 25 * noise(x, y)
        body = ((x - 96) / 82) ** 2 + ((y - 104) / 92) ** 2
        if body < 1:
            value = 150 + 20 * noise(x, y)
            for cx in (60, 132):
                lung = ((x - cx) / 30) ** 2 + ((y - 92) / 58) ** 2
                if lung < 1:
                    value = 55 + 35 * lung + 15 * noise(x, y)
                    if abs(math.sin((y + abs(x - 96) * 0.35) / 7.5)) > 0.93:
                        value += 55  # ribs
            if abs(x - 96) < 9:
                value = 205 + 15 * noise(x, y)  # spine
            if ((x - 108) / 30) ** 2 + ((y - 138) / 26) ** 2 < 1:
                value = max(value, 175)  # heart shadow
        return value

    return grayscale_png(192, pixel)


def knee_xray():
    """AP knee: femur above, tibia below, with a joint space between."""
    def pixel(x, y):
        value = 30 + 20 * noise(x, y)
        if 52 < x < 140:
            value = 90 + 15 * noise(x, y)  # soft tissue
        femur = y < 92 and abs(x - 96) < 26 + max(0, y - 60) * 0.25  # shaft flaring toward the joint
        condyles = y < 96 and (((x - 78) / 20) ** 2 + ((y - 86) / 12) ** 2 < 1
                               or ((x - 114) / 20) ** 2 + ((y - 86) / 12) ** 2 < 1)
        tibia = y > 104 and abs(x - 96) < (40 if y < 118 else 28)
        if femur or condyles or tibia:
            cortex = abs(abs(x - 96) - (34 if y < 92 else 28)) < 4
            value = (225 if cortex else 190) + 15 * noise(x, y)
        return value

    return grayscale_png(192, pixel)


def echo_still():
    """Apical four-chamber ultrasound look-alike inside a sector."""
    def pixel(x, y):
        dx, dy = x - 96, y - 8
        radius, angle = math.hypot(dx, dy), math.atan2(dx, dy)
        if radius > 176 or abs(angle) > 0.62:
            return 0
        value = 70 + 120 * noise(x, y) ** 2
        for cx, cy, rx, ry in ((76, 70, 18, 30), (116, 70, 18, 30), (76, 128, 20, 26), (116, 128, 20, 26)):
            if ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 < 1:
                value = 12 + 18 * noise(x, y)  # blood pools are dark
        return value

    return grayscale_png(192, pixel)


def pdf_report(lines):
    """A one-page PDF with plain text lines (Helvetica), built without dependencies."""
    def escape(text):
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    stream = "BT /F1 11 Tf 15 TL 56 760 Td " + " ".join(f"({escape(line)}) '" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
         "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"),
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    body = b"%PDF-1.4\n"
    offsets = []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{content}\nendobj\n".encode("latin-1")
    xref = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    body += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    body += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return body


CT_REPORT = [
    "MAPLE GROVE DEMO CLINIC - DIAGNOSTIC IMAGING REPORT",
    "SYNTHETIC DATA FOR SOFTWARE DEMONSTRATION ONLY",
    "",
    "Patient: Jordan Ellis    DOB: 1988-04-12    Record: DEMO-1042",
    "Examination: CT chest without contrast (phantom)",
    "Ordering physician: Dr. Avery Morgan",
    "",
    "Clinical history: Persistent cough for six weeks. Former smoker.",
    "",
    "Findings:",
    "  Lungs are clear bilaterally. No focal consolidation or effusion.",
    "  No suspicious pulmonary nodule. Airways are patent.",
    "  Heart size is normal. No mediastinal lymphadenopathy.",
    "  Visualized osseous structures are unremarkable.",
    "",
    "Impression:",
    "  1. No acute cardiopulmonary abnormality.",
    "  2. Recommend clinical follow-up if symptoms persist.",
    "",
    "Reported by: Synthetic Radiology Service",
]


# ---------------------------------------------------------------------------
# Seed
# ---------------------------------------------------------------------------

class ClinicSeed:
    """Writes the synthetic clinic in one transaction, relative to ``now``."""

    def __init__(self, db, now):
        self.db = db
        self.now = now
        self.today = datetime.fromtimestamp(now, timezone.utc).replace(minute=0, second=0, microsecond=0)

    def when(self, days, hour, minute=0):
        """ISO time ``days`` from today at ``hour``:``minute`` UTC (14:00 UTC is mid-morning in the Americas)."""
        return (self.today.replace(hour=hour, minute=minute) + timedelta(days=days)).isoformat()

    def history(self, actor, patient, resource, action, days_ago, hour=15):
        moment = self.today.replace(hour=hour) - timedelta(days=days_ago)
        self.db.execute(
            "INSERT INTO pilot_audit (clinic,actor,patient,resource,action,timestamp) VALUES (?,?,?,?,?,?)",
            (CLINIC, actor, patient, resource, action, min(int(moment.timestamp()), self.now - 60)),
        )

    def account(self, member, role, email, name, activated=True, board_verified=False):
        salt = os.urandom(16)
        self.db.execute(
            """INSERT INTO pilot_accounts(id,clinic,role,email,name,password,salt,invitation,invitation_expires)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (member, CLINIC, role, email, name,
             password_hash(PASSWORD, salt) if activated else None, salt if activated else None,
             None if activated else token_digest(os.urandom(16).hex()),
             None if activated else self.now + 6 * DAY),
        )
        if activated:
            self.db.execute(
                "INSERT INTO pilot_verification(account,email_verified,board,license,board_verified) VALUES (?,?,?,?,?)",
                (member, self.now - 30 * DAY, "SYNTHETIC BOARD" if role == "physician" else None,
                 f"PORTFOLIO-{member}" if role == "physician" else None,
                 self.now - 30 * DAY if board_verified else None),
            )

    def record(self, patient, kind, actor, data, days_ago=0):
        key = save(self.db, patient, kind, actor, data)
        if days_ago:
            self.db.execute("UPDATE clinical_records SET updated=? WHERE id=?", (self.now - int(days_ago * DAY), key))
        return key

    def appointment(self, patient, title, days, hour, state, minute=0, automate=False):
        starts = self.when(days, hour, minute)
        key = self.record(patient, "appointments", PHYSICIAN, {"title": title, "state": state, "starts": starts})
        if automate:
            emit(self.db, CLINIC, patient, "appointments.created", key, starts)
        return key

    def study(self, key, patient, title, mime, content, released, physician=PHYSICIAN):
        self.db.execute("INSERT INTO pilot_documents VALUES (?,?,?,?,?,?,?,?)",
                        (key, physician, patient, title, mime, encrypt_media(content),
                         hashlib.sha256(content).hexdigest(), released))

    def shared_note(self, patient, note_key, title, text, days_ago):
        document = self.record(patient, "documents", PHYSICIAN, {"title": title, "text": text, "reference": note_key},
                               days_ago)
        self.record(patient, "notifications", "workflow",
                    {"title": "Dr. Avery Morgan shared a note with you.", "reference": document}, days_ago)
        self.history(PHYSICIAN, patient, document, "notes.shared", days_ago)

    def run(self):
        self.people()
        self.jordan()
        self.other_patients()
        self.automations()

    def people(self):
        self.db.execute("INSERT INTO pilot_clinics VALUES (?,?)", (CLINIC, "Maple Grove Demo Clinic"))
        for label, (member, role, email, name) in PEOPLE.items():
            self.account(member, role, email, name, board_verified=role == "physician" and label != "pending")
        for member, (email, name) in OTHER_PATIENTS.items():
            self.account(member, "patient", email, name, activated=member != SAM)
        for patient, birth in BIRTH_DATES.items():
            self.db.execute("INSERT INTO pilot_care VALUES (?,?)", (PHYSICIAN, patient))
            self.db.execute("INSERT INTO pilot_patient_identity VALUES (?,?)", (patient, birth))
            self.history(PHYSICIAN, patient, patient, "patient-invited", 40 if patient != SAM else 1)
            if patient != SAM:
                self.history(patient, patient, patient, "patient-activated", 39)
                self.history(patient, patient, patient, "email-verified", 39)
        # Dr. Haddad co-manages Marcus Okafor's cardiac care.
        self.db.execute("INSERT INTO pilot_care VALUES (?,?)", (COLLEAGUE, MARCUS))
        self.history(PHYSICIAN, MARCUS, COLLEAGUE, "care-access-granted", 12)
        self.history(COLLEAGUE, MARCUS, MARCUS, "chart-opened:care-coordination", 2, 18)

    def jordan(self):
        p = PATIENT
        self.record(p, "appointments", PHYSICIAN, {"title": "Initial consultation · persistent cough",
                                                    "state": "completed", "starts": self.when(-21, 14)})
        self.record(p, "appointments", PHYSICIAN, {"title": "CT chest imaging", "state": "completed", "starts": self.when(-7, 15, 30)})
        self.record(p, "appointments", PHYSICIAN, {"title": "Physiotherapy intake", "state": "cancelled", "starts": self.when(-3, 16)})
        self.appointment(p, "Imaging results review", 2, 14, "scheduled", 30, automate=True)
        self.appointment(p, "Follow-up slot · pulmonary function", 9, 16, "held")

        consult = self.record(p, "notes", PHYSICIAN, {"title": "Initial consultation · SOAP note", "text": (
            "S: 36-year-old with dry cough for 6 weeks, worse at night. No fever, no weight loss. "
            "Former smoker (5 pack-years, quit 2019).\n"
            "O: Temp 36.8 C, HR 78, BP 122/76, SpO2 98% on room air. Chest clear to auscultation.\n"
            "A: Subacute cough; post-viral vs. reactive airway. Low suspicion for malignancy.\n"
            "P: CT chest to exclude structural cause. Trial of inhaled corticosteroid. Review in 2-3 weeks.")})
        self.history(PHYSICIAN, p, p, "chart-opened:appointment", 21, 14)
        self.history(PHYSICIAN, p, consult, "notes.created", 21, 14)
        correlation = self.record(p, "notes", PHYSICIAN, {"title": "CT chest · clinical correlation", "text": (
            "CT chest reviewed with the radiology report: lungs clear, no nodules, no lymphadenopathy. "
            "Findings support a post-viral cough. Continue inhaler for 4 more weeks; "
            "book pulmonary function tests if symptoms persist.")})
        self.shared_note(p, correlation, "CT chest · what your results mean",
                         "Your CT scan of the chest did not show anything worrying. Your lungs are clear and "
                         "there are no growths or swollen glands. We think your cough is most likely left over "
                         "from a viral infection. Keep using your inhaler for 4 more weeks. If the cough has not "
                         "settled, we will arrange breathing tests at your follow-up.", 5)
        self.record(p, "notes", PHYSICIAN, {"title": "Telephone triage · private", "text": (
            "Patient called about inhaler technique. Reviewed spacer use. No red-flag symptoms. "
            "Not shared: internal triage note.")})
        referral = self.record(p, "documents", PHYSICIAN, {"title": "Referral · Pulmonology (synthetic)", "text": (
            "Dear colleague, please see Jordan Ellis (DOB 1988-04-12) regarding a persistent dry cough "
            "of 6 weeks with a normal CT chest. I would value your opinion on pulmonary function testing "
            "and asthma evaluation. Current medication: inhaled budesonide 200 mcg twice daily. "
            "Kind regards, Dr. Avery Morgan")}, 4)
        self.history(PHYSICIAN, p, referral, "documents.created", 4)

        self.study("demo-imaging-released", p, "CT chest · axial slice (phantom)", "image/png", phantom(), 1)
        self.study("demo-chest-xray", p, "Chest X-ray PA (phantom)", "image/png", chest_xray(), 1)
        self.study("demo-ct-report", p, "Radiology report · CT chest (synthetic PDF)", "application/pdf",
                   pdf_report(CT_REPORT), 1)
        self.study("demo-imaging-draft", p, "CT chest · follow-up series (phantom)", "image/png", phantom(), 0)
        for days, actor, resource, action in [
            (7, PHYSICIAN, p, "chart-opened:appointment"),
            (7, PHYSICIAN, "demo-imaging-released", "study-uploaded"),
            (7, PHYSICIAN, "demo-ct-report", "study-uploaded"),
            (6, PHYSICIAN, "demo-imaging-released", "study-released"),
            (6, PHYSICIAN, "demo-ct-report", "study-released"),
            (6, p, "demo-imaging-released", "study-opened"),
            (5, p, "demo-ct-report", "study-downloaded"),
            (5, PHYSICIAN, p, "chart-opened:follow-up"),
            (4, PHYSICIAN, "demo-duplicate", "study-released"),
            (4, PHYSICIAN, "demo-duplicate", "study-withdrawn"),
            (3, p, "demo-duplicate", "access-denied"),
            (3, PHYSICIAN, "demo-chest-xray", "study-uploaded"),
            (3, PHYSICIAN, "demo-chest-xray", "study-released"),
            (1, PHYSICIAN, "demo-imaging-draft", "study-uploaded"),
        ]:
            self.history(actor, p, resource, action, days)

        for days, (actor, title, text) in zip((4.2, 4.1, 3.9, 1), [
            (PHYSICIAN, "Your CT results are ready", ("Your CT chest images and report are in Imaging and reports. "
             "Nothing worrying was found; we will go through them together at your results review.")),
            (p, "Re: Your CT results are ready", "Thank you! That's a relief. Should I keep using the inhaler?"),
            (PHYSICIAN, "Re: Your CT results are ready", ("Yes, please continue twice daily for 4 more weeks. "
             "I've shared a note explaining the results under Shared notes & referrals.")),
            (p, "Question about the follow-up", "Can the pulmonary function test be booked on a Thursday?"),
        ]):
            key = self.record(p, "messages", actor, {"title": title, "text": text}, days)
            self.history(actor, p, key, "messages.created", days)

        symptom = self.record(p, "forms", PHYSICIAN, {"title": "Pre-visit symptom check", "fields": [
            {"id": "breathless", "label": "Breathlessness today (0 = none, 10 = worst)", "type": "rating", "required": True},
            {"id": "cough", "label": "How often are you coughing?", "type": "choice",
             "options": ["Rarely", "A few times a day", "Most of the day"], "required": True},
            {"id": "fever", "label": "Any fever in the past week?", "type": "checkbox"},
            {"id": "inhaler", "label": "Are you using your inhaler as prescribed?", "type": "choice",
             "options": ["Yes", "Sometimes", "No"]},
            {"id": "notes", "label": "Anything else you'd like us to know?", "type": "text"},
            {"id": "consent", "label": "I confirm these answers are my own", "type": "consent", "required": True},
        ]})
        self.record(p, "responses", p, {"title": "Pre-visit symptom check", "reference": symptom, "text": "",
                                        "answers": {"breathless": 2, "cough": "A few times a day", "fever": False,
                                                    "inhaler": "Yes", "notes": "Cough is better in the mornings.",
                                                    "consent": True}}, 2)
        self.history(p, p, symptom, "responses.created", 2)
        self.record(p, "forms", PHYSICIAN, {"title": "Visit check-in", "fields": [
            {"id": "questions", "label": "What would you like to discuss at your visit?", "type": "text", "required": True},
            {"id": "interpreter", "label": "Do you need an interpreter?", "type": "checkbox"},
        ]})
        self.record(p, "tasks", PHYSICIAN, {"title": "Review symptom check before results visit",
                                             "text": "Breathlessness 2/10, cough improving, inhaler adherent."})
        self.record(p, "tasks", PHYSICIAN, {"title": "Countersign pulmonology referral", "state": "done",
                                             "text": "Referral letter sent."})
        for days, title in [(6, "Your CT chest images are available."), (6, "Your radiology report is available."),
                            (3, "Your chest X-ray is available."), (3.9, "Dr. Avery Morgan replied to your message.")]:
            self.record(p, "notifications", "workflow", {"title": title}, days)
        self.record(p, "profile", p, {"title": "Contact preference", "text": "Portal messages; no phone calls before 10 am."})
        self.record(p, "requests", p, {
            "title": "Go over my CT results", "text": "I'd like to understand the scan and next steps.",
            "state": "booked", "reply": "Booked you in for an imaging results review.",
            "answers": {"visit_type": "in-person", "availability": "Weekday mornings"}}, 8)

    def other_patients(self):
        # Priya Nair: annual physical and lab follow-up.
        self.record(PRIYA, "appointments", PHYSICIAN, {"title": "Annual physical", "state": "completed", "starts": self.when(-14, 14)})
        self.appointment(PRIYA, "Lab results discussion", 1, 15, "scheduled", automate=True)
        self.appointment(PRIYA, "Medication review", 16, 14, "scheduled")
        self.record(PRIYA, "notes", PHYSICIAN, {"title": "Annual physical · summary", "text": (
            "Well adult exam. BP 128/82. BMI 24.1. Fasting lipids and HbA1c ordered. "
            "Screening up to date. Discussed exercise and sleep.")})
        self.record(PRIYA, "tasks", PHYSICIAN, {"title": "Review lipid panel (LDL 3.9 mmol/L, synthetic)",
                                                "text": "Consider lifestyle plan vs. statin at results visit."})
        self.record(PRIYA, "forms", PHYSICIAN, {"title": "Medication reconciliation", "fields": [
            {"id": "current", "label": "List all medicines and supplements you take", "type": "text", "required": True},
        ]})
        self.record(PRIYA, "requests", PRIYA, {
            "title": "Knee pain when climbing stairs", "text": "Started about two weeks ago after hiking.",
            "state": "pending", "answers": {"visit_type": "video", "availability": "Weekday mornings before 11"}}, 1)
        self.record(ELENA, "requests", ELENA, {
            "title": "Ankle still swelling after runs", "text": "Old sprain; swelling returns after 5 km.",
            "state": "pending", "answers": {"visit_type": "in-person", "availability": "Any afternoon"}})
        self.record(PRIYA, "messages", PRIYA, {"title": "Fasting before labs?", "text": "Do I need to fast before the blood test?"})
        self.record(PRIYA, "messages", PHYSICIAN, {"title": "Re: Fasting before labs?", "text": "Yes, 10-12 hours; water is fine."})
        self.study("demo-knee-xray", PRIYA, "Right knee X-ray AP (phantom)", "image/png", knee_xray(), 1)
        for days, actor, resource, action in [
            (14, PHYSICIAN, PRIYA, "chart-opened:appointment"), (13, PHYSICIAN, "demo-knee-xray", "study-uploaded"),
            (13, PHYSICIAN, "demo-knee-xray", "study-released"), (12, PRIYA, "demo-knee-xray", "study-opened"),
        ]:
            self.history(actor, PRIYA, resource, action, days)

        # Marcus Okafor: cardiology follow-up, co-managed with Dr. Haddad.
        self.record(MARCUS, "appointments", PHYSICIAN, {"title": "Cardiology follow-up", "state": "completed", "starts": self.when(-1, 18)})
        self.appointment(MARCUS, "Blood pressure check", 0, 20, "scheduled")
        self.appointment(MARCUS, "Echocardiogram review", 5, 17, "scheduled", automate=True)
        self.record(MARCUS, "notes", PHYSICIAN, {"title": "Cardiology follow-up note", "text": (
            "Hypertension, on amlodipine 5 mg. Home readings 135-140/85. Mild exertional fatigue. "
            "Echo ordered to assess LV function. Increase amlodipine to 10 mg; recheck in 2 weeks.")})
        self.record(MARCUS, "tasks", PHYSICIAN, {"title": "Sign echocardiogram referral", "state": "done", "text": ""})
        self.study("demo-echo", MARCUS, "Echocardiogram · apical 4-chamber still (phantom)", "image/png", echo_still(), 0)
        self.history(PHYSICIAN, MARCUS, MARCUS, "chart-opened:follow-up", 1, 18)
        self.history(PHYSICIAN, MARCUS, "demo-echo", "study-uploaded", 1, 19)

        # Elena Rossi: new patient; Jordan Ellis (1995) allergy consult; Sam Whitaker still invited.
        self.appointment(ELENA, "New patient visit", 3, 20, "scheduled")
        self.appointment(ELENA, "Sports medicine follow-up", 23, 15, "held")
        self.record(ELENA, "notes", PHYSICIAN, {"title": "Pre-visit planning", "text": (
            "Transferred care. Request prior records. Ankle sprain history; consider physio referral.")})
        self.appointment(OTHER_PATIENT, "Allergy consultation", 6, 15, "scheduled")
        self.record(OTHER_PATIENT, "notes", PHYSICIAN, {"title": "Allergy history", "text": (
            "Seasonal rhinitis. Penicillin allergy reported in childhood (rash). Consider testing.")})

    def automations(self):
        """A physician-approval workflow plus released-study events, so Automations has live work."""
        review = Workflow(name="imaging-follow-up-review", trigger="imaging.released", steps=[
            Step(id="approve", tool="review", approval=True, text="Approve follow-up imaging reminder"),
            Step(id="remind", tool="notify", after=["approve"],
                 text="Your care team recommends a follow-up visit to discuss your imaging."),
        ])
        self.db.execute("INSERT INTO clinic_workflows VALUES (?,?,1,?)",
                        (CLINIC, review.name, review.model_dump_json()))
        emit(self.db, CLINIC, PATIENT, "imaging.released", "demo-chest-xray")
        emit(self.db, CLINIC, PRIYA, "imaging.released", "demo-knee-xray")


def provision():
    with clinical_db() as db:
        if db.execute("SELECT 1 FROM pilot_clinics WHERE id=?", (CLINIC,)).fetchone():
            return
        ClinicSeed(db, int(time.time())).run()


@router.get("/demo")
def example_accounts():
    if not enabled():
        raise HTTPException(404, "Example accounts are unavailable.")
    provision()
    return JSONResponse({
        "physician": {"email": PEOPLE["physician"][2], "password": PASSWORD},
        "chart": {"name": "Jordan Ellis", "birth_date": BIRTH_DATES[PATIENT], "record_id": PATIENT,
                  "same_name_birth_date": BIRTH_DATES[OTHER_PATIENT]},
        "patient": {"email": PEOPLE["patient"][2], "password": PASSWORD},
        "reviewer": {"token": REVIEWER},
    }, headers=PRIVATE)
