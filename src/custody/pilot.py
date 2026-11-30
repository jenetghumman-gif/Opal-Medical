"""Account-scoped imaging delivery for the synthetic Opal pilot."""
import hashlib
import os
import secrets
import smtplib
import sqlite3
import ssl
import time
from contextlib import contextmanager
from datetime import date
from email.message import EmailMessage
from typing import NamedTuple

import pyotp
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .media_security import (
    MalwareDetected,
    ScannerUnavailable,
    decrypt_media,
    encrypt_media,
    scan_media,
)
from .sharing import MAX_IMAGE_BYTES, image_type, storage, token_digest

router = APIRouter(prefix="/pilot")
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


@contextmanager
def database():
    with storage() as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS pilot_clinics (
                id TEXT PRIMARY KEY, name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pilot_registration_requests (
                id TEXT PRIMARY KEY, clinic TEXT NOT NULL REFERENCES pilot_clinics(id),
                name TEXT NOT NULL, email TEXT NOT NULL,
                UNIQUE(clinic, email)
            );
            CREATE TABLE IF NOT EXISTS pilot_accounts (
                id TEXT PRIMARY KEY, clinic TEXT NOT NULL, role TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                password BLOB, salt BLOB, invitation BLOB, invitation_expires INTEGER
            );
            CREATE TABLE IF NOT EXISTS pilot_care (
                physician TEXT REFERENCES pilot_accounts(id),
                patient TEXT REFERENCES pilot_accounts(id),
                PRIMARY KEY (physician, patient)
            );
            CREATE TABLE IF NOT EXISTS pilot_patient_identity (
                patient TEXT PRIMARY KEY REFERENCES pilot_accounts(id), birth_date TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pilot_chart_access (
                session BLOB NOT NULL, patient TEXT NOT NULL, expires INTEGER NOT NULL,
                PRIMARY KEY(session,patient)
            );
            CREATE TABLE IF NOT EXISTS pilot_team_invitations (
                digest BLOB PRIMARY KEY, clinic TEXT NOT NULL REFERENCES pilot_clinics(id),
                email TEXT NOT NULL, expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pilot_sessions (
                token BLOB PRIMARY KEY, account TEXT REFERENCES pilot_accounts(id),
                expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pilot_verification (
                account TEXT PRIMARY KEY REFERENCES pilot_accounts(id),
                email_verified INTEGER, token_hash BLOB UNIQUE,
                expires INTEGER, requested INTEGER,
                board TEXT, license TEXT, board_verified INTEGER, review_reference TEXT,
                UNIQUE(board, license)
            );
            CREATE TABLE IF NOT EXISTS pilot_board_delivery (
                account TEXT PRIMARY KEY REFERENCES pilot_accounts(id),
                state TEXT NOT NULL, updated INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pilot_mfa (
                account TEXT PRIMARY KEY REFERENCES pilot_accounts(id), secret BLOB NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0, last_counter INTEGER NOT NULL DEFAULT -1,
                failures INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS pilot_documents (
                id TEXT PRIMARY KEY, physician TEXT REFERENCES pilot_accounts(id),
                patient TEXT REFERENCES pilot_accounts(id), title TEXT NOT NULL,
                mime TEXT NOT NULL, content BLOB NOT NULL, checksum TEXT NOT NULL,
                released INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS pilot_previews (
                document TEXT PRIMARY KEY REFERENCES pilot_documents(id), png BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pilot_sign_in_attempts (
                email TEXT PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0,
                locked_until INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS pilot_audit (
                id INTEGER PRIMARY KEY, clinic TEXT NOT NULL, actor TEXT NOT NULL,
                patient TEXT NOT NULL, resource TEXT NOT NULL,
                action TEXT NOT NULL, timestamp INTEGER NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS pilot_audit_no_update
            BEFORE UPDATE ON pilot_audit BEGIN SELECT RAISE(ABORT, 'Audit records are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS pilot_audit_no_delete
            BEFORE DELETE ON pilot_audit BEGIN SELECT RAISE(ABORT, 'Audit records are append-only'); END;
        """)
        db.execute("BEGIN IMMEDIATE")
        yield db


def token():
    return secrets.token_urlsafe(32)


def password_hash(password, salt):
    # n=2**14, r=8 needs ~16 MiB; explicit headroom avoids OpenSSL's 32 MiB default ceiling
    # failing intermittently. maxmem does not change the derived hash.
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, maxmem=64 * 1024 * 1024)


def audit(db, clinic, actor, patient, resource, action):
    db.execute(
        "INSERT INTO pilot_audit (clinic,actor,patient,resource,action,timestamp) VALUES (?,?,?,?,?,?)",
        (clinic, actor, patient, resource, action, int(time.time())),
    )


class Principal(NamedTuple):
    """The signed-in account behind a request.

    A named tuple keeps existing ``member, clinic, role, name = account(...)``
    call sites working while new code reads attributes by name.
    """

    id: str
    clinic: str
    role: str
    name: str

    @property
    def is_physician(self) -> bool:
        return self.role == "physician"

    @property
    def is_patient(self) -> bool:
        return self.role == "patient"


# Actors written by the system rather than a signed-in account.
SYSTEM_ACTORS = {"workflow": "Clinic automation", "board-reviewer": "Medical board reviewer"}


def account(db, request, role=None) -> Principal:
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    row = db.execute(
        """SELECT a.id,a.clinic,a.role,a.name FROM pilot_accounts a
           JOIN pilot_sessions s ON s.account=a.id
           JOIN pilot_verification v ON v.account=a.id
           WHERE s.token=? AND s.expires>? AND v.email_verified IS NOT NULL
           AND (a.role='patient' OR v.board_verified IS NOT NULL)""",
        (token_digest(value if scheme.lower() == "bearer" else ""), int(time.time())),
    ).fetchone()
    if row is None:
        raise HTTPException(401, "Sign in to continue.")
    if role and row[2] != role:
        raise HTTPException(403, "This account cannot perform that action.")
    return Principal(*row)


EMAIL_PATTERN = r"^[A-Za-z0-9._+%-]+@[A-Za-z0-9.-]+\.[A-Za-z0-9-]+$"


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)
    password: str = Field(min_length=12, max_length=128)
    otp: str = Field(default="", max_length=6, pattern=r"^([0-9]{6})?$")


class Registration(Credentials):
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    clinic: str = Field(min_length=1, max_length=100, pattern=r"\S")
    team_invitation: str = Field(default="", max_length=128)
    board: str = Field(min_length=2, max_length=100, pattern=r"\S")
    license_number: str = Field(min_length=2, max_length=40, pattern=r"^[A-Za-z0-9./-]+$")


class InvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    birth_date: date | None = None


class Enrollment(Credentials):
    invitation: str = Field(min_length=32, max_length=128)


class SelfRegistration(InvitationRequest):
    clinic: str = Field(min_length=32, max_length=128)


@router.post("/registration-requests", status_code=202)
def request_registration(body: SelfRegistration):
    with database() as db:
        if not db.execute("SELECT 1 FROM pilot_clinics WHERE id=?", (body.clinic,)).fetchone():
            raise HTTPException(404, "Clinic registration code was not recognized.")
        db.execute("INSERT OR IGNORE INTO pilot_registration_requests VALUES (?,?,?,?)",
                   (token(), body.clinic, body.name.strip(), body.email.lower()))
    return {"status": "pending-review"}


@router.post("/registration-requests/{request_id}/approve", status_code=201)
def approve_registration(request_id: str, request: Request):
    with database() as db:
        physician, clinic, _, _ = account(db, request, "physician")
        row = db.execute(
            "SELECT name,email FROM pilot_registration_requests WHERE id=? AND clinic=?",
            (request_id, clinic),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Registration request not found.")
        result = save_invitation(db, InvitationRequest(name=row[0], email=row[1]), physician, clinic)
        db.execute("DELETE FROM pilot_registration_requests WHERE id=?", (request_id,))
    return JSONResponse(result, status_code=201, headers=PRIVATE)


@router.post("/physicians", status_code=201)
def register(body: Registration):
    physician, clinic = token(), token()
    salt = secrets.token_bytes(16)
    digest = password_hash(body.password, salt)
    with database() as db:
        if db.execute("SELECT 1 FROM pilot_accounts WHERE email=?", (body.email.lower(),)).fetchone():
            raise HTTPException(409, "An account already uses that email.")
        if body.team_invitation:
            invitation = db.execute(
                """SELECT t.clinic,c.name FROM pilot_team_invitations t JOIN pilot_clinics c
                   ON c.id=t.clinic WHERE digest=? AND email=? AND expires>?""",
                (token_digest(body.team_invitation), body.email.lower(), int(time.time())),
            ).fetchone()
            if not invitation:
                raise HTTPException(403, "Clinic invitation is invalid or expired.")
            clinic, clinic_name = invitation
            db.execute("DELETE FROM pilot_team_invitations WHERE digest=?",
                       (token_digest(body.team_invitation),))
        else:
            clinic_name = body.clinic.strip()
            db.execute("INSERT INTO pilot_clinics VALUES (?,?)", (clinic, clinic_name))
        db.execute(
            "INSERT INTO pilot_accounts (id,clinic,role,email,name,password,salt) VALUES (?,?,?,?,?,?,?)",
            (physician, clinic, "physician", body.email.lower(), body.name.strip(), digest, salt),
        )
        set_registration(db, physician, body.board, body.license_number)
        audit(db, clinic, physician, "", clinic, "physician-registered")
    return {"id": physician, "clinic_name": clinic_name}


def set_registration(db, member, board, license_number):
    try:
        db.execute(
            """INSERT INTO pilot_verification(account,board,license) VALUES (?,?,?)
               ON CONFLICT(account) DO UPDATE SET board=excluded.board,license=excluded.license
               WHERE pilot_verification.board IS NULL""",
            (member, board.strip().upper(), license_number.upper()),
        )
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "That medical registration is already associated with an account.") from error


@router.post("/team/invitations", status_code=201)
def invite_colleague(body: InvitationRequest, request: Request):
    code = token()
    with database() as db:
        physician, clinic, _, _ = account(db, request, "physician")
        db.execute("INSERT INTO pilot_team_invitations VALUES (?,?,?,?)",
                   (token_digest(code), clinic, body.email.lower(), int(time.time()) + 86400))
        audit(db, clinic, physician, "", clinic, "physician-invited")
    return JSONResponse({"invitation": code}, status_code=201, headers=PRIVATE)


@router.post("/team/patients/{patient}/physicians/{colleague}", status_code=204)
def assign_colleague(patient: str, colleague: str, request: Request):
    return change_care_access(patient, colleague, request, True)


@router.delete("/team/patients/{patient}/physicians/{colleague}", status_code=204)
def remove_colleague(patient: str, colleague: str, request: Request):
    return change_care_access(patient, colleague, request, False)


def change_care_access(patient, colleague, request, grant):
    with database() as db:
        physician, clinic, _, _ = account(db, request, "physician")
        allowed = db.execute(
            """SELECT 1 FROM pilot_audit WHERE clinic=? AND actor=? AND patient=?
               AND action='patient-invited'""", (clinic, physician, patient)
        ).fetchone()
        teammate = db.execute(
            "SELECT 1 FROM pilot_accounts WHERE id=? AND clinic=? AND role='physician'",
            (colleague, clinic),
        ).fetchone()
        if not allowed or not teammate or physician == colleague:
            raise HTTPException(404, "Patient or clinic colleague not found.")
        sql = "INSERT OR IGNORE INTO pilot_care VALUES (?,?)" if grant else (
            "DELETE FROM pilot_care WHERE physician=? AND patient=?"
        )
        change = db.execute(sql, (colleague, patient))
        if change.rowcount:
            audit(db, clinic, physician, patient, colleague,
                  "care-access-granted" if grant else "care-access-revoked")
    return Response(status_code=204)


SIGN_IN_LIMIT = 5
SIGN_IN_LOCK_SECONDS = 15 * 60


def check_password(db, email, password):
    """Return ``(id, role)`` when the password matches, otherwise a refusal response.

    Failures are counted per email address, including addresses with no account,
    so the lockout neither reveals which emails exist nor allows unlimited guessing.
    The refusal is returned rather than raised so the failure count is committed.
    """
    now = int(time.time())
    email = email.lower()
    locked = db.execute("SELECT locked_until FROM pilot_sign_in_attempts WHERE email=?", (email,)).fetchone()
    if locked and locked[0] > now:
        return JSONResponse({"detail": "Too many attempts. Try again in 15 minutes."},
                            status_code=429, headers=PRIVATE)
    row = db.execute("SELECT id,role,password,salt FROM pilot_accounts WHERE email=?", (email,)).fetchone()
    digest = password_hash(password, row[3] if row and row[3] else bytes(16))
    if row and row[2] and secrets.compare_digest(row[2], digest):
        db.execute("DELETE FROM pilot_sign_in_attempts WHERE email=?", (email,))
        return row[0], row[1]
    db.execute(
        """INSERT INTO pilot_sign_in_attempts(email,failures) VALUES (?,1)
           ON CONFLICT(email) DO UPDATE SET failures=failures+1""", (email,)
    )
    failures = db.execute("SELECT failures FROM pilot_sign_in_attempts WHERE email=?", (email,)).fetchone()[0]
    if failures >= SIGN_IN_LIMIT:
        db.execute("UPDATE pilot_sign_in_attempts SET failures=0,locked_until=? WHERE email=?",
                   (now + SIGN_IN_LOCK_SECONDS, email))
    return JSONResponse({"detail": "Email or password could not be verified."}, status_code=401, headers=PRIVATE)


@router.post("/sessions")
def sign_in(body: Credentials):
    with database() as db:
        checked = check_password(db, body.email, body.password)
        if isinstance(checked, JSONResponse):
            return checked
        row = checked
        verified = db.execute(
            "SELECT email_verified,board_verified FROM pilot_verification WHERE account=?", (row[0],)
        ).fetchone()
        if verified is None or verified[0] is None:
            raise HTTPException(403, "Verify your email before signing in.")
        if row[1] == "physician" and verified[1] is None:
            raise HTTPException(403, "Your medical board registration is awaiting review.")
        mfa = db.execute("SELECT secret,last_counter,failures,locked_until FROM pilot_mfa WHERE account=? AND enabled=1",
                         (row[0],)).fetchone()
        if mfa:
            verification = accept_mfa(db, row[0], mfa, body.otp)
            if verification is not None:
                return verification
        session = token()
        db.execute("DELETE FROM pilot_sessions WHERE expires<=?", (int(time.time()),))
        db.execute("INSERT INTO pilot_sessions VALUES (?,?,?)",
                   (token_digest(session), row[0], int(time.time()) + 3600))
    return JSONResponse({"token": session, "role": row[1]}, headers=PRIVATE)


class EmailVerificationRequest(Credentials):
    board: str = Field(default="", max_length=100)
    license_number: str = Field(default="", max_length=40, pattern=r"^[A-Za-z0-9./-]*$")


class VerificationToken(BaseModel):
    token: str = Field(min_length=32, max_length=128)


def send_verification_email(recipient, code):
    origin = os.environ.get("CUSTODY_PUBLIC_ORIGIN", "http://127.0.0.1:8000").rstrip("/")
    send_account_email(
        recipient, "Verify your Opal email",
        f"Open this one-time link within 30 minutes:\n\n{origin}/verify-email#token={code}\n",
    )


def send_account_email(recipient, subject, content):
    host = os.environ.get("CUSTODY_SMTP_HOST", "")
    sender = os.environ.get("CUSTODY_SMTP_FROM", "")
    if not host or not sender:
        raise HTTPException(503, "Verification email is unavailable. Ask your clinic to configure email delivery.")
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(content)
    try:
        port = int(os.environ.get("CUSTODY_SMTP_PORT", "587"))
        with smtplib.SMTP(host, port, timeout=10) as mail:
            if host not in {"127.0.0.1", "localhost", "::1"}:
                mail.starttls(context=ssl.create_default_context())
            username = os.environ.get("CUSTODY_SMTP_USER")
            if username:
                mail.login(username, os.environ.get("CUSTODY_SMTP_PASSWORD", ""))
            mail.send_message(message)
    except (OSError, smtplib.SMTPException, ValueError) as error:
        raise HTTPException(503, "Verification email could not be delivered. Try again later.") from error


@router.post("/verification/email")
def request_email_verification(body: EmailVerificationRequest):
    code = token()
    now = int(time.time())
    digest = token_digest(code)
    with database() as db:
        checked = check_password(db, body.email, body.password)
        if isinstance(checked, JSONResponse):
            return checked
        member, role = checked
        if role == "physician" and body.board.strip() and body.license_number:
            set_registration(db, member, body.board, body.license_number)
        db.execute("INSERT OR IGNORE INTO pilot_verification(account) VALUES (?)", (member,))
        registered = db.execute(
            "SELECT email_verified,requested,board FROM pilot_verification WHERE account=?", (member,)
        ).fetchone()
        if registered[0] is not None:
            return {"status": "verified"}
        if role == "physician" and not registered[2]:
            raise HTTPException(422, "Enter your medical board and registration number.")
        if registered[1] and now - registered[1] < 60:
            raise HTTPException(429, "Wait one minute before requesting another link.")
        db.execute("UPDATE pilot_verification SET token_hash=?,expires=?,requested=? WHERE account=?",
                   (digest, now + 1800, now, member))
    try:
        send_verification_email(body.email.lower(), code)
    except HTTPException:
        with database() as db:
            db.execute("UPDATE pilot_verification SET requested=NULL WHERE account=? AND token_hash=?", (member, digest))
        raise
    return {"status": "sent"}


@router.post("/verification/email/confirm")
def verify_email(body: VerificationToken):
    now = int(time.time())
    with database() as db:
        row = db.execute(
            """SELECT a.id,a.clinic,a.role FROM pilot_verification v JOIN pilot_accounts a ON a.id=v.account
               WHERE v.token_hash=? AND v.expires>? AND v.email_verified IS NULL""",
            (token_digest(body.token), now),
        ).fetchone()
        if not row:
            raise HTTPException(400, "This verification link is expired or already used.")
        member, clinic, role = row
        db.execute("UPDATE pilot_verification SET email_verified=?,token_hash=NULL,expires=NULL WHERE account=?",
                   (now, member))
        audit(db, clinic, member, member if role == "patient" else "", member, "email-verified")
    return {"role": role}


class BoardReview(BaseModel):
    reference: str = Field(min_length=5, max_length=250, pattern=r"\S")


def require_reviewer(request):
    from .demo import REVIEWER, enabled

    expected = REVIEWER if enabled() else os.environ.get("CUSTODY_BOARD_REVIEW_TOKEN", "")
    supplied = request.headers.get("Authorization", "")
    if not expected or not secrets.compare_digest(supplied.encode(), f"Bearer {expected}".encode()):
        raise HTTPException(403, "Medical board reviewer access required.")


@router.get("/verification/board")
def pending_board_reviews(request: Request):
    require_reviewer(request)
    with database() as db:
        db.row_factory = sqlite3.Row
        entries = db.execute(
            """SELECT a.id,a.name,a.email,v.board,v.license,
                      CASE WHEN v.board_verified IS NULL THEN 'awaiting-review'
                           ELSE COALESCE(d.state,'approved') END AS state
               FROM pilot_verification v
               JOIN pilot_accounts a ON a.id=v.account
               LEFT JOIN pilot_board_delivery d ON d.account=a.id WHERE a.role='physician'
               AND v.email_verified IS NOT NULL AND v.board IS NOT NULL
               ORDER BY (v.board_verified IS NOT NULL), COALESCE(d.updated,v.email_verified) DESC
               LIMIT 100"""
        )
        return JSONResponse({"reviews": [dict(row) for row in entries]}, headers=PRIVATE)


@router.post("/verification/board/{physician}")
def approve_board(physician: str, body: BoardReview, request: Request):
    require_reviewer(request)
    with database() as db:
        row = db.execute("SELECT clinic FROM pilot_accounts WHERE id=? AND role='physician'", (physician,)).fetchone()
        change = db.execute(
            """UPDATE pilot_verification SET board_verified=?,review_reference=?
               WHERE account=? AND email_verified IS NOT NULL AND board IS NOT NULL AND board_verified IS NULL""",
            (int(time.time()), body.reference.strip(), physician),
        ) if row else None
        if not change or not change.rowcount:
            raise HTTPException(404, "No email-verified physician is awaiting review.")
        audit(db, row[0], "board-reviewer", "", physician, "medical-board-approved")
        db.execute("INSERT INTO pilot_board_delivery VALUES (?,?,?)",
                   (physician, "pending", int(time.time())))
    return {"status": "approved", "email": deliver_board_approval(physician)}


@router.post("/verification/board/{physician}/email")
def retry_board_email(physician: str, request: Request):
    require_reviewer(request)
    return {"email": deliver_board_approval(physician)}


def deliver_board_approval(physician):
    now = int(time.time())
    with database() as db:
        row = db.execute(
            """SELECT a.email,d.state,d.updated FROM pilot_accounts a
               JOIN pilot_board_delivery d ON d.account=a.id WHERE a.id=?""", (physician,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "No board approval email is queued.")
        if row[1] == "sent" or (row[1] == "sending" and now - row[2] < 120):
            return row[1]
        db.execute("UPDATE pilot_board_delivery SET state='sending',updated=? WHERE account=?", (now, physician))
    origin = os.environ.get("CUSTODY_PUBLIC_ORIGIN", "http://127.0.0.1:8000").rstrip("/")
    try:
        send_account_email(row[0], "Your Opal physician account is approved",
                           f"Your medical registration has been approved. Sign in here:\n\n{origin}/physician\n")
    except HTTPException:
        state = "failed"
    else:
        state = "sent"
    with database() as db:
        db.execute("UPDATE pilot_board_delivery SET state=?,updated=? WHERE account=?", (state, int(time.time()), physician))
    return state


def accept_mfa(db, member, settings, code):
    encrypted, last_counter, failures, locked_until = settings
    now = int(time.time())
    if locked_until > now:
        return JSONResponse({"detail": "Try another code in a few minutes."}, status_code=429, headers=PRIVATE)
    if not code:
        return JSONResponse({"detail": "Enter your six-digit authenticator code."}, status_code=401, headers=PRIVATE)
    totp = pyotp.TOTP(decrypt_media(encrypted).decode("ascii"))
    current = now // totp.interval
    for counter in (current, current - 1, current + 1):
        if counter > last_counter and secrets.compare_digest(totp.at(counter * totp.interval), code):
            db.execute("UPDATE pilot_mfa SET last_counter=?,failures=0,locked_until=0 WHERE account=?",
                       (counter, member))
            return None
    failures = failures + 1 if not locked_until else 1
    db.execute("UPDATE pilot_mfa SET failures=?,locked_until=? WHERE account=?",
               (failures, now + 300 if failures >= 5 else 0, member))
    return JSONResponse({"detail": "Authenticator code is invalid or already used."}, status_code=401, headers=PRIVATE)


class MfaCode(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")


@router.post("/mfa/setup")
def begin_mfa(request: Request):
    from .demo import PEOPLE, enabled

    with database() as db:
        member, _, _, name = account(db, request)
        if enabled() and any(member == person[0] for person in PEOPLE.values()):
            raise HTTPException(403, "Authenticator enrollment is unavailable on shared example accounts.")
        if db.execute("SELECT 1 FROM pilot_mfa WHERE account=? AND enabled=1", (member,)).fetchone():
            raise HTTPException(409, "Authenticator is already enabled.")
        secret = pyotp.random_base32()
        db.execute("INSERT OR REPLACE INTO pilot_mfa (account,secret) VALUES (?,?)",
                   (member, encrypt_media(secret.encode("ascii"))))
    uri = pyotp.TOTP(secret).provisioning_uri(name=name, issuer_name="Opal")
    return JSONResponse({"secret": secret, "uri": uri}, headers=PRIVATE)


@router.post("/mfa/confirm")
def confirm_mfa(body: MfaCode, request: Request):
    with database() as db:
        member, clinic, _, _ = account(db, request)
        settings = db.execute("SELECT secret,last_counter,failures,locked_until FROM pilot_mfa WHERE account=? AND enabled=0",
                              (member,)).fetchone()
        if settings is None:
            raise HTTPException(409, "Start authenticator setup first.")
        verification = accept_mfa(db, member, settings, body.code)
        if verification is not None:
            return verification
        db.execute("UPDATE pilot_mfa SET enabled=1 WHERE account=?", (member,))
        current_session = request.headers["Authorization"].split(" ", 1)[1]
        db.execute("DELETE FROM pilot_sessions WHERE account=? AND token<>?",
                   (member, token_digest(current_session)))
        audit(db, clinic, member, member if account(db, request)[2] == "patient" else "", member, "mfa-enabled")
    return {"enabled": True}


@router.delete("/sessions", status_code=204)
def sign_out(request: Request):
    with database() as db:
        account(db, request)
        _, _, value = request.headers["Authorization"].partition(" ")
        db.execute("DELETE FROM pilot_sessions WHERE token=?", (token_digest(value),))
    return Response(status_code=204)


@router.post("/patients", status_code=201)
def invite_patient(body: InvitationRequest, request: Request):
    result = create_invitation(body, request)
    return JSONResponse(result, status_code=201, headers=PRIVATE)


def create_invitation(body: InvitationRequest, request: Request):
    with database() as db:
        physician, clinic, _, _ = account(db, request, "physician")
        return save_invitation(db, body, physician, clinic)


def save_invitation(db, body, physician, clinic):
    invitation, patient = token(), token()
    if db.execute("SELECT 1 FROM pilot_accounts WHERE email=?", (body.email.lower(),)).fetchone():
        raise HTTPException(409, "An account already uses that email.")
    db.execute(
        """INSERT INTO pilot_accounts
           (id,clinic,role,email,name,invitation,invitation_expires) VALUES (?,?,?,?,?,?,?)""",
        (patient, clinic, "patient", body.email.lower(), body.name.strip(),
         token_digest(invitation), int(time.time()) + 86400),
    )
    db.execute("INSERT INTO pilot_care VALUES (?,?)", (physician, patient))
    if body.birth_date:
        db.execute("INSERT INTO pilot_patient_identity VALUES (?,?)", (patient, body.birth_date.isoformat()))
    audit(db, clinic, physician, patient, patient, "patient-invited")
    return {"id": patient, "invitation": invitation}


def session_digest(request):
    return token_digest(request.headers.get("Authorization", "").partition(" ")[2])


def require_chart_access(db, request, patient):
    if not db.execute(
        "SELECT 1 FROM pilot_chart_access WHERE session=? AND patient=? AND expires>?",
        (session_digest(request), patient, int(time.time())),
    ).fetchone():
        raise HTTPException(403, "Confirm the patient and choose a reason to open this record.")


class ChartLookup(BaseModel):
    name: str = Field(default="", max_length=100)
    birth_date: date | None = None
    record_id: str = Field(default="", max_length=100)
    purpose: str = Field(pattern=r"^(appointment|follow-up|care-coordination)$")


@router.post("/patients/open-chart")
def open_chart(body: ChartLookup, request: Request):
    with database() as db:
        physician, clinic, _, _ = account(db, request, "physician")
        if body.record_id.strip():
            match, values = "a.id=?", (body.record_id.strip(),)
        elif body.birth_date and body.name.strip():
            match, values = "a.name=? COLLATE NOCASE AND i.birth_date=?", (
                body.name.strip(), body.birth_date.isoformat(),
            )
        else:
            raise HTTPException(422, "Enter a record ID or the full name and date of birth.")
        rows = db.execute(
            f"""SELECT a.id,a.name FROM pilot_accounts a JOIN pilot_care c ON c.patient=a.id
                LEFT JOIN pilot_patient_identity i ON i.patient=a.id
                WHERE c.physician=? AND a.clinic=? AND {match} LIMIT 2""",
            (physician, clinic, *values),
        ).fetchall()
        if not rows:
            raise HTTPException(404, "No assigned patient matches those identifiers.")
        if len(rows) != 1:
            raise HTTPException(409, "More than one record matches. Use the patient’s unique record ID.")
        patient, name = rows[0]
        digest = session_digest(request)
        db.execute("DELETE FROM pilot_chart_access WHERE session=? OR expires<=?", (digest, int(time.time())))
        db.execute("INSERT INTO pilot_chart_access VALUES (?,?,?)", (digest, patient, int(time.time()) + 900))
        audit(db, clinic, physician, patient, patient, "chart-opened:" + body.purpose)
    return {"id": patient, "name": name, "expires": int(time.time()) + CHART_SECONDS}


CHART_SECONDS = 900


@router.delete("/patients/open-chart", status_code=204)
def close_chart(request: Request):
    """End chart access early so an unattended workstation does not keep it open."""
    with database() as db:
        principal = account(db, request, "physician")
        digest = session_digest(request)
        opened = db.execute(
            "SELECT patient FROM pilot_chart_access WHERE session=? AND expires>?", (digest, int(time.time()))
        ).fetchall()
        db.execute("DELETE FROM pilot_chart_access WHERE session=?", (digest,))
        for (patient,) in opened:
            audit(db, principal.clinic, principal.id, patient, patient, "chart-closed")
    return Response(status_code=204)


def open_chart_summary(db, request):
    row = db.execute(
        """SELECT a.id,a.name,g.expires,i.birth_date FROM pilot_chart_access g
           JOIN pilot_accounts a ON a.id=g.patient
           LEFT JOIN pilot_patient_identity i ON i.patient=a.id
           WHERE g.session=? AND g.expires>?""",
        (session_digest(request), int(time.time())),
    ).fetchone()
    return dict(zip(("id", "name", "expires", "birth_date"), row)) if row else None


def audit_events(db, member, where, values, limit=50):
    """Recent audit events with readable actor and patient names.

    Actor account IDs are not returned: patients see who acted, not internal identifiers.
    ``where`` is always a constant SQL fragment from this package; values are bound.
    """
    rows = db.execute(
        f"""SELECT e.action,e.resource,e.timestamp,e.actor,actor.name,actor.role,p.name
            FROM pilot_audit e
            LEFT JOIN pilot_accounts actor ON actor.id=e.actor
            LEFT JOIN pilot_accounts p ON p.id=e.patient
            WHERE {where} ORDER BY e.timestamp DESC, e.id DESC LIMIT ?""",
        (*values, limit),
    ).fetchall()
    return [
        {
            "action": action, "resource": resource, "timestamp": timestamp,
            "actor_name": "You" if actor == member else name or SYSTEM_ACTORS.get(actor, "System"),
            "actor_role": role or "system",
            "patient_name": patient_name or "",
        }
        for action, resource, timestamp, actor, name, role, patient_name in rows
    ]


@router.post("/patients/activate", status_code=204)
def activate(body: Enrollment):
    salt = secrets.token_bytes(16)
    digest = password_hash(body.password, salt)
    with database() as db:
        row = db.execute(
            """SELECT id,clinic FROM pilot_accounts WHERE email=? AND role='patient'
               AND invitation=? AND invitation_expires>?""",
            (body.email.lower(), token_digest(body.invitation), int(time.time())),
        ).fetchone()
        if row is None:
            raise HTTPException(403, "Invitation is invalid or expired.")
        db.execute(
            """UPDATE pilot_accounts SET password=?,salt=?,invitation=NULL,invitation_expires=NULL
               WHERE id=?""", (digest, salt, row[0]),
        )
        audit(db, row[1], row[0], row[0], row[0], "patient-activated")
    return Response(status_code=204)


@router.get("/workspace")
def workspace(request: Request):
    with database() as db:
        member, clinic, role, name = account(db, request)
        registration_requests = []
        colleagues = []
        db.row_factory = sqlite3.Row
        if role == "physician":
            colleagues = [dict(row) for row in db.execute(
                "SELECT id,name FROM pilot_accounts WHERE clinic=? AND role='physician' AND id<>? ORDER BY name",
                (clinic, member),
            )]
            registration_requests = [dict(row) for row in db.execute(
                "SELECT id,name,email FROM pilot_registration_requests WHERE clinic=? LIMIT 100", (clinic,)
            )]
            patients = db.execute(
                """SELECT a.id,a.name,a.email,i.birth_date,a.password IS NOT NULL AS activated
                   FROM pilot_accounts a JOIN pilot_care c ON c.patient=a.id
                   LEFT JOIN pilot_patient_identity i ON i.patient=a.id
                   WHERE c.physician=? ORDER BY a.name COLLATE NOCASE, i.birth_date""",
                (member,),
            )
            patient_rows = [dict(row) for row in patients]
            documents = db.execute(
                """SELECT d.id,d.title,d.patient,d.released,d.mime,d.physician=? AS can_release
                   FROM pilot_documents d JOIN pilot_care c ON c.patient=d.patient
                   JOIN pilot_chart_access g ON g.patient=d.patient
                   WHERE c.physician=? AND g.session=? AND g.expires>?
                   AND (d.physician=? OR d.released=1) ORDER BY d.rowid DESC""",
                (member, member, session_digest(request), int(time.time()), member),
            )
            documents = [dict(row) for row in documents]
            db.row_factory = None
            events = audit_events(
                db, member, "e.patient IN (SELECT patient FROM pilot_care WHERE physician=?)", (member,)
            )
            chart = open_chart_summary(db, request)
        else:
            patient_rows = []
            chart = None
            documents = [dict(row) for row in db.execute(
                "SELECT id,title,patient,released,mime FROM pilot_documents WHERE patient=? AND released=1 ORDER BY rowid DESC",
                (member,),
            )]
            # Access logs stay with the clinic: they are kept for oversight and can be
            # produced on formal request, but are not part of the patient portal.
            events = []
        return JSONResponse({"role": role, "name": name, "patients": patient_rows,
                             "clinic_code": clinic if role == "physician" else "",
                             "registration_requests": registration_requests,
                             "colleagues": colleagues,
                             "chart": chart,
                             "documents": documents,
                             "events": events}, headers=PRIVATE)


@router.post("/documents", status_code=201)
async def upload(request: Request, patient: str, title: str):
    with database() as db:
        physician, clinic, _, _ = account(db, request, "physician")
        require_chart_access(db, request, patient)
        if not db.execute("SELECT 1 FROM pilot_care WHERE physician=? AND patient=?",
                          (physician, patient)).fetchone():
            raise HTTPException(404, "Patient is outside your care list.")
    if not 1 <= len(title.strip()) <= 100:
        raise HTTPException(422, "Enter a study title between 1 and 100 characters.")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "Images must be 10 MB or less.")
        content.extend(chunk)
    try:
        await run_in_threadpool(scan_media, bytes(content))
    except MalwareDetected as error:
        raise HTTPException(422, str(error)) from error
    except ScannerUnavailable as error:
        raise HTTPException(503, str(error)) from error
    preview = None
    if content[128:132] == b"DICM":
        from .dicom_preview import render_preview

        try:
            preview = await run_in_threadpool(render_preview, bytes(content))
        except ImportError as error:
            raise HTTPException(503, "Install the DICOM preview dependencies.") from error
        except (AttributeError, KeyError, RuntimeError, ValueError, TypeError, OSError) as error:
            raise HTTPException(415, "Unsupported DICOM. Use an uncompressed single-frame grayscale image.") from error
        mime = "application/dicom"
    else:
        mime = "application/pdf" if content.startswith(b"%PDF-") else image_type(content)
    if mime is None:
        raise HTTPException(415, "Upload a synthetic DICOM, PNG, JPEG or PDF.")
    encrypted = await run_in_threadpool(encrypt_media, content)
    encrypted_preview = await run_in_threadpool(encrypt_media, preview) if preview is not None else None
    document = token()
    with database() as db:
        account(db, request, "physician")
        require_chart_access(db, request, patient)
        if not db.execute("SELECT 1 FROM pilot_care WHERE physician=? AND patient=?",
                          (physician, patient)).fetchone():
            raise HTTPException(404, "Patient is outside your care list.")
        db.execute("INSERT INTO pilot_documents VALUES (?,?,?,?,?,?,?,0)",
                   (document, physician, patient, title.strip(), mime, encrypted,
                    hashlib.sha256(content).hexdigest()))
        if encrypted_preview is not None:
            db.execute("INSERT INTO pilot_previews VALUES (?,?)", (document, encrypted_preview))
        audit(db, clinic, physician, patient, document, "study-uploaded")
    return {"id": document}


@router.post("/documents/{document}/release", status_code=204)
def release(document: str, request: Request):
    return set_release(document, request, True)


@router.delete("/documents/{document}/release", status_code=204)
def unrelease(document: str, request: Request):
    return set_release(document, request, False)


def set_release(document, request, released):
    from .clinical import clinical_db, emit

    with clinical_db() as db:
        physician, clinic, _, _ = account(db, request, "physician")
        row = db.execute(
            """SELECT d.patient,d.released FROM pilot_documents d JOIN pilot_care c ON c.patient=d.patient
               WHERE d.id=? AND d.physician=? AND c.physician=?""",
            (document, physician, physician),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Study not found.")
        require_chart_access(db, request, row[0])
        if bool(row[1]) != released:
            db.execute("UPDATE pilot_documents SET released=? WHERE id=?", (int(released), document))
            audit(db, clinic, physician, row[0], document, "study-released" if released else "study-withdrawn")
            emit(db, clinic, row[0], "imaging.released" if released else "imaging.withdrawn", document)
    return Response(status_code=204)


@router.get("/documents/{document}/image")
def view(document: str, request: Request, download: bool = False):
    from .clinical import clinical_db, emit

    with clinical_db() as db:
        member, clinic, role, _ = account(db, request)
        row = db.execute(
            """SELECT patient,mime,content FROM pilot_documents d WHERE id=? AND
               ((?='physician' AND (physician=? OR released=1) AND EXISTS (
                    SELECT 1 FROM pilot_care c WHERE c.patient=d.patient AND c.physician=?
               )) OR (patient=? AND ?='patient' AND released=1))""",
            (document, role, member, member, member, role),
        ).fetchone()
        if row:
            if role == "physician":
                require_chart_access(db, request, row[0])
            download = download or row[1] == "application/pdf"
            audit(db, clinic, member, row[0], document, "study-downloaded" if download else "study-opened")
            if role == "patient":
                emit(db, clinic, row[0], "imaging.downloaded" if download else "imaging.viewed", document)
        else:
            audit(db, clinic, member, member if role == "patient" else "", document, "access-denied")
    if row is None:
        raise HTTPException(404, "Study not found.", headers=PRIVATE)
    headers = {**PRIVATE, "X-Content-Type-Options": "nosniff"}
    if row[1] == "application/dicom" and not download:
        with database() as db:
            preview = db.execute("SELECT png FROM pilot_previews WHERE document=?", (document,)).fetchone()
        return Response(decrypt_media(preview[0]), media_type="image/png", headers=headers)
    if download:
        extension = {"image/png": "png", "image/jpeg": "jpg", "application/pdf": "pdf",
                     "application/dicom": "dcm"}[row[1]]
        headers["Content-Disposition"] = f'attachment; filename="study.{extension}"'
    return Response(decrypt_media(row[2]), media_type=row[1], headers=headers)
