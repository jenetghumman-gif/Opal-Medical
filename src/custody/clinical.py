"""Patient-scoped records and durable event-driven clinic work."""
import json
import sqlite3
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .pilot import PRIVATE, account, audit, database, require_chart_access, token

router = APIRouter(prefix="/pilot")
KINDS = {"appointments", "notes", "forms", "messages", "tasks", "documents",
         "responses", "notifications", "profile", "requests"}
PATIENT_WRITES = {"messages", "responses", "profile", "requests"}
VISIT_TYPES = {"in-person": "In person", "video": "Video visit", "phone": "Phone call"}
PHYSICIAN_ONLY = {"notes", "tasks"}
DAY = 86400


def standard_workflows():
    form = [{"id": "comments", "type": "text", "label": "Information for your care team", "required": True}]
    for event in ("created", "rescheduled"):
        yield Workflow(name="appointment-" + event, trigger="appointments." + event, steps=[
            Step(id="confirmation", tool="notify",
                 text="Your appointment has been " + ("booked." if event == "created" else "rescheduled.")),
            Step(id="intake", tool="assign-form", anchor="appointment", delay=-7 * DAY,
                 text="Pre-visit intake", fields=form),
            Step(id="check-intake", tool="review", anchor="appointment", delay=-2 * DAY,
                 condition="intake-outstanding", text="Check outstanding appointment intake."),
            Step(id="reminder", tool="notify", anchor="appointment", delay=-DAY,
                 text="Reminder: you have an appointment tomorrow."),
        ])
    yield Workflow(name="appointment-follow-up", trigger="appointments.completed", steps=[
        Step(id="follow-up", tool="assign-form", delay=7 * DAY, text="Post-visit follow-up", fields=form),
    ])
    yield Workflow(name="questionnaire-review", trigger="responses.created", steps=[
        Step(id="summary", tool="draft-summary", text="Review questionnaire summary"),
    ])
    yield Workflow(name="message-notification", trigger="messages.created", steps=[
        Step(id="notify", tool="notify", text="A new message is available in your care workspace."),
    ])
    yield Workflow(name="imaging-notification", trigger="imaging.released", steps=[
        Step(id="notify", tool="notify", text="A study or report is available in your patient portal."),
        Step(id="wait-for-open", tool="wait-for-view", after=["notify"], delay=3 * DAY),
        Step(id="remind", tool="notify", after=["wait-for-open"], condition="dependency-timed-out",
             text="Reminder: your study or report is available in the patient portal."),
    ])


