"""Small HTTP service around the log. Run with: uvicorn custody.api:app"""
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .log import AccessLog

app = FastAPI(title="Custody access log")
_key = Ed25519PrivateKey.generate()  # demo only: a real service would load a stored key
log = AccessLog(signing_key=_key)


class Access(BaseModel):
    actor: str
    action: str
    study: str


@app.post("/entries")
def add_entry(body: Access):
    return {"index": log.append(body.actor, body.action, body.study)}


@app.get("/tree-head")
def tree_head():
    return log.tree_head()


@app.get("/receipts/{index}")
def receipt(index: int):
    if not 0 <= index < len(log):
        raise HTTPException(status_code=404, detail="No such entry")
    return log.receipt(index)
