import json

import pyotp
import pytest
from fastapi import HTTPException, Request

from custody import media_security, pilot


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CUSTODY_MEDIA_KEY", raising=False)
    monkeypatch.delenv("CUSTODY_CLAMSCAN", raising=False)


def request(session):
    return Request({"type": "http", "headers": [(b"authorization", b"Bearer " + session.encode())]})


def doctor(email, invitation=""):
    return pilot.Registration(email=email, password="synthetic-password", clinic="Demo Clinic",
                              name=email.split("@")[0], team_invitation=invitation,
                              board="Demo Board", license_number="DEMO-" + email.split("@")[0])


def register_verified(credentials):
    result = pilot.register(credentials)
    with pilot.database() as db:
        db.execute("UPDATE pilot_verification SET email_verified=1,board_verified=1 WHERE account=?", (result["id"],))
    return result


def signed_in(credentials):
    return request(json.loads(pilot.sign_in(credentials).body)["token"])


def test_team_invitation_needs_explicit_patient_access():
    owner = doctor("owner@example.test")
    register_verified(owner)
    owner_request = signed_in(owner)
    colleague_email = "colleague@example.test"
    invitation = json.loads(pilot.invite_colleague(
        pilot.InvitationRequest(email=colleague_email, name="Colleague"), owner_request
    ).body)["invitation"]
    colleague = doctor(colleague_email, invitation)
    colleague_id = register_verified(colleague)["id"]
    colleague_request = signed_in(colleague)
    patient = pilot.create_invitation(
        pilot.InvitationRequest(email="patient@example.test", name="Demo Patient"), owner_request
    )["id"]
    with pilot.database() as db:
        owner_id, _, _, _ = pilot.account(db, owner_request)
        db.execute("INSERT INTO pilot_documents VALUES (?,?,?,?,?,?,?,0)",
                   ("study", owner_id, patient, "Demo", "image/png",
                    media_security.encrypt_media(b"synthetic"), "checksum"))

    assert not json.loads(pilot.workspace(colleague_request).body)["patients"]
    with pytest.raises(HTTPException):
        pilot.assign_colleague(patient, colleague_id, colleague_request)
    assert pilot.assign_colleague(patient, colleague_id, owner_request).status_code == 204
    assert json.loads(pilot.workspace(colleague_request).body)["patients"][0]["id"] == patient
    pilot.open_chart(pilot.ChartLookup(record_id=patient, purpose="care-coordination"), owner_request)
    pilot.open_chart(pilot.ChartLookup(record_id=patient, purpose="follow-up"), colleague_request)
    with pytest.raises(HTTPException):
        pilot.view("study", colleague_request)
    assert pilot.release("study", owner_request).status_code == 204
    assert pilot.view("study", colleague_request).body == b"synthetic"
    assert pilot.remove_colleague(patient, colleague_id, owner_request).status_code == 204
    assert not json.loads(pilot.workspace(colleague_request).body)["patients"]
    with pytest.raises(HTTPException):
        pilot.view("study", colleague_request)


def test_enrolled_authenticator_requires_a_fresh_code(monkeypatch):
    now = 1_000_000
    monkeypatch.setattr(pilot.time, "time", lambda: now)
    credentials = doctor("mfa@example.test")
    register_verified(credentials)
    session = signed_in(credentials)
    secret = json.loads(pilot.begin_mfa(session).body)["secret"]
    authenticator = pyotp.TOTP(secret)
    first = authenticator.at(now)
    assert pilot.confirm_mfa(pilot.MfaCode(code=first), session) == {"enabled": True}
    assert pilot.sign_in(credentials).status_code == 401
    assert pilot.sign_in(credentials.model_copy(update={"otp": first})).status_code == 401
    now += 30
    fresh = credentials.model_copy(update={"otp": authenticator.at(now)})
    assert pilot.sign_in(fresh).status_code == 200
    assert pilot.sign_in(fresh).status_code == 401


def test_encryption_and_required_scan(monkeypatch):
    clear = b"synthetic-pixel-data"
    cipher = media_security.encrypt_media(clear)
    assert cipher.startswith(media_security.PREFIX)
    assert clear not in cipher
    assert media_security.decrypt_media(cipher) == clear
    assert media_security.decrypt_media(clear) == clear
    monkeypatch.setenv("CUSTODY_REQUIRE_SCAN", "1")
    with pytest.raises(media_security.ScannerUnavailable):
        media_security.scan_media(clear)


def test_scanner_reports_detection_and_cleans_up(monkeypatch):
    monkeypatch.setenv("CUSTODY_CLAMSCAN", "configured-clamscan")
    temporary = []

    def run(args, **kwargs):
        from pathlib import Path
        from types import SimpleNamespace

        path = Path(args[-1])
        assert path.read_bytes() == b"synthetic"
        temporary.append(path)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(media_security.subprocess, "run", run)
    with pytest.raises(media_security.MalwareDetected):
        media_security.scan_media(b"synthetic")
    assert temporary and not temporary[0].exists()


