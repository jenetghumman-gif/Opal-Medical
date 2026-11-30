"""Patient-rights, access-control and hardening behaviour of the pilot portal."""
import asyncio
import json

import pytest

pytest.importorskip("fastapi")
from fastapi import HTTPException, Request

from custody import clinical, demo, pilot, privacy


def payload(response):
    return json.loads(response.body)


def bearer(token):
    return Request({"type": "http", "headers": [(b"authorization", f"Bearer {token}".encode())]})


def signed_in(credentials):
    return bearer(payload(pilot.sign_in(credentials))["token"])


def verified_physician(email, name):
    credentials = pilot.Registration(
        email=email, password="synthetic-password", name=name, clinic="Demo Clinic",
        board="Demo Board", license_number="DEMO-" + email.split("@")[0],
    )
    member = pilot.register(credentials)["id"]
    with pilot.database() as db:
        db.execute("UPDATE pilot_verification SET email_verified=1,board_verified=1 WHERE account=?", (member,))
    return credentials, signed_in(credentials)


def activated_patient(physician, email, name):
    credentials = pilot.Credentials(email=email, password="synthetic-password")
    invitation = pilot.create_invitation(pilot.InvitationRequest(email=email, name=name), physician)
    pilot.activate(pilot.Enrollment(**credentials.model_dump(), invitation=invitation["invitation"]))
    with pilot.database() as db:
        db.execute("INSERT INTO pilot_verification(account,email_verified) VALUES (?,1)", (invitation["id"],))
    return invitation["id"], signed_in(credentials)


@pytest.fixture
def clinic(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CUSTODY_MEDIA_KEY", raising=False)
    _, physician = verified_physician("doctor@example.test", "Dr Example")
    patient_id, patient = activated_patient(physician, "patient@example.test", "Demo Patient")
    pilot.open_chart(pilot.ChartLookup(record_id=patient_id, purpose="follow-up"), physician)
    return physician, patient, patient_id


def test_repeated_wrong_passwords_lock_the_email(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path))
    now = [1_000_000]
    monkeypatch.setattr(pilot.time, "time", lambda: now[0])
    credentials, _ = verified_physician("locked@example.test", "Dr Locked")
    wrong = credentials.model_copy(update={"password": "not-the-password"})
    for _ in range(pilot.SIGN_IN_LIMIT):
        assert pilot.sign_in(wrong).status_code == 401
    assert pilot.sign_in(credentials).status_code == 429, "correct password is refused while locked"
    now[0] += pilot.SIGN_IN_LOCK_SECONDS + 1
    assert pilot.sign_in(credentials).status_code == 200


def test_unknown_email_is_throttled_like_a_real_one(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path))
    guess = pilot.Credentials(email="nobody@example.test", password="guessed-password")
    statuses = [pilot.sign_in(guess).status_code for _ in range(pilot.SIGN_IN_LIMIT + 1)]
    assert statuses == [401] * pilot.SIGN_IN_LIMIT + [429]


def test_closing_a_chart_ends_access_and_is_audited(clinic):
    physician, _, patient_id = clinic
    assert payload(pilot.workspace(physician))["chart"]["id"] == patient_id
    assert pilot.close_chart(physician).status_code == 204
    assert payload(pilot.workspace(physician))["chart"] is None
    with pytest.raises(HTTPException) as denied:
        clinical.read_records(patient_id, "notes", physician)
    assert denied.value.status_code == 403
    actions = [event["action"] for event in payload(pilot.workspace(physician))["events"]]
    assert actions[0] == "chart-closed"


def test_access_log_stays_with_the_clinic(clinic):
    physician, patient, _ = clinic
    assert payload(pilot.workspace(patient))["events"] == [], "patients do not see the access log"
    own = payload(pilot.workspace(physician))["events"]
    opened = next(e for e in own if e["action"] == "chart-opened:follow-up")
    assert opened["actor_name"] == "You" and opened["patient_name"] == "Demo Patient"
    assert all("actor" not in event for event in own), "internal account IDs are not exposed"
    with pilot.database() as db:
        logged = db.execute("SELECT COUNT(*) FROM pilot_audit WHERE action='chart-opened:follow-up'").fetchone()[0]
    assert logged == 1, "the opening is still recorded server-side"


def test_patient_cannot_read_another_patients_record(clinic):
    physician, _, patient_id = clinic
    _, other = activated_patient(physician, "other@example.test", "Other Patient")
    with pytest.raises(HTTPException) as denied:
        clinical.read_records(patient_id, "messages", other)
    assert denied.value.status_code == 404
    with pytest.raises(HTTPException):
        clinical.write_record(patient_id, "messages", clinical.Record(title="Hi"), other)


