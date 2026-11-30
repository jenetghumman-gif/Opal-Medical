# Opal

A patient and physician portal for sharing medical imaging and coordinating
care, built around privacy: need-to-know chart access with a stated reason,
explicit release of studies and notes, an append-only access log kept with
the clinic, and a signed, tamper-evident receipt log.

This is a portfolio project. It uses synthetic data only and is not a medical
device or a compliance product.

**Try it in your browser:** https://jenetghumman-gif.github.io/custody/ (no
install or account; switch between patient, physician and reviewer with the
bar in the corner). The demo runs the real portal screens against an
in-browser copy of the synthetic clinic, and changes stay in your browser.
`tools/static_demo/build.py` builds it, and `.github/workflows/pages.yml`
republishes it on every push to `main`.

## Run it

```
pip install -e ".[dev,api]"
pytest
powershell -ExecutionPolicy Bypass -File .\run-portfolio.ps1
```

Open http://127.0.0.1:8007/ and follow the walkthrough on the home page. The
sections below describe the evaluation path, the privacy safeguards and each
part of the system.

## Tamper-evident receipt log

`merkle.py` and `log.py` implement an append-only log in a Merkle tree using
the RFC 6962 hashing rules. `receipt(i)` returns an entry, its inclusion
proof and the signed tree head, and `verify_receipt` checks it with no server
access. The service exposes `POST /entries`, `GET /tree-head` and
`GET /receipts/{i}`.

```python
from custody import AccessLog, verify_receipt

log = AccessLog()
log.append("dr-lee", "opened", "ct-chest")
assert verify_receipt(log.receipt(0))
```

This protects against a server quietly editing, reordering or deleting past
entries after it has published a tree head. It does not yet protect against a
server showing different logs to different people; that needs consistency
proofs and outside witnesses.

## Roadmap

- Consistency proofs between tree heads
- Identifier detector for report text, trained on synthetic reports and
  benchmarked for accuracy and energy use
- Re-identification risk meter for a share

## Portals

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
