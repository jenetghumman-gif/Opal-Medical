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

Open http://127.0.0.1:8000/custody to browse the latest 50 events and inspect or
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

## Opal account-based pilot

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
loopback and use synthetic data. See the account security and protected
uploads section for authenticator and encryption setup.

### Evaluating the demo (about ten minutes)

Run `powershell -ExecutionPolicy Bypass -File .
un-portfolio.ps1` (add
`-Reset` to restore the seeded clinic), open http://127.0.0.1:8007/ and
follow the four numbered cards on the home page:

1. **Physician, safe chart opening.** Two patients are named Jordan Ellis.
   Choose the one born 1988-04-12 from *Your patients*, give a reason, and
   note the banner that names the open chart and counts down 15 minutes.
   **Close chart** ends access early.
2. **Physician, explicit release.** Release the draft phantom study, then
   withdraw it. Both ask for confirmation and appear in the access timeline.
3. **Patient, task-first portal.** *Home* shows the next visit and quick
   actions. *Appointments* lets the patient request a visit (in person,
   video or phone); the physician books or declines it from the overview's
   request inbox. *Messages*, *Images & reports*, *Notes & referrals* and
   *Forms* each have their own screen. *Account & security* downloads a JSON
   copy of the record.
4. **Reviewer, licensing gate.** Approve the pending physician.

`pytest -q` runs the full suite. `tests/test_privacy_and_access.py` reads as
a specification of the access rules.

### Privacy safeguards and where they live

| Safeguard | Implementation | Test |
| --- | --- | --- |
| Need-to-know chart access with a stated purpose, 15-minute expiry, early close | `pilot.open_chart`, `pilot.close_chart` | `test_closing_a_chart_ends_access_and_is_audited`, `test_physician_outside_care_team_cannot_open_chart` |
| Patients cannot reach other patients' records | `clinical.access` | `test_patient_cannot_read_another_patients_record` |
| Append-only audit trail with actor names, kept with the clinic (not shown in the patient portal) | `pilot_audit` triggers, `pilot.audit_events` | `test_access_log_stays_with_the_clinic` |
| Patient right of access: care team and data export | `privacy.py` | `test_patient_export_matches_portal_visibility`, `test_care_team_lists_physicians_with_access` |
| Patient appointment requests booked only by a physician with the chart open | `clinical.respond_to_request` | `test_patient_requests_and_physician_books_an_appointment` |
| Sign-in lockout per email (no account enumeration) | `pilot.check_password` | `test_repeated_wrong_passwords_lock_the_email`, `test_unknown_email_is_throttled_like_a_real_one` |
| Browser hardening (CSP, no framing, nosniff) | `security_headers.py` | `test_pages_send_hardening_headers` |
| Explicit release and withdrawal of studies and notes | `pilot.set_release`, `clinical.share_note` | `test_team_invitation_needs_explicit_patient_access`, `test_notes_stay_private_until_explicit_share` |
| Encrypted media at rest, optional malware scanning | `media_security.py` | `test_encryption_and_required_scan` |

The export mirrors what the patient portal shows; private physician notes,
review tasks and access logs are excluded. Access logs are retained so the
clinic can answer a formal request for an accounting of access. A real deployment must define its designated
record set and retention rules with counsel. This project has not been
assessed against HIPAA, PHIPA or GDPR.

### Design notes

- `pilot.account()` returns a `Principal` named tuple (`id`, `clinic`,
  `role`, `name`, `is_physician`). Existing tuple-unpacking call sites still
  work; new code reads attributes.
- Workflow tools follow a strategy pattern: each is a `WorkflowTool`
  subclass registered in `clinical.WORKFLOW_TOOLS`. The worker only calls
  `tool.run(context)`, so a new tool does not touch the worker loop
  (`test_new_workflow_tool_needs_no_worker_change`).
- Patient-rights endpoints live in their own module (`privacy.py`) and
  response hardening in `security_headers.py`.

### Care workspace and workflow worker

#### Portfolio demo

Run `powershell -ExecutionPolicy Bypass -File .\run-portfolio.ps1` from
the repository, then open http://127.0.0.1:8007/. Choose an example
physician, patient, or board reviewer. The page fills the synthetic
credentials and leaves sign-in or loading the review queue to you.
The demo stores its data in the ignored `.custody-demo` directory and
does not share the regular clinic database. It uses a local capture inbox
when Mailpit is available. Use synthetic data only.

