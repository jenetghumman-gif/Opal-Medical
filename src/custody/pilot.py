"""Account-scoped imaging delivery for the synthetic MedConductor pilot."""
import hashlib
import secrets
import sqlite3
import time
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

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
            CREATE TABLE IF NOT EXISTS pilot_sessions (
                token BLOB PRIMARY KEY, account TEXT REFERENCES pilot_accounts(id),
                expires INTEGER NOT NULL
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
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def audit(db, clinic, actor, patient, resource, action):
    db.execute(
        "INSERT INTO pilot_audit (clinic,actor,patient,resource,action,timestamp) VALUES (?,?,?,?,?,?)",
        (clinic, actor, patient, resource, action, int(time.time())),
    )


def account(db, request, role=None):
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    row = db.execute(
        """SELECT a.id,a.clinic,a.role,a.name FROM pilot_accounts a
           JOIN pilot_sessions s ON s.account=a.id WHERE s.token=? AND s.expires>?""",
        (token_digest(value if scheme.lower() == "bearer" else ""), int(time.time())),
    ).fetchone()
    if row is None:
        raise HTTPException(401, "Sign in to continue.")
    if role and row[2] != role:
        raise HTTPException(403, "This account cannot perform that action.")
    return row


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(min_length=12, max_length=128)


class Registration(Credentials):
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    clinic: str = Field(min_length=1, max_length=100, pattern=r"\S")


class InvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")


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
        db.execute("INSERT INTO pilot_clinics VALUES (?,?)", (clinic, body.clinic.strip()))
        db.execute(
            "INSERT INTO pilot_accounts (id,clinic,role,email,name,password,salt) VALUES (?,?,?,?,?,?,?)",
            (physician, clinic, "physician", body.email.lower(), body.name.strip(), digest, salt),
        )
        audit(db, clinic, physician, "", clinic, "physician-registered")
    return {"id": physician, "clinic_name": body.clinic.strip()}


@router.post("/sessions")
def sign_in(body: Credentials):
    with database() as db:
        row = db.execute(
            "SELECT id,role,password,salt FROM pilot_accounts WHERE email=?", (body.email.lower(),)
        ).fetchone()
        salt = row[3] if row and row[3] else bytes(16)
        digest = password_hash(body.password, salt)
        if not row or not row[2] or not secrets.compare_digest(row[2], digest):
            raise HTTPException(401, "Email or password could not be verified.")
        session = token()
        db.execute("DELETE FROM pilot_sessions WHERE expires<=?", (int(time.time()),))
        db.execute("INSERT INTO pilot_sessions VALUES (?,?,?)",
                   (token_digest(session), row[0], int(time.time()) + 3600))
    return JSONResponse({"token": session, "role": row[1]}, headers=PRIVATE)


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
    audit(db, clinic, physician, patient, patient, "patient-invited")
    return {"id": patient, "invitation": invitation}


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
        db.row_factory = sqlite3.Row
        if role == "physician":
            registration_requests = [dict(row) for row in db.execute(
                "SELECT id,name,email FROM pilot_registration_requests WHERE clinic=? LIMIT 100", (clinic,)
            )]
            patients = db.execute(
                """SELECT a.id,a.name,a.email FROM pilot_accounts a
                   JOIN pilot_care c ON c.patient=a.id WHERE c.physician=? ORDER BY a.name""",
                (member,),
            )
            patient_rows = [dict(row) for row in patients]
            documents = db.execute(
                "SELECT id,title,patient,released,mime FROM pilot_documents WHERE physician=? ORDER BY rowid DESC",
                (member,),
            )
            events = db.execute(
                """SELECT a.action,a.resource,a.timestamp FROM pilot_audit a
                   JOIN pilot_care c ON c.patient=a.patient WHERE c.physician=? ORDER BY a.id DESC LIMIT 50""",
                (member,),
            )
        else:
            patient_rows = []
            documents = db.execute(
                "SELECT id,title,patient,released,mime FROM pilot_documents WHERE patient=? AND released=1 ORDER BY rowid DESC",
                (member,),
            )
            events = db.execute(
                "SELECT action,resource,timestamp FROM pilot_audit WHERE patient=? ORDER BY id DESC LIMIT 50",
                (member,),
            )
        return JSONResponse({"role": role, "name": name, "patients": patient_rows,
                             "clinic_code": clinic if role == "physician" else "",
                             "registration_requests": registration_requests,
                             "documents": [dict(row) for row in documents],
                             "events": [dict(row) for row in events]}, headers=PRIVATE)


@router.post("/documents", status_code=201)
async def upload(request: Request, patient: str, title: str):
    with database() as db:
        physician, clinic, _, _ = account(db, request, "physician")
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
    document = token()
    with database() as db:
        account(db, request, "physician")
        db.execute("INSERT INTO pilot_documents VALUES (?,?,?,?,?,?,?,0)",
                   (document, physician, patient, title.strip(), mime, content,
                    hashlib.sha256(content).hexdigest()))
        if preview is not None:
            db.execute("INSERT INTO pilot_previews VALUES (?,?)", (document, preview))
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
            "SELECT patient,released FROM pilot_documents WHERE id=? AND physician=?",
            (document, physician),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Study not found.")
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
            """SELECT patient,mime,content FROM pilot_documents WHERE id=? AND
               ((physician=? AND ?='physician') OR (patient=? AND ?='patient' AND released=1))""",
            (document, member, role, member, role),
        ).fetchone()
        if row:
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
        return Response(preview[0], media_type="image/png", headers=headers)
    if download:
        extension = {"image/png": "png", "image/jpeg": "jpg", "application/pdf": "pdf",
                     "application/dicom": "dcm"}[row[1]]
        headers["Content-Disposition"] = f'attachment; filename="study.{extension}"'
    return Response(row[2], media_type=row[1], headers=headers)