def test_physician_outside_care_team_cannot_open_chart(clinic):
    _, _, patient_id = clinic
    _, outsider = verified_physician("outsider@example.test", "Dr Outsider")
    with pytest.raises(HTTPException) as denied:
        pilot.open_chart(pilot.ChartLookup(record_id=patient_id, purpose="follow-up"), outsider)
    assert denied.value.status_code == 404


def test_patient_export_matches_portal_visibility(clinic):
    physician, patient, patient_id = clinic
    clinical.write_record(patient_id, "notes", clinical.Record(title="Private", text="Draft."), physician)
    shared = clinical.write_record(patient_id, "notes", clinical.Record(title="Shared", text="Visible."), physician)
    clinical.share_note(patient_id, shared["id"], physician)
    response = privacy.export_my_record(patient)
    assert "attachment" in response.headers["content-disposition"]
    export = json.loads(response.body)
    assert export["patient"]["email"] == "patient@example.test"
    assert "notes" not in export["records"] and "tasks" not in export["records"]
    assert [row["data"]["text"] for row in export["records"]["documents"]] == ["Visible."]
    assert [member["name"] for member in export["care_team"]] == ["Dr Example"]
    assert "access_history" not in export
    clinic_events = payload(pilot.workspace(physician))["events"]
    assert clinic_events[0]["action"] == "record-exported", "the download is logged for the clinic"
    with pytest.raises(HTTPException) as denied:
        privacy.export_my_record(physician)
    assert denied.value.status_code == 403


def test_care_team_lists_physicians_with_access(clinic):
    _, patient, _ = clinic
    team = payload(privacy.my_care_team(patient))["care_team"]
    assert team == [{"name": "Dr Example", "clinic": "Demo Clinic"}]


def asgi_get(app, path):
    messages = []
    requested = False

    async def receive():
        # Deliver the empty body once, then wait like an idle client: Starlette
        # listens for a disconnect while streaming and cancels this when done.
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "method": "GET", "path": path, "raw_path": path.encode(),
             "query_string": b"", "headers": [], "http_version": "1.1", "scheme": "http",
             "server": ("testserver", 80), "client": ("127.0.0.1", 1), "root_path": ""}
    asyncio.run(app(scope, receive, send))
    start = next(message for message in messages if message["type"] == "http.response.start")
    return start["status"], {name.decode(): value.decode() for name, value in start["headers"]}


def test_pages_send_hardening_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path))
    from custody.api import app

    status, headers = asgi_get(app, "/physician")
    assert status == 200
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert "script-src 'self'" in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "no-store", "route headers are preserved"


def test_workflow_tools_share_one_interface(clinic):
    assert all(isinstance(tool, clinical.WorkflowTool) for tool in clinical.WORKFLOW_TOOLS.values())
    physician, _, _ = clinic
    unknown = clinical.Workflow(name="bad", trigger="messages.created",
                                steps=[clinical.Step(id="x", tool="send-fax")])
    with pytest.raises(HTTPException) as rejected:
        clinical.define_workflow(unknown, physician)
    assert rejected.value.status_code == 422


def test_new_workflow_tool_needs_no_worker_change(clinic, monkeypatch):
    physician, _, patient_id = clinic
    calls = []

    class Recorder(clinical.WorkflowTool):
        name = "record-call"

        def run(self, context):
            calls.append((context.patient, context.step["id"]))
            return "done"

    monkeypatch.setitem(clinical.WORKFLOW_TOOLS, "record-call", Recorder())
    clinical.define_workflow(clinical.Workflow(name="custom", trigger="messages.created", steps=[
        clinical.Step(id="custom-step", tool="record-call"),
    ]), physician)
    clinical.write_record(patient_id, "messages", clinical.Record(title="Hello", text="Hi"), physician)
    clinical.execute_due()
    assert calls == [(patient_id, "custom-step")]