def test_fhir_sandbox_read_uses_clinic_scope(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace

    from custody import integrations

    credentials = doctor("source@example.test")
    register_verified(credentials)
    physician = signed_in(credentials)
    clinic = json.loads(pilot.workspace(physician).body)["clinic_code"]
    monkeypatch.setenv("CUSTODY_FHIR_BASE", "https://example.test/fhir")
    monkeypatch.setenv("CUSTODY_FHIR_TOKEN", "synthetic-credential")
    monkeypatch.setenv("CUSTODY_FHIR_CLINIC", clinic)
    source = {
        "resourceType": "Patient",
        "name": [{"text": "FHIR Demo"}],
        "telecom": [{"system": "email", "value": "fhir@example.test"}],
    }

    def fetch(outbound, timeout):
        assert outbound.full_url == "https://example.test/fhir/Patient/example-patient"
        assert outbound.headers["Authorization"] == "Bearer synthetic-credential"
        return BytesIO(json.dumps(source).encode())

    monkeypatch.setattr(integrations, "build_opener", lambda *args: SimpleNamespace(open=fetch))
    body = integrations.SourceRead(resource_id="example-patient")
    assert integrations.read_source_patient(body, physician).status_code == 201
    monkeypatch.setenv("CUSTODY_FHIR_CLINIC", "another-clinic")
    with pytest.raises(HTTPException) as disabled:
        integrations.read_source_patient(body, physician)
    assert disabled.value.status_code == 503


def test_physician_needs_email_and_review_before_authenticator(monkeypatch):
    credentials = doctor("onboarding@example.test")
    member = pilot.register(credentials)["id"]
    captured = {}
    monkeypatch.setattr(pilot, "send_verification_email", lambda email, code: captured.update({email: code}))
    approved_mail = []
    monkeypatch.setattr(pilot, "send_account_email", lambda *message: approved_mail.append(message))
    monkeypatch.setenv("CUSTODY_BOARD_REVIEW_TOKEN", "synthetic-reviewer")
    reviewer = request("synthetic-reviewer")
    with pytest.raises(HTTPException, match="Verify your email"):
        pilot.sign_in(credentials)
    with pytest.raises(HTTPException, match="Sign in"):
        pilot.begin_mfa(request("no-session"))
    with pytest.raises(HTTPException, match="No email-verified"):
        pilot.approve_board(member, pilot.BoardReview(reference="Demo evidence"), reviewer)
    assert pilot.request_email_verification(
        pilot.EmailVerificationRequest(email=credentials.email, password=credentials.password)
    ) == {"status": "sent"}
    proof = pilot.VerificationToken(token=captured[credentials.email])
    assert pilot.verify_email(proof) == {"role": "physician"}
    with pytest.raises(HTTPException, match="expired or already used"):
        pilot.verify_email(proof)
    with pytest.raises(HTTPException, match="awaiting review"):
        pilot.sign_in(credentials)
    with pytest.raises(HTTPException, match="reviewer access required"):
        pilot.approve_board(member, pilot.BoardReview(reference="Demo evidence"), request("unauthorized"))
    assert pilot.approve_board(member, pilot.BoardReview(reference="Demo evidence"), reviewer) == {
        "status": "approved", "email": "sent"
    }
    assert approved_mail[0][:2] == (credentials.email, "Your Opal physician account is approved")
    assert pilot.retry_board_email(member, reviewer) == {"email": "sent"}
    assert len(approved_mail) == 1
    assert "secret" in json.loads(pilot.begin_mfa(signed_in(credentials)).body)


def test_invitation_does_not_replace_patient_email_verification(monkeypatch):
    owner = doctor("invite-owner@example.test")
    register_verified(owner)
    patient = pilot.Credentials(email="new-patient@example.test", password="synthetic-password")
    invitation = pilot.create_invitation(
        pilot.InvitationRequest(email=patient.email, name="Synthetic Patient"), signed_in(owner)
    )
    pilot.activate(pilot.Enrollment(**patient.model_dump(), invitation=invitation["invitation"]))
    with pytest.raises(HTTPException, match="Verify your email"):
        pilot.sign_in(patient)
    captured = {}
    monkeypatch.setattr(pilot, "send_verification_email", lambda email, code: captured.update({email: code}))
    pilot.request_email_verification(pilot.EmailVerificationRequest(**patient.model_dump()))
    assert pilot.verify_email(pilot.VerificationToken(token=captured[patient.email])) == {"role": "patient"}
    assert pilot.sign_in(patient).status_code == 200