@contextmanager
def clinical_db():
    with database() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS clinical_records (
            id TEXT PRIMARY KEY, patient TEXT NOT NULL, kind TEXT NOT NULL,
            actor TEXT NOT NULL, data TEXT NOT NULL, updated INTEGER NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS clinic_workflows (
            clinic TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
            definition TEXT NOT NULL, PRIMARY KEY(clinic, name, version)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS clinic_outbox (
            id TEXT PRIMARY KEY, clinic TEXT NOT NULL, patient TEXT NOT NULL,
            event TEXT NOT NULL, resource TEXT NOT NULL, created INTEGER NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS clinic_steps (
            event TEXT NOT NULL, workflow TEXT NOT NULL, version INTEGER NOT NULL,
            step TEXT NOT NULL, state TEXT NOT NULL, due INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(event, workflow, version, step)
        )""")
        yield db


def access(db, request, patient):
    member, clinic, role, _ = account(db, request)
    allowed = member == patient if role == "patient" else db.execute(
        "SELECT 1 FROM pilot_care WHERE physician=? AND patient=?", (member, patient)
    ).fetchone()
    if not allowed:
        raise HTTPException(404, "Patient record not found.")
    if role == "physician":
        require_chart_access(db, request, patient)
    return member, clinic, role


def emit(db, clinic, patient, event, resource, starts=""):
    key = token()
    now = int(time.time())
    db.execute("INSERT INTO clinic_outbox VALUES (?,?,?,?,?,?)", (key, clinic, patient, event, resource, now))
    if event == "imaging.withdrawn":
        db.execute(
            """UPDATE clinic_steps SET state='skipped' WHERE state IN ('queued','approved','approval')
               AND event IN (SELECT id FROM clinic_outbox WHERE clinic=? AND patient=?
                             AND resource=? AND event='imaging.released')""", (clinic, patient, resource)
        )
    db.executemany(
        "INSERT OR IGNORE INTO clinic_workflows VALUES (?,?,1,?)",
        [(clinic, spec.name, spec.model_dump_json()) for spec in standard_workflows()],
    )
    definitions = db.execute(
        """SELECT d.name,d.version,d.definition FROM clinic_workflows d
           WHERE d.clinic=? AND d.version=(SELECT MAX(v.version) FROM clinic_workflows v
                                          WHERE v.clinic=d.clinic AND v.name=d.name)""", (clinic,)
    )
    for name, version, definition in definitions:
        spec = json.loads(definition)
        if spec["trigger"] != event:
            continue
        db.executemany(
            "INSERT INTO clinic_steps VALUES (?,?,?,?,?,?,0,'')",
            [
                (key, name, version, step["id"], "queued",
                 (int(datetime.fromisoformat(starts).timestamp())
                  if starts and step.get("anchor") == "appointment" else now) + step["delay"])
                for step in spec["steps"]
            ],
        )
    return key


def save(db, patient, kind, actor, data, key=None):
    key = key or token()
    db.execute(
        """INSERT INTO clinical_records VALUES (?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated=excluded.updated""",
        (key, patient, kind, actor, json.dumps(data), int(time.time())),
    )
    return key


def records(db, patient, kind):
    return [
        {"id": key, "actor": actor, "data": json.loads(data), "updated": updated}
        for key, actor, data, updated in db.execute(
            """SELECT id,actor,data,updated FROM clinical_records
               WHERE patient=? AND kind=? ORDER BY updated DESC,rowid DESC LIMIT 100""", (patient, kind)
        )
    ]


class Record(BaseModel):
    title: str = Field(min_length=1, max_length=150, pattern=r"\S")
    text: str = Field(default="", max_length=12000)
    starts: str = Field(default="", max_length=40)
    state: str = Field(default="", max_length=40)
    reference: str = Field(default="", max_length=100)
    fields: list[dict] = Field(default_factory=list, max_length=40)
    answers: dict = Field(default_factory=dict)


def form_schema(fields):
    names = set()
    for field in fields:
        key = field.get("id")
        if not isinstance(key, str) or not key or key in names or not isinstance(field.get("label"), str) or not field["label"]:
            raise HTTPException(422, "Each question needs a unique ID and a label.")
        if field.get("type") not in ("text", "number", "choice", "checkbox", "rating", "consent"):
            raise HTTPException(422, "Unsupported questionnaire field type.")
        if field["type"] == "choice" and (
            not isinstance(field.get("options"), list) or not field["options"]
            or not all(isinstance(option, str) for option in field["options"])
        ):
            raise HTTPException(422, "Choice questions need text options.")
        condition = field.get("when")
        if condition is not None and (
            not isinstance(condition, dict) or not isinstance(condition.get("field"), str)
            or condition["field"] not in names or "equals" not in condition
        ):
            raise HTTPException(422, "A conditional question must reference an earlier question.")
        names.add(key)


def validate_answers(fields, answers):
    result = {}
    for field in fields:
        condition = field.get("when")
        if condition and result.get(condition["field"]) != condition["equals"]:
            continue
        key = field["id"]
        value = answers.get(key)
        if value is None or value == "":
            if field.get("required"):
                raise HTTPException(422, "Answer the required question: " + str(field["label"]))
            continue
        kind = field["type"]
        valid = (
            (kind == "text" and isinstance(value, str) and len(value) <= 4000)
            or (kind == "number" and type(value) in (int, float))
            or (kind == "rating" and type(value) is int and 0 <= value <= 10)
            or (kind == "choice" and value in field["options"])
            or (kind in {"checkbox", "consent"} and type(value) is bool)
        )
        if not valid or (kind == "consent" and field.get("required") and value is not True):
            raise HTTPException(422, "Invalid answer for " + str(field["label"]))
        result[key] = value
    if set(answers) - {field["id"] for field in fields}:
        raise HTTPException(422, "Unknown question in response.")
    return result


@router.get("/care")
def care(request: Request):
    with clinical_db() as db:
        member, _, role, _ = account(db, request)
    return JSONResponse({"member": member, "role": role}, headers=PRIVATE)


@router.get("/care/{patient}/{kind}")
def read_records(patient: str, kind: str, request: Request):
    with clinical_db() as db:
        _, _, role = access(db, request, patient)
        if kind not in KINDS or (role == "patient" and kind in PHYSICIAN_ONLY):
            raise HTTPException(404, "Module not found.")
        return JSONResponse({"records": records(db, patient, kind)}, headers=PRIVATE)


@router.post("/care/{patient}/{kind}", status_code=201)
def write_record(patient: str, kind: str, body: Record, request: Request):
    with clinical_db() as db:
        member, clinic, role = access(db, request, patient)
        if kind not in KINDS or kind == "notifications" or (role == "patient" and kind not in PATIENT_WRITES):
            raise HTTPException(403, "This account cannot change that module.")
        data = body.model_dump()
        key = None
        event = kind + ".created"
        if kind == "forms":
            form_schema(body.fields)
        if kind == "appointments":
            try:
                start = datetime.fromisoformat(body.starts)
                if start.tzinfo is None:
                    raise ValueError
            except ValueError as error:
                raise HTTPException(422, "Enter an appointment time with its time zone.") from error
            if body.state not in {"held", "scheduled", "cancelled", "completed"}:
                raise HTTPException(422, "Choose a valid appointment status.")
            if body.reference:
                key = body.reference
                if not db.execute(
                    "SELECT 1 FROM clinical_records WHERE id=? AND patient=? AND kind='appointments'",
                    (key, patient),
                ).fetchone():
                    raise HTTPException(404, "Appointment not found.")
                cancel_reminders(db, patient, key)
                event = "appointments." + (body.state if body.state != "scheduled" else "rescheduled")
            elif body.state == "held":
                event = "appointments.held"
            elif body.state != "scheduled":
                raise HTTPException(422, "New appointments must be held or scheduled.")
        if kind == "responses":
            if role != "patient":
                raise HTTPException(403, "The patient must submit their own answers.")
            row = db.execute(
                "SELECT data FROM clinical_records WHERE id=? AND patient=? AND kind='forms'",
                (body.reference, patient),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Questionnaire not found.")
            data["answers"] = validate_answers(json.loads(row[0])["fields"], body.answers)
            data["text"] = ""
        if kind == "requests":
            if role != "patient":
                raise HTTPException(403, "Appointment requests come from the patient.")
            data = appointment_request(body)
        key = save(db, patient, kind, member, data, key)
        audit(db, clinic, member, patient, key, event)
        emit(db, clinic, patient, event, key, body.starts if kind == "appointments" else "")
        return {"id": key}


def appointment_request(body):
    visit_type = body.answers.get("visit_type")
    availability = body.answers.get("availability", "")
    if visit_type not in VISIT_TYPES:
        raise HTTPException(422, "Choose in person, video or phone.")
    if not isinstance(availability, str) or len(availability) > 200:
        raise HTTPException(422, "Describe your availability in 200 characters or fewer.")
    if set(body.answers) - {"visit_type", "availability"}:
        raise HTTPException(422, "Unknown field in appointment request.")
    return {"title": body.title.strip(), "text": body.text.strip(), "state": "pending",
            "answers": {"visit_type": visit_type, "availability": availability.strip()}}


class RequestDecision(BaseModel):
    decision: str = Field(pattern=r"^(book|decline)$")
    starts: str = Field(default="", max_length=40)
    title: str = Field(default="", max_length=150)
    message: str = Field(default="", max_length=1000)


@router.post("/care/{patient}/requests/{request_id}/respond")
def respond_to_request(patient: str, request_id: str, body: RequestDecision, request: Request):
    """Book or decline a patient's appointment request. Booking creates a real appointment."""
    with clinical_db() as db:
        member, clinic, role = access(db, request, patient)
        if role != "physician":
            raise HTTPException(403, "A physician must respond to the request.")
        row = db.execute(
            "SELECT data FROM clinical_records WHERE id=? AND patient=? AND kind='requests'", (request_id, patient)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Appointment request not found.")
        data = json.loads(row[0])
        if data.get("state") != "pending":
            raise HTTPException(409, "This request has already been answered.")
        if body.decision == "book":
            try:
                start = datetime.fromisoformat(body.starts.replace("Z", "+00:00"))
                if start.tzinfo is None:
                    raise ValueError
            except ValueError as error:
                raise HTTPException(422, "Choose a date and time for the appointment.") from error
            title = body.title.strip() or data["title"]
            appointment = save(db, patient, "appointments", member,
                               {"title": title, "state": "scheduled", "starts": start.isoformat()})
            audit(db, clinic, member, patient, appointment, "appointments.created")
            emit(db, clinic, patient, "appointments.created", appointment, start.isoformat())
            data.update(state="booked", reference=appointment, starts=start.isoformat())
            notice = "Your appointment request was booked: " + title + "."
        else:
            data["state"] = "declined"
            notice = "Your clinic replied to your appointment request."
        data["reply"] = body.message.strip()
        save(db, patient, "requests", patient, data, request_id)
        save(db, patient, "notifications", "workflow", {"title": notice, "reference": request_id})
        audit(db, clinic, member, patient, request_id, "requests." + ("booked" if body.decision == "book" else "declined"))
    return {"state": data["state"]}


@router.get("/appointment-requests")
def pending_requests(request: Request):
    """Pending requests across the physician's care list, oldest first, like a booking inbox."""
    with clinical_db() as db:
        principal = account(db, request, "physician")
        rows = db.execute(
            """SELECT r.id,r.patient,a.name,r.data,r.updated FROM clinical_records r
               JOIN pilot_care c ON c.patient=r.patient AND c.physician=?
               JOIN pilot_accounts a ON a.id=r.patient
               WHERE r.kind='requests' AND json_extract(r.data,'$.state')='pending'
               ORDER BY r.updated, r.rowid""",
            (principal.id,),
        ).fetchall()
    items = []
    for key, patient, name, text, updated in rows:
        data = json.loads(text)
        items.append({"id": key, "patient": patient, "patient_name": name, "reason": data["title"],
                      "details": data.get("text", ""), "visit_type": VISIT_TYPES[data["answers"]["visit_type"]],
                      "availability": data["answers"].get("availability", ""), "requested": updated})
    return JSONResponse({"requests": items}, headers=PRIVATE)


class Step(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    tool: str
    after: list[str] = Field(default_factory=list, max_length=20)
    delay: int = Field(default=0, ge=-2678400, le=2678400)
    anchor: str = Field(default="event", pattern=r"^(event|appointment)$")
    approval: bool = False
    text: str = Field(default="", max_length=1000)
    condition: str = Field(default="", pattern=r"^(|intake-outstanding|dependency-timed-out|[a-z]+\.[a-z-]+)$")
    fields: list[dict] = Field(default_factory=list, max_length=40)


class Workflow(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,60}$")
    trigger: str = Field(pattern=r"^[a-z]+\.[a-z-]+$")
    steps: list[Step] = Field(min_length=1, max_length=30)


@router.post("/workflow-definitions", status_code=201)
def define_workflow(body: Workflow, request: Request):
    steps = {step.id: set(step.after) for step in body.steps}
    if len(steps) != len(body.steps) or any(step.tool not in TOOLS for step in body.steps):
        raise HTTPException(422, "Use unique step IDs and supported tools.")
    for step in body.steps:
        if step.tool == "assign-form":
            form_schema(step.fields)
        if step.anchor == "appointment" and not body.trigger.startswith("appointments."):
            raise HTTPException(422, "Appointment timing requires an appointment trigger.")
    pending = steps.copy()
    while pending:
        ready = {key for key, dependencies in pending.items() if not dependencies}
        if not ready:
            raise HTTPException(422, "Workflow dependencies must form an acyclic graph of known steps.")
        pending = {key: deps - ready for key, deps in pending.items() if key not in ready}
    with clinical_db() as db:
        _, clinic, _, _ = account(db, request, "physician")
        version = db.execute(
            "SELECT COALESCE(MAX(version),0)+1 FROM clinic_workflows WHERE clinic=? AND name=?",
            (clinic, body.name),
        ).fetchone()[0]
        db.execute("INSERT INTO clinic_workflows VALUES (?,?,?,?)", (clinic, body.name, version, body.model_dump_json()))
    return {"name": body.name, "version": version}


def cancel_reminders(db, patient, resource):
    db.execute(
        """UPDATE clinic_steps SET state='skipped' WHERE state IN ('queued','approval','approved')
           AND event IN (SELECT id FROM clinic_outbox WHERE patient=? AND resource=?
                         AND event IN ('appointments.created','appointments.rescheduled'))""",
        (patient, resource),
    )


def intake_outstanding(db, patient, appointment):
    assignments = {
        row["id"] for row in records(db, patient, "forms") if row["data"].get("reference") == appointment
    }
    submitted = {row["data"].get("reference") for row in records(db, patient, "responses")}
    return bool(assignments - submitted)


@dataclass(frozen=True)
class StepContext:
    """Everything a workflow tool may read or write for one due step."""

    db: sqlite3.Connection
    clinic: str
    patient: str
    event: str
    created: int
    resource: str
    step: dict

    def save(self, kind, data):
        return save(self.db, self.patient, kind, "workflow", data)


class WorkflowTool(ABC):
    """One action a workflow step can take.

    The worker only knows this interface. Adding a tool means adding a subclass
    and registering it, without editing the worker loop (open/closed principle).
    """

    name: str

    @abstractmethod
    def run(self, context: StepContext) -> str:
        """Perform the step and return its next state."""


class PortalRecordTool(WorkflowTool):
    """Create a patient-scoped portal record such as a notification, task or form."""

    def __init__(self, name, kind):
        self.name = name
        self.kind = kind

    def run(self, context):
        step = context.step
        context.save(self.kind, {"title": step["text"] or self.name, "reference": context.resource,
                                 "fields": step["fields"]})
        return "done"


class CancelRemindersTool(WorkflowTool):
    name = "cancel-reminders"

    def run(self, context):
        cancel_reminders(context.db, context.patient, context.resource)
        return "done"


class DraftSummaryTool(WorkflowTool):
    """Deterministic, model-free summary of questionnaire answers for physician review."""

    name = "draft-summary"

    def run(self, context):
        row = context.db.execute(
            "SELECT data FROM clinical_records WHERE id=? AND patient=? AND kind='responses'",
            (context.resource, context.patient),
        ).fetchone()
        if row is None:
            raise ValueError("Questionnaire response required")
        answers = json.loads(row[0])["answers"]
        context.save("tasks", {
            "title": context.step["text"] or "Review draft questionnaire summary",
            "text": "\n".join(f"{key}: {value}" for key, value in answers.items()),
            "reference": context.resource,
        })
        return "done"


class WaitForViewTool(WorkflowTool):
    """Finish as ``done`` if the patient opened the study within the delay, else ``timed-out``."""

    name = "wait-for-view"

    def run(self, context):
        viewed = context.db.execute(
            """SELECT 1 FROM clinic_outbox WHERE clinic=? AND patient=? AND resource=?
               AND event IN ('imaging.viewed','imaging.downloaded')
               AND rowid>(SELECT rowid FROM clinic_outbox WHERE id=?)
               AND created<=? LIMIT 1""",
            (context.clinic, context.patient, context.resource, context.event,
             context.created + context.step["delay"]),
        ).fetchone()
        return "done" if viewed else "timed-out"


WORKFLOW_TOOLS: dict[str, WorkflowTool] = {tool.name: tool for tool in (
    PortalRecordTool("notify", "notifications"),
    PortalRecordTool("review", "tasks"),
    PortalRecordTool("assign-form", "forms"),
    CancelRemindersTool(),
    DraftSummaryTool(),
    WaitForViewTool(),
)}
TOOLS = WORKFLOW_TOOLS.keys()


def execute_due(limit=30):
    now = int(time.time())
    with clinical_db() as db:
        rows = db.execute(
            """SELECT s.event,s.workflow,s.version,s.step,s.state,s.attempts,
                      e.patient,e.event,e.resource,w.definition,e.created,e.clinic
               FROM clinic_steps s JOIN clinic_outbox e ON s.event=e.id
               JOIN clinic_workflows w ON w.clinic=e.clinic AND w.name=s.workflow AND w.version=s.version
               WHERE s.state IN ('queued','approved') AND s.due<=? ORDER BY s.due,s.rowid""", (now,)
        ).fetchall()
        processed = 0
        for event, name, version, step_id, state, attempts, patient, trigger, resource, definition, created, clinic in rows:
            if processed >= limit:
                break
            step = next(item for item in json.loads(definition)["steps"] if item["id"] == step_id)
            identity = (event, name, version, step_id)
            dependencies = dict(db.execute("SELECT step,state FROM clinic_steps WHERE event=? AND workflow=? AND version=?", identity[:3]))
            required = [dependencies[key] for key in step["after"]]
            if any(value == "dead-letter" for value in required):
                db.execute("UPDATE clinic_steps SET state='dead-letter',error='Dependency failed' WHERE event=? AND workflow=? AND version=? AND step=?", identity)
                processed += 1
                continue
            if any(value not in {"done", "skipped", "timed-out"} for value in required):
                continue
            processed += 1
            still_active = db.execute(
                "SELECT state FROM clinic_steps WHERE event=? AND workflow=? AND version=? AND step=?", identity
            ).fetchone()[0] in {"queued", "approved"}
            if not still_active:
                continue
            condition = step["condition"]
            if ((condition == "intake-outstanding" and not intake_outstanding(db, patient, resource))
                    or (condition == "dependency-timed-out" and "timed-out" not in required)
                    or (condition and condition not in {"intake-outstanding", "dependency-timed-out", trigger})):
                db.execute("UPDATE clinic_steps SET state='skipped' WHERE event=? AND workflow=? AND version=? AND step=?", identity)
                continue
            if step["approval"] and state != "approved":
                db.execute("UPDATE clinic_steps SET state='approval' WHERE event=? AND workflow=? AND version=? AND step=?", identity)
                continue
            db.execute("SAVEPOINT run_step")
            try:
                context = StepContext(db, clinic, patient, event, created, resource, step)
                next_state = WORKFLOW_TOOLS[step["tool"]].run(context)
                db.execute("UPDATE clinic_steps SET state=?,error='' WHERE event=? AND workflow=? AND version=? AND step=?", (next_state, *identity))
            except (sqlite3.Error, KeyError, TypeError, ValueError) as error:
                db.execute("ROLLBACK TO run_step")
                attempts += 1
                db.execute(
                    """UPDATE clinic_steps SET state=?,due=?,attempts=?,error=?
                       WHERE event=? AND workflow=? AND version=? AND step=?""",
                    ("dead-letter" if attempts >= 3 else state, now + 2**attempts, attempts,
                     type(error).__name__, *identity),
                )
            finally:
                db.execute("RELEASE run_step")
    return processed


@router.get("/workflow-steps")
def workflow_steps(request: Request):
    with clinical_db() as db:
        _, clinic, _, _ = account(db, request, "physician")
        rows = db.execute(
            """SELECT s.event,s.workflow,s.version,s.step,s.state,s.due,s.attempts,s.error,e.event
               FROM clinic_steps s JOIN clinic_outbox e ON e.id=s.event
               WHERE e.clinic=? ORDER BY s.rowid DESC LIMIT 100""", (clinic,)
        )
        keys = ("run", "workflow", "version", "step", "state", "due", "attempts", "error", "trigger")
        return JSONResponse({"steps": [dict(zip(keys, row)) for row in rows]}, headers=PRIVATE)


@router.get("/schedule")
def physician_schedule(request: Request):
    """Appointments across the physician's own care list: a day sheet, not chart content.

    Only title, time and status are returned; notes and results still need an open chart.
    """
    with clinical_db() as db:
        principal = account(db, request, "physician")
        rows = db.execute(
            """SELECT r.id,r.patient,a.name,r.data FROM clinical_records r
               JOIN pilot_care c ON c.patient=r.patient AND c.physician=?
               JOIN pilot_accounts a ON a.id=r.patient
               WHERE r.kind='appointments'""",
            (principal.id,),
        ).fetchall()
    visits = []
    for key, patient, name, text in rows:
        data = json.loads(text)
        visits.append({"id": key, "patient": patient, "patient_name": name, "title": data.get("title", ""),
                       "starts": data.get("starts", ""), "state": data.get("state", "")})
    visits.sort(key=lambda visit: visit["starts"])
    return JSONResponse({"appointments": visits}, headers=PRIVATE)


@router.get("/clinic-metrics")
def clinic_metrics(request: Request):
    with clinical_db() as db:
        member, clinic, _, _ = account(db, request, "physician")
        rows = db.execute(
            """SELECT r.id,r.kind,r.data FROM clinical_records r JOIN pilot_care c ON c.patient=r.patient
               WHERE c.physician=?""", (member,)
        )
        upcoming = 0
        assigned = set()
        completed = set()
        tasks = 0
        messages = 0
        requests = 0
        for key, kind, text in rows:
            data = json.loads(text)
            if kind == "appointments" and data.get("state") == "scheduled":
                upcoming += datetime.fromisoformat(data["starts"]).timestamp() >= time.time()
            if kind == "responses":
                completed.add(data.get("reference"))
            if kind == "forms":
                assigned.add(key)
            if kind == "tasks":
                tasks += data.get("state") != "done"
            if kind == "messages":
                messages += 1
            if kind == "requests":
                requests += data.get("state") == "pending"
        states = dict(db.execute(
            """SELECT s.state,COUNT(*) FROM clinic_steps s JOIN clinic_outbox e ON e.id=s.event
               WHERE e.clinic=? GROUP BY s.state""", (clinic,)
        ))
        return JSONResponse({"upcoming": upcoming, "assigned": len(assigned), "completed": len(completed & assigned),
                             "tasks": tasks, "messages": messages, "requests": requests, "workflow_states": states}, headers=PRIVATE)


@router.post("/care/{patient}/tasks/{task}/complete")
def complete_task(patient: str, task: str, request: Request):
    with clinical_db() as db:
        member, clinic, role = access(db, request, patient)
        if role != "physician":
            raise HTTPException(403, "A physician must complete this task.")
        row = db.execute(
            "SELECT data FROM clinical_records WHERE id=? AND patient=? AND kind='tasks'", (task, patient)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Task not found.")
        data = json.loads(row[0])
        if data.get("state") != "done":
            data["state"] = "done"
            save(db, patient, "tasks", member, data, task)
            audit(db, clinic, member, patient, task, "tasks.completed")
            emit(db, clinic, patient, "tasks.completed", task)
    return {"state": "done"}


@router.post("/care/{patient}/notes/{note}/share")
def share_note(patient: str, note: str, request: Request):
    with clinical_db() as db:
        member, clinic, role = access(db, request, patient)
        if role != "physician":
            raise HTTPException(403, "A physician must share the note.")
        row = db.execute(
            "SELECT data FROM clinical_records WHERE id=? AND patient=? AND kind='notes' AND actor=?",
            (note, patient, member),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Your note was not found.")
        existing = db.execute(
            """SELECT id FROM clinical_records WHERE patient=? AND kind='documents'
               AND json_extract(data,'$.reference')=?""", (patient, note)
        ).fetchone()
        if existing:
            return {"id": existing[0], "status": "already-shared"}
        source = json.loads(row[0])
        document = save(db, patient, "documents", member, {
            "title": source["title"], "text": source["text"], "reference": note,
        })
        save(db, patient, "notifications", "workflow", {
            "title": "A medical note is available in Reports and referrals.",
            "reference": document,
        })
        audit(db, clinic, member, patient, document, "notes.shared")
        emit(db, clinic, patient, "notes.shared", document)
    return {"id": document, "status": "shared"}


@router.post("/workflow-steps/{event}/{name}/{version}/{step}/approve", status_code=204)
def approve(event: str, name: str, version: int, step: str, request: Request):
    with clinical_db() as db:
        _, clinic, _, _ = account(db, request, "physician")
        changed = db.execute(
            """UPDATE clinic_steps SET state='approved' WHERE event=? AND workflow=? AND version=?
               AND step=? AND state='approval' AND event IN (SELECT id FROM clinic_outbox WHERE clinic=?)""",
            (event, name, version, step, clinic),
        )
        if not changed.rowcount:
            raise HTTPException(404, "Pending approval not found.")
    return Response(status_code=204)