def test_demo_clinic_supports_the_documented_walkthrough(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path / ".custody-demo"))
    monkeypatch.setenv("CUSTODY_PORTFOLIO_DEMO", "1")
    monkeypatch.delenv("CUSTODY_MEDIA_KEY", raising=False)
    accounts = payload(demo.example_accounts())
    physician = signed_in(pilot.Credentials(**accounts["physician"]))
    chart = accounts["chart"]
    with pytest.raises(HTTPException) as ambiguous:
        pilot.open_chart(pilot.ChartLookup(record_id="", name=chart["name"], purpose="follow-up",
                                           birth_date=None), physician)
    assert ambiguous.value.status_code == 422, "a name alone is never enough"
    opened = pilot.open_chart(pilot.ChartLookup(name=chart["name"], birth_date=chart["birth_date"],
                                                purpose="follow-up"), physician)
    assert opened["id"] == chart["record_id"]
    roster = payload(pilot.workspace(physician))["patients"]
    jordans = sorted(row["birth_date"] for row in roster if row["name"] == "Jordan Ellis")
    assert jordans == ["1988-04-12", "1995-09-27"]
    assert any(not row["activated"] for row in roster), "one patient is still only invited"
    schedule = payload(clinical.physician_schedule(physician))["appointments"]
    assert len({visit["patient_name"] for visit in schedule}) >= 4
    assert {"scheduled", "held", "completed", "cancelled"} <= {visit["state"] for visit in schedule}
    patient = signed_in(pilot.Credentials(**accounts["patient"]))
    workspace = payload(pilot.workspace(patient))
    titles = [row["title"] for row in workspace["documents"]]
    assert "Radiology report · CT chest (synthetic PDF)" in titles
    assert not any("follow-up series" in title for title in titles), "drafts stay hidden from the patient"
    assert workspace["events"] == []
    clinic_events = payload(pilot.workspace(physician))["events"]
    assert {"study-opened", "notes.shared", "access-denied"} <= {event["action"] for event in clinic_events}
    pending = payload(clinical.pending_requests(physician))["requests"]
    assert {row["patient_name"] for row in pending} == {"Priya Nair", "Elena Rossi"}
    timestamps = [event["timestamp"] for event in clinic_events]
    assert timestamps == sorted(timestamps, reverse=True), "timeline is newest first"
    shared = payload(clinical.read_records(chart["record_id"], "documents", patient))["records"]
    assert any(row["data"]["title"].startswith("CT chest") for row in shared)
    patients = len(roster)
    demo.provision()  # idempotent
    assert len(payload(pilot.workspace(physician))["patients"]) == patients


PNG_SIGNATURE = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])


def test_demo_media_are_valid_files():
    for image in (demo.phantom(), demo.chest_xray(), demo.knee_xray(), demo.echo_still()):
        assert image.startswith(PNG_SIGNATURE)
    report = demo.pdf_report(demo.CT_REPORT)
    assert report.startswith(b"%PDF-") and report.rstrip().endswith(b"%%EOF")
    offset = int(report.rsplit(b"startxref", 1)[1].split()[0])
    assert report[offset:offset + 4] == b"xref", "cross-reference offset points at the table"


def test_schedule_only_covers_own_patients(clinic):
    physician, _, patient_id = clinic
    start = "2030-01-01T15:00:00+00:00"
    clinical.write_record(patient_id, "appointments",
                          clinical.Record(title="Visit", starts=start, state="scheduled"), physician)
    assert [v["title"] for v in payload(clinical.physician_schedule(physician))["appointments"]] == ["Visit"]
    _, outsider = verified_physician("other-doctor@example.test", "Dr Other")
    assert payload(clinical.physician_schedule(outsider))["appointments"] == []
    _, patient = clinic[0], clinic[1]
    with pytest.raises(HTTPException) as denied:
        clinical.physician_schedule(patient)
    assert denied.value.status_code == 403


def test_patient_requests_and_physician_books_an_appointment(clinic):
    physician, patient, patient_id = clinic
    request_body = clinical.Record(title="Persistent headache", text="Two weeks.",
                                   answers={"visit_type": "video", "availability": "Tuesday afternoons"})
    with pytest.raises(HTTPException):
        clinical.write_record(patient_id, "requests", request_body, physician)
    with pytest.raises(HTTPException) as invalid:
        clinical.write_record(patient_id, "requests",
                              request_body.model_copy(update={"answers": {"visit_type": "carrier-pigeon"}}), patient)
    assert invalid.value.status_code == 422
    request_id = clinical.write_record(patient_id, "requests", request_body, patient)["id"]
    inbox = payload(clinical.pending_requests(physician))["requests"]
    assert [(row["reason"], row["visit_type"]) for row in inbox] == [("Persistent headache", "Video visit")]
    with pytest.raises(HTTPException):
        clinical.respond_to_request(patient_id, request_id, clinical.RequestDecision(decision="book"), patient)
    decision = clinical.RequestDecision(decision="book", starts="2030-03-05T15:00:00Z", message="See you then.")
    assert clinical.respond_to_request(patient_id, request_id, decision, physician) == {"state": "booked"}
    with pytest.raises(HTTPException) as again:
        clinical.respond_to_request(patient_id, request_id, decision, physician)
    assert again.value.status_code == 409
    appointments = payload(clinical.read_records(patient_id, "appointments", patient))["records"]
    assert [(row["data"]["title"], row["data"]["state"]) for row in appointments] == [("Persistent headache", "scheduled")]
    mine = payload(clinical.read_records(patient_id, "requests", patient))["records"][0]["data"]
    assert mine["state"] == "booked" and mine["reply"] == "See you then."
    assert payload(clinical.pending_requests(physician))["requests"] == []
    notices = payload(clinical.read_records(patient_id, "notifications", patient))["records"]
    assert any("booked" in row["data"]["title"] for row in notices)
