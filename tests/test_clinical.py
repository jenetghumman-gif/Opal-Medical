import json
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
from fastapi import HTTPException, Request

from custody import clinical, pilot


def payload(response):
    return json.loads(response.body)


def authenticated(credentials):
    session = payload(pilot.sign_in(credentials))["token"]
    return Request({"type": "http", "headers": [(b"authorization", f"Bearer {session}".encode())]})


@pytest.fixture
def clinic(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path))
    doctor = pilot.Registration(email="doctor@example.test", password="synthetic-password",
                                name="Dr Example", clinic="Demo Clinic",
                                board="Demo Board", license_number="DEMO-1")
    member = pilot.register(doctor)["id"]
    with pilot.database() as db:
        db.execute("UPDATE pilot_verification SET email_verified=1,board_verified=1 WHERE account=?", (member,))
    physician = authenticated(doctor)
    credentials = pilot.Credentials(email="patient@example.test", password="synthetic-password")
    invitation = pilot.create_invitation(
        pilot.InvitationRequest(email=credentials.email, name="Demo Patient"), physician
    )
    pilot.activate(pilot.Enrollment(**credentials.model_dump(), invitation=invitation["invitation"]))
    with pilot.database() as db:
        db.execute("INSERT INTO pilot_verification(account,email_verified) VALUES (?,1)", (invitation["id"],))
    pilot.open_chart(pilot.ChartLookup(record_id=invitation["id"], purpose="follow-up"), physician)
    return physician, authenticated(credentials), invitation["id"]


def test_appointment_worker_schedules_and_cancels_reminders(clinic):
    physician, patient, patient_id = clinic
    start = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
    appointment = clinical.Record(title="Demo visit", starts=start, state="scheduled")
    key = clinical.write_record(patient_id, "appointments", appointment, physician)["id"]
    assert clinical.execute_due() == 1
    assert len(payload(clinical.read_records(patient_id, "notifications", patient))["records"]) == 1
    assert {row["state"] for row in payload(clinical.workflow_steps(physician))["steps"]} == {"done", "queued"}
    cancellation = appointment.model_copy(update={"state": "cancelled", "reference": key})
    clinical.write_record(patient_id, "appointments", cancellation, physician)
    assert {row["state"] for row in payload(clinical.workflow_steps(physician))["steps"]} == {"done", "skipped"}


def test_questionnaire_validates_and_workflow_waits_for_approval(clinic):
    physician, patient, patient_id = clinic
    spec = clinical.Workflow(name="form-review", trigger="responses.created", steps=[
        clinical.Step(id="approval", tool="review", approval=True),
        clinical.Step(id="notify", tool="notify", after=["approval"]),
    ])
    clinical.define_workflow(spec, physician)
    assignment = clinical.write_record(
        patient_id, "forms",
        clinical.Record(title="Check-in", fields=[{"id": "rating", "label": "Rating", "type": "rating", "required": True}]),
        physician,
    )
    response = clinical.Record(title="Check-in", reference=assignment["id"], answers={"rating": 11})
    with pytest.raises(HTTPException) as invalid:
        clinical.write_record(patient_id, "responses", response, patient)
    assert invalid.value.status_code == 422
    clinical.write_record(patient_id, "responses", response.model_copy(update={"answers": {"rating": 3}}), patient)
    clinical.execute_due()
    runs = payload(clinical.workflow_steps(physician))["steps"]
    waiting = next(row for row in runs if row["workflow"] == "form-review" and row["step"] == "approval")
    assert waiting["state"] == "approval"
    clinical.approve(waiting["run"], waiting["workflow"], waiting["version"], waiting["step"], physician)
    clinical.execute_due()
    clinical.execute_due()
    assert all(row["state"] == "done" for row in payload(clinical.workflow_steps(physician))["steps"])
    with pytest.raises(HTTPException) as denied:
        clinical.read_records(patient_id, "notes", patient)
    assert denied.value.status_code == 404


def test_imaging_reminder_only_when_access_window_expires(clinic, monkeypatch):
    physician, _, patient_id = clinic
    monkeypatch.setattr(clinical.time, "time", lambda: 1_000_000)
    with clinical.clinical_db() as db:
        _, clinic_id, _, _ = pilot.account(db, physician)
        clinical.emit(db, clinic_id, patient_id, "imaging.released", "opened-study")
        clinical.emit(db, clinic_id, patient_id, "imaging.released", "unopened-study")
        clinical.emit(db, clinic_id, patient_id, "imaging.viewed", "opened-study")
    clinical.execute_due()
    monkeypatch.setattr(clinical.time, "time", lambda: 1_000_000 + 3 * clinical.DAY)
    clinical.execute_due()
    clinical.execute_due()
    with clinical.clinical_db() as db:
        notifications = clinical.records(db, patient_id, "notifications")
    reminders = [row for row in notifications if row["data"]["title"].startswith("Reminder:")]
    assert [row["data"]["reference"] for row in reminders] == ["unopened-study"]


def test_notes_stay_private_until_explicit_share(clinic):
    physician, patient, patient_id = clinic
    key = clinical.write_record(
        patient_id, "notes", clinical.Record(title="Synthetic follow-up", text="Synthetic note."), physician
    )["id"]
    assert not payload(clinical.read_records(patient_id, "documents", patient))["records"]
    with pytest.raises(HTTPException):
        clinical.share_note(patient_id, key, patient)
    result = clinical.share_note(patient_id, key, physician)
    assert result["status"] == "shared"
    assert clinical.share_note(patient_id, key, physician) == {"id": result["id"], "status": "already-shared"}
    copies = payload(clinical.read_records(patient_id, "documents", patient))["records"]
    assert [row["data"]["text"] for row in copies] == ["Synthetic note."]
    assert len(payload(clinical.read_records(patient_id, "notifications", patient))["records"]) == 1
