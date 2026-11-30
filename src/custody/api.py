"""Small HTTP service around the log. Run with: uvicorn custody.api:app"""
import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from threading import Lock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import sharing
from .agents import router as agent_router
from .clinical import execute_due
from .clinical import router as clinical_router
from .demo import router as demo_router
from .integrations import router as integration_router
from .log import AccessLog, verify_receipt
from .pilot import router as pilot_router
from .privacy import router as privacy_router
from .security_headers import SecurityHeaders


async def run_clinic_worker():
    while True:
        try:
            await run_in_threadpool(execute_due)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Clinic worker execution failed")
        await asyncio.sleep(2)


@asynccontextmanager
async def lifespan(_app):
    worker = asyncio.create_task(run_clinic_worker())
    try:
        yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


app = FastAPI(title="Custody access log", lifespan=lifespan)
app.include_router(pilot_router)
app.include_router(clinical_router)
app.include_router(integration_router)
app.include_router(agent_router)
app.include_router(demo_router)
app.include_router(privacy_router)
app.add_middleware(SecurityHeaders)
_key = Ed25519PrivateKey.generate()  # demo only: a real service would load a stored key
log = AccessLog(signing_key=_key)
_lock = Lock()
_web = Path(__file__).with_name("web")
app.mount("/assets", StaticFiles(directory=_web), name="assets")
_private = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_workflow_logger = logging.getLogger("uvicorn.error").getChild("custody.workflow")


@app.get("/physician", include_in_schema=False)
@app.get("/patient", include_in_schema=False)
def pilot_portal():
    return FileResponse(_web / "pilot.html", headers=_private)


@app.get("/verify-email", include_in_schema=False)
def email_verification_page():
    return FileResponse(_web / "verification.html", headers=_private)


@app.get("/review-board", include_in_schema=False)
def board_review_page():
    return FileResponse(_web / "verification.html", headers=_private)


def bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" else ""


def require_clinician(request: Request):
    expected = os.environ.get("CUSTODY_CLINICIAN_TOKEN")
    if not expected:
        raise HTTPException(503, "Clinician sharing is disabled")
    if not secrets.compare_digest(bearer(request).encode(), expected.encode()):
        raise HTTPException(403, "Clinician access denied")


@app.get("/view", include_in_schema=False)
def patient_view():
    return FileResponse(_web / "patient.html", headers=_private)


def save_share(label: str, media_type: str, content: bytes):
    with _lock:
        grant = sharing.create_share(label, media_type, content)
        log.append("clinician", "image-shared", grant["id"])
        return grant


@app.post("/shares", status_code=201)
async def upload_image(request: Request):
    require_clinician(request)
    label = request.query_params.get("label", "").strip()
    if not 1 <= len(label) <= 100:
        raise HTTPException(422, "Enter a study label of 1 to 100 characters")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > sharing.MAX_IMAGE_BYTES:
            raise HTTPException(413, "Images must be 10 MB or less")
        content.extend(chunk)
    media_type = sharing.image_type(content)
    if media_type is None:
        raise HTTPException(415, "Upload a PNG or JPEG image")
    grant = await run_in_threadpool(save_share, label, media_type, bytes(content))
    return JSONResponse(grant, status_code=201, headers=_private)


@app.get("/shares/{share_id}/image")
def patient_image(share_id: str, request: Request):
    if len(share_id) != 32 or any(c not in "0123456789abcdef" for c in share_id):
        share_id = "unknown"
    with _lock:
        image = sharing.open_share(share_id, bearer(request))
        if image is None:
            log.append("visitor", "view-denied", share_id)
            raise HTTPException(403, "Image access denied", headers=_private)
        log.append("patient link", "view-allowed", share_id)
    media_type, content = image
    return Response(
        content, media_type=media_type,
        headers={**_private, "X-Content-Type-Options": "nosniff"},
    )


@app.delete("/shares/{share_id}", status_code=204)
def revoke_image(share_id: str, request: Request):
    require_clinician(request)
    with _lock:
        if not sharing.revoke_share(share_id):
            raise HTTPException(404, "Active share not found")
        log.append("clinician", "share-revoked", share_id)
    return Response(status_code=204)


class ProviderEvent(BaseModel):
    event_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")
    share_id: str = Field(pattern=r"^[a-f0-9]{32}$")


@app.post("/integrations/provider/study-ready")
def provider_event(body: ProviderEvent, request: Request):
    require_clinician(request)
    with _lock:
        try:
            run = sharing.route_provider_event(body.event_id, body.share_id)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
    _workflow_logger.info("event_id=%s state=%s", body.event_id, run["state"])
    return JSONResponse(run, headers=_private)


@app.get("/workflows")
def workflow_history(request: Request):
    require_clinician(request)
    return JSONResponse({"runs": sharing.workflow_runs()}, headers=_private)


@app.get("/", include_in_schema=False)
def homepage():
    return FileResponse(_web / "landing.html")


@app.get("/custody", include_in_schema=False)
def dashboard():
    return FileResponse(_web / "index.html")


class Access(BaseModel):
    actor: str
    action: str
    study: str


@app.post("/entries")
def add_entry(body: Access):
    with _lock:
        return {"index": log.append(body.actor, body.action, body.study)}


@app.get("/entries")
def list_entries():
    with _lock:
        return {"entries": log.recent_entries(), "tree_head": log.tree_head()}


@app.get("/tree-head")
def tree_head():
    with _lock:
        return log.tree_head()


@app.get("/receipts/{index}")
def receipt(index: int):
    with _lock:
        if not 0 <= index < len(log):
            raise HTTPException(status_code=404, detail="No such entry")
        return log.receipt(index)


@app.get("/receipts/{index}/verification")
def receipt_verification(index: int):
    access_receipt = receipt(index)
    return {
        "receipt": access_receipt,
        "verified": verify_receipt(access_receipt, _key.public_key()),
    }