The physician example includes two patients named Jordan Ellis. In a
patient-related screen, select **Fill in example patient**, choose the
access purpose, and open the chart. The example identity is Jordan Ellis,
born 1988-04-12, record `DEMO-1042`. The same-name patient has a different
date of birth and record ID. Chart access expires after 15 minutes and the
purpose is recorded in the audit timeline.

The seeded clinic (Maple Grove Demo Clinic) covers about six weeks of
activity relative to the day it is created: six patients (one still only
invited), a co-managing colleague (Dr. Samira Haddad), past, upcoming,
tentative and cancelled visits, SOAP notes (private and shared), a referral,
messages, a completed and an outstanding questionnaire, review tasks,
synthetic CT, chest X-ray, knee X-ray and echo images, a PDF radiology
report, a withdrawn study with a denied access attempt, and a workflow step
awaiting physician approval. All of it is invented. The reviewer queue has a
synthetic pending physician. Edits persist in the demo database; start with
`-Reset` to restore the seed.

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

### Account security, collaboration and protected uploads

- Patients and physicians must confirm a single-use email link before sign-in.
  It expires after 30 minutes. Invitations for patients and colleagues do not
  bypass verification. Existing accounts can use **Send or resend my
  verification email** to enter the same flow.
- Physicians provide their medical board and registration number. After email
  verification, an authorized reviewer opens `/review-board`, compares the
  applicant with the applicable public register and records a board profile
  or review reference. For Ontario use the [CPSO Physician Register](https://register.cpso.on.ca/).
  The review checks licensing records manually. Keep synthetic reviews
  separate from real regulator checks.
- Approval unlocks physician sign-in and sends an approval email. The
  reviewer page shows its delivery state and lets an authorized reviewer
  retry a failed delivery. The physician sign-in shows a pending screen
  after the applicant enters valid credentials while awaiting review.
- In the physician sidebar, **Invite patients** handles onboarding and
  **Medical notes** handles private notes and explicit patient sharing.
  Sharing creates a patient-visible copy under **Shared notes & referrals**
  and adds a portal notification.
- Set `CUSTODY_SMTP_HOST`, `CUSTODY_SMTP_PORT`, `CUSTODY_SMTP_FROM` and
  `CUSTODY_PUBLIC_ORIGIN` for verification email links. Set SMTP credentials
  with `CUSTODY_SMTP_USER` and `CUSTODY_SMTP_PASSWORD` when applicable.
  Set a separate `CUSTODY_BOARD_REVIEW_TOKEN` before opening the reviewer page.
  A loopback Mailpit inbox can capture demo email without external delivery.
- Under **Account security**, add the setup key to a time-based authenticator
  after email verification and any required board review. Confirm with a
  six-digit code. Future sign-ins require a fresh code.
- Under **Clinic team and patient permissions**, create an email-bound
  invitation and copy its URL to the colleague. The physician who invited the
  patient can grant or revoke that colleague's access to the individual care
  record. Released studies are visible to assigned teammates. Only the
  uploading physician may release or withdraw their studies.
- New pilot uploads and their previews use Fernet encryption. Set
  `CUSTODY_MEDIA_KEY` to a persistent Fernet key before the first upload for
  externally managed key storage. For local demos an ignored
  `media.key` is created beside the database. Keep the same key across
  restarts. Earlier plaintext rows are readable and are not migrated.
- Set `CUSTODY_CLAMSCAN` to the ClamAV executable and
  `CUSTODY_REQUIRE_SCAN=1` to block uploads when a scanner cannot complete.
  Scanner rejection happens before file decoding and storage.
- Set `CUSTODY_OLLAMA_MODEL` to an installed local model name. The
  **Questionnaire responses** module can then request a draft via the
  loopback Ollama chat API. The output is stored as a physician review task.
- For an authorized synthetic FHIR sandbox, set `CUSTODY_FHIR_BASE`,
  `CUSTODY_FHIR_TOKEN` and `CUSTODY_FHIR_CLINIC` (the clinic registration
  code). POST `{"resource_id":"synthetic-patient-id"}` to
  `/pilot/integrations/fhir/read-patient` while signed in as a physician in
  that clinic. The adapter reads Patient over HTTPS and creates a local
  invitation using the same validation as pasted FHIR JSON.

### Implementation boundaries

The local deployment uses SQLite and a process-local worker. Verified
real-world identity, public deployment, secure email and SMS delivery,
managed backups, full database encryption and live EMR/PACS connections
require separate integrations and validation. Use synthetic data only.
