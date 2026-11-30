"""Normalize a synthetic FHIR R4 Patient before creating a local invitation."""
import os
from typing import Literal
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
from urllib.request import Request as FetchRequest

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from .pilot import PRIVATE, InvitationRequest, account, create_invitation, database

router = APIRouter(prefix="/pilot/integrations")


class HumanName(BaseModel):
    text: str = ""
    given: list[str] = Field(default_factory=list, max_length=10)
    family: str = ""


class ContactPoint(BaseModel):
    system: str
    value: str


class FhirPatient(BaseModel):
    resourceType: Literal["Patient"]
    name: list[HumanName] = Field(min_length=1, max_length=10)
    telecom: list[ContactPoint] = Field(min_length=1, max_length=20)
    active: bool = True


@router.post("/fhir/patients", status_code=201)
def import_patient(resource: FhirPatient, request: Request):
    if not resource.active:
        raise HTTPException(422, "The source patient must be active.")
    name = resource.name[0]
    label = name.text.strip() or " ".join([*name.given, name.family]).strip()
    email = next((contact.value for contact in resource.telecom if contact.system == "email"), "")
    try:
        invitation = InvitationRequest(email=email.strip(), name=label)
    except ValidationError as error:
        raise HTTPException(422, "The resource needs a patient name and an email contact.") from error
    return JSONResponse(create_invitation(invitation, request), status_code=201, headers=PRIVATE)


class SourceRead(BaseModel):
    resource_id: str = Field(pattern=r"^[A-Za-z0-9-][A-Za-z0-9.-]{0,63}$")


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@router.post("/fhir/read-patient", status_code=201)
def read_source_patient(body: SourceRead, request: Request):
    with database() as db:
        _, clinic, _, _ = account(db, request, "physician")
    base = os.environ.get("CUSTODY_FHIR_BASE", "").rstrip("/")
    credential = os.environ.get("CUSTODY_FHIR_TOKEN")
    if not base or not credential or os.environ.get("CUSTODY_FHIR_CLINIC") != clinic:
        raise HTTPException(503, "This clinic has no configured FHIR sandbox connection.")
    target = urlsplit(base)
    if target.scheme != "https" or not target.hostname or target.username or target.password or target.query or target.fragment:
        raise HTTPException(503, "Configure a valid HTTPS FHIR base address.")
    outbound = FetchRequest(f"{base}/Patient/{body.resource_id}", headers={
        "Authorization": f"Bearer {credential}",
        "Accept": "application/fhir+json",
    })
    try:
        with build_opener(ProxyHandler({}), RejectRedirect()).open(outbound, timeout=10) as reply:
            resource = FhirPatient.model_validate_json(reply.read(256_000))
    except (URLError, TimeoutError, ValueError) as error:
        raise HTTPException(502, "The FHIR sandbox did not return a usable Patient resource.") from error
    return import_patient(resource, request)
