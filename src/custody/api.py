"""Opal web service: portals, clinic worker and the signed receipt log.

Run with: uvicorn custody.api:app
"""
import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from threading import Lock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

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


app = FastAPI(title="Opal", lifespan=lifespan)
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


@app.get("/", include_in_schema=False)
def homepage():
    return FileResponse(_web / "landing.html")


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
