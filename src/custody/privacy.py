"""Patient-facing care team and record download.

A portable copy of one's own record supports the right of access in health
privacy law (for example HIPAA or PHIPA). The download mirrors what the
patient portal shows. Access logs are retained server-side for oversight and
are not included. A real deployment must define its designated record set
and how it answers formal requests for an accounting of access, with counsel.
"""
import json
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from .clinical import KINDS, PHYSICIAN_ONLY, clinical_db, records
from .pilot import PRIVATE, account, audit

router = APIRouter(prefix="/pilot/me")


def care_team(db, patient):
    rows = db.execute(
        """SELECT a.name, clinic.name
           FROM pilot_care c
           JOIN pilot_accounts a ON a.id=c.physician
           JOIN pilot_clinics clinic ON clinic.id=a.clinic
           WHERE c.patient=? ORDER BY a.name""",
        (patient,),
    ).fetchall()
    return [{"name": name, "clinic": clinic} for name, clinic in rows]


@router.get("/care-team")
def my_care_team(request: Request):
    with clinical_db() as db:
        principal = account(db, request, "patient")
        return JSONResponse({"care_team": care_team(db, principal.id)}, headers=PRIVATE)


@router.get("/export")
def export_my_record(request: Request):
    with clinical_db() as db:
        principal = account(db, request, "patient")
        email, birth_date = db.execute(
            """SELECT a.email, i.birth_date FROM pilot_accounts a
               LEFT JOIN pilot_patient_identity i ON i.patient=a.id WHERE a.id=?""",
            (principal.id,),
        ).fetchone()
        documents = [
            dict(zip(("id", "title", "type", "sha256"), row))
            for row in db.execute(
                "SELECT id,title,mime,checksum FROM pilot_documents WHERE patient=? AND released=1",
                (principal.id,),
            )
        ]
        audit(db, principal.clinic, principal.id, principal.id, principal.id, "record-exported")
        export = {
            "format": "opal-patient-export/1",
            "generated_at": int(time.time()),
            "patient": {"name": principal.name, "email": email, "birth_date": birth_date},
            "care_team": care_team(db, principal.id),
            "records": {
                kind: records(db, principal.id, kind)
                for kind in sorted(KINDS - PHYSICIAN_ONLY)
            },
            "documents": documents,
        }
    return Response(
        json.dumps(export, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={**PRIVATE, "Content-Disposition": 'attachment; filename="my-opal-record.json"'},
    )
