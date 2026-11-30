# Custody

A tamper-evident access log for shared medical imaging. When a patient shares a
scan, every access is recorded in a Merkle tree. The service signs the tree
head, and the patient can check a short proof that a given access is in the log.
If the server edits or hides an entry, the check fails.

This is a portfolio project. It uses synthetic data only and is not a medical
device or a compliance product.

## How it works

- `merkle.py`: Merkle tree and inclusion proofs, using the RFC 6962 hashing
  rules. Leaves and inner nodes use different prefixes.
- `log.py`: an append-only log. `receipt(i)` returns the entry, its proof and
  the signed tree head. `verify_receipt` checks all of it with no server access.
- `api.py`: a small FastAPI service (`POST /entries`, `GET /tree-head`,
  `GET /receipts/{i}`).

```python
from custody import AccessLog, verify_receipt

log = AccessLog()
log.append("dr-lee", "opened", "ct-chest")
assert verify_receipt(log.receipt(0))
```

## Threat model

Protects against: a server quietly editing, reordering or deleting past entries
after it has published a tree head.

Does not (yet) protect against: a server showing different logs to different
people. That needs consistency proofs and outside witnesses, which are on the
roadmap. It also does not protect the images themselves or decide who may view
them.

## Run it

```
pip install -e ".[dev]"
pytest
pip install -e ".[api]" && uvicorn custody.api:app
```

Open http://127.0.0.1:8000/ to browse the latest 50 events and inspect or
download a receipt. The dashboard reports the server's verification of each
receipt.

## Imaging sharing demo

In PowerShell, set a clinician passcode before starting the local service:

```powershell
$env:CUSTODY_CLINICIAN_TOKEN = "custody-local-demo"
python -m uvicorn custody.api:app --host 127.0.0.1 --port 8000
```

1. Open the workspace and use the clinician passcode to upload a synthetic
   PNG or JPEG (up to 10 MB).
2. Open the generated patient link. Refresh the workspace to see the allowed
   view appear in the audit trail.
3. Revoke the share in the workspace and reload the patient link. Refresh the
   audit trail to inspect the denied view and its receipt.

Custody stores images and grants in `.custody-data/shares.sqlite3`. Someone
with the patient link can open the image for up to 24 hours. Revocation blocks
future requests. The in-memory audit log and signing key reset at restart.
The demo uses a shared clinician passcode and bearer links as its access
model. Use synthetic images only.

## Provider deployment exercise

**Kickoff.** Give each source event a stable ID and map it to the Custody
share ID created during image intake. This exercise uses a synthetic JSON
adapter and a deterministic workflow.

**Integration.** Send a bearer-authenticated JSON request with
`{"event_id":"clinic-a-001","share_id":"<32-character Custody share ID>"}`
to `POST /integrations/provider/study-ready`, or submit the same event in
the dashboard's Provider workflow panel. Use the clinician demo passcode
as the bearer credential. Use the same event ID and share ID to reevaluate
the current grant without creating another run. An event ID bound to a
different share returns HTTP 409.

**Go-live checks.** Confirm a newly uploaded study returns `ready` and
open its patient link. Revoke it, replay the same event, and confirm the
workflow reports `blocked` and the patient request is denied. Send a
different event with an unknown share ID to exercise `needs-review`.

**Escalations.** Look up the event ID in the dashboard's run history or in
the Uvicorn log. For `needs-review`, check the provider-to-share mapping.
If the mapping changes, submit a new event ID. For `blocked`, check
whether the grant expired or was revoked. The latest decision per event
persists in SQLite. The patient access receipts use the separate in-memory
ledger.

## Roadmap

- Consistency proofs between tree heads
- Identifier detector for report text, trained on synthetic reports and
  benchmarked for accuracy and energy use
- Re-identification risk meter for a share

## MedConductor account-based pilot

Start the same FastAPI application and open `/physician`. Create a synthetic
physician account and clinic, then invite a patient with a different synthetic
email address. Open the activation URL in another tab, enter that same patient
email, and choose a password of at least 12 characters.

In the physician portal, upload a synthetic study or report for the invited patient.
The study starts as a draft. Select **Release to patient**, then refresh the
patient workspace to view or download the study. Refresh the physician
workspace to see the recorded access activity.

This pilot stores account, care relationship, session, imaging, and audit
records in the local SQLite database. The pilot uses local password accounts
and one-time activation links copied manually. Its access timeline is separate
from the original Custody demo’s signed receipt ledger. Keep the service on
loopback and use synthetic data. Verified identity, MFA, encrypted storage,
production notifications are future work.

### Care workspace and workflow worker

The physician portal provides patient search, a calendar, clinical notes,
reports and referrals, questionnaire assignment and responses, messages,
preferences, and review tasks. Patients can use the same care modules from
their own portal where permitted. Draft images and PDFs need an explicit
release. Withdraw access to block future requests. PDFs are downloaded.
Install the optional DICOM preview extra with `pip install -e ".[api,dicom]"`.
The local preview accepts uncompressed, single-frame grayscale DICOM and
preserves the original file for download.

The clinic worker runs with the API, reads durable SQLite workflow steps, and
checks for work every two seconds. Publish versioned JSON workflows under
**Workflow configuration and operations** using the step editor or advanced
JSON. A workflow can use dependencies
(`after`), event or appointment timing (`anchor` and signed `delay` in
seconds), a condition, and a physician approval gate. Local tools can create
portal notifications, assign forms, queue review tasks, draft a deterministic
questionnaire summary, or cancel pending appointment steps. Failed tools
retry with backoff before entering `dead-letter`. Inspect state, retries,
and errors in execution history.

Starter workflows issue booking confirmations, assign intake seven days
before a visit, check pending intake at 48 hours, remind at 24 hours, and
assign a follow-up seven days after completion. Rescheduling or cancellation
skips pending steps for the previous booking. Notifications stay inside the
local portal.

Use **Import a synthetic FHIR patient** to map a Patient resource's name and
email contact into a local invitation. This adapter supports that input
subset and uses the same authorization as manual invitations.

### Run with Docker

With Docker Compose available, run `docker compose up --build` and visit
http://127.0.0.1:8000/physician. The service uses a named volume for SQLite,
binds the published port to loopback, and checks the physician route for
container health. The CI matrix installs the API and optional DICOM extras
before running lint and tests.

### Implementation boundaries

The local deployment uses SQLite and a process-local worker. It covers a
synthetic FHIR Patient import, local portal notifications, limited DICOM
preview, and deterministic draft summaries. Public deployment, verified
identities and MFA, secure email and SMS delivery, malware scanning, encrypted
record storage, managed backups, live EMR/PACS integrations, and LLM-backed
agent tools require separate integrations and validation.
