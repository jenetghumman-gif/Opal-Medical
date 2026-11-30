# Opal

A patient and physician portal for sharing medical imaging and coordinating
care, designed around privacy: need-to-know chart access with a stated
reason, explicit release of studies and notes, an append-only access log kept
with the clinic, and a signed, tamper-evident receipt log.

**Live demo:** https://jenetghumman-gif.github.io/Opal-Medical/ — no install or
account. Use the bar in the corner to switch between patient, physician and
reviewer.

> Portfolio project. Synthetic data only. Not a medical device and not
> assessed against HIPAA, PHIPA or GDPR.

## What it does

**Patients**

- Home screen with the next visit, recent updates and one-tap actions
- Request an appointment (in person, video or phone) and follow its status
- Secure messages with the care team
- View released images and download reports
- Read notes and referral letters the physician chose to share
- Complete questionnaires; download a copy of their record

**Physicians**

- Overview with clinic metrics, an appointment-request inbox and upcoming visits
- Patient roster: open a chart by confirming identity and giving a reason;
  access lasts 15 minutes, with a countdown and an early **Close chart**
- Clinic-wide calendar; book or decline requests from inside the chart
- Private notes with explicit sharing; studies upload as drafts and need an
  explicit, confirmed release (and can be withdrawn)
- Questionnaires, review tasks, team invitations and per-patient colleague access
- Automations: versioned workflows with dependencies, timing, conditions,
  physician approval gates, retries and a dead-letter state
- Access log of every chart opening, release, view, denial and export

**Medical board reviewer**

- Physicians cannot sign in until a reviewer confirms their registration

## Run it locally

Requires Python 3.10+.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev,api]"
pytest -q
powershell -ExecutionPolicy Bypass -File .\run-portfolio.ps1
```

Open http://127.0.0.1:8007/ and follow the four-step walkthrough on the home
page. The script seeds a synthetic clinic in the ignored `.custody-demo`
folder; add `-Reset` to start fresh.

The seeded clinic covers about six weeks of activity: six patients (two
share the name Jordan Ellis, to exercise identity confirmation; one is still
only invited), a co-managing colleague, visits in every state, SOAP notes,
a referral, messages, questionnaires, review tasks, synthetic CT, chest
X-ray, knee X-ray and echo images, a PDF radiology report, pending
appointment requests and a workflow step awaiting approval.

With Docker: `docker compose up --build`, then open
http://127.0.0.1:8000/physician. The port is bound to loopback and SQLite
lives in a named volume.

## Architecture

FastAPI service with SQLite storage, a background clinic worker and plain
HTML/CSS/JavaScript pages (no build step). The Python package is `custody`.

| Module | Responsibility |
| --- | --- |
| `api.py` | App wiring, page routes, clinic worker loop, receipt-log endpoints |
| `pilot.py` | Accounts, sessions, sign-in lockout, email and board verification, authenticator codes, chart access, imaging upload and release, audit log |
| `clinical.py` | Patient-scoped care records, appointment requests, schedule and metrics, workflow engine |
| `privacy.py` | Patient care-team view and record download |
| `security_headers.py` | Content security policy and other response hardening |
| `media_security.py` | Media encryption at rest and optional malware scanning |
| `storage.py` | SQLite connection and shared helpers |
| `integrations.py` | Synthetic FHIR Patient import |
| `agents.py` | Optional local-model questionnaire summaries |
| `dicom_preview.py` | Preview rendering for simple DICOM uploads |
| `merkle.py`, `log.py` | Tamper-evident receipt log |
| `demo.py` | Synthetic demo clinic and example credentials |
| `web/` | Landing page, portals and reviewer page |
| `tools/static_demo/` | Builds the static live demo |

Design notes:

- `pilot.account()` returns a typed `Principal` (`id`, `clinic`, `role`,
  `name`, `is_physician`).
- Workflow tools use a strategy pattern: each is a `WorkflowTool` subclass
  registered in `clinical.WORKFLOW_TOOLS`, so adding a tool never touches the
  worker loop (`test_new_workflow_tool_needs_no_worker_change`).
- Failure counters (sign-in, authenticator) are returned as responses rather
  than raised, so the transaction that records them commits.

## Privacy and security

| Safeguard | Implementation | Test |
| --- | --- | --- |
| Need-to-know chart access with a stated reason, 15-minute expiry, early close | `pilot.open_chart`, `pilot.close_chart` | `test_closing_a_chart_ends_access_and_is_audited`, `test_physician_outside_care_team_cannot_open_chart` |
| Patients cannot reach other patients' records | `clinical.access` | `test_patient_cannot_read_another_patients_record` |
| Append-only access log (database triggers refuse edits and deletes), kept with the clinic | `pilot_audit`, `pilot.audit_events` | `test_access_log_stays_with_the_clinic` |
| Patient right of access: care team and record download | `privacy.py` | `test_patient_export_matches_portal_visibility`, `test_care_team_lists_physicians_with_access` |
| Appointment requests booked only by a physician with the chart open | `clinical.respond_to_request` | `test_patient_requests_and_physician_books_an_appointment` |
| Sign-in lockout per email, including unknown emails (no account enumeration) | `pilot.check_password` | `test_repeated_wrong_passwords_lock_the_email`, `test_unknown_email_is_throttled_like_a_real_one` |
| Explicit release and withdrawal of studies and notes | `pilot.set_release`, `clinical.share_note` | `test_team_invitation_needs_explicit_patient_access`, `test_notes_stay_private_until_explicit_share` |
| Email verification, board review and one-time authenticator codes | `pilot.py` | `test_physician_needs_email_and_review_before_authenticator`, `test_enrolled_authenticator_requires_a_fresh_code` |
| Encrypted media at rest, optional malware scanning | `media_security.py` | `test_encryption_and_required_scan` |
| Browser hardening: strict CSP, no framing, nosniff, no caching of private pages | `security_headers.py` | `test_pages_send_hardening_headers` |

The record download mirrors what the patient portal shows; private physician
notes, review tasks and access logs are excluded. Access logs are retained so
the clinic can answer a formal request for an accounting of access. A real
deployment must define its designated record set and retention rules with
counsel.

### Tamper-evident receipt log

`merkle.py` and `log.py` implement an append-only log in a Merkle tree using
the RFC 6962 hashing rules. `receipt(i)` returns an entry, its inclusion proof
and the signed tree head, and `verify_receipt` checks it without trusting the
server (`POST /entries`, `GET /tree-head`, `GET /receipts/{i}`).

```python
from custody import AccessLog, verify_receipt

log = AccessLog()
log.append("dr-lee", "opened", "ct-chest")
assert verify_receipt(log.receipt(0))
```

It detects a server editing, reordering or deleting entries after publishing a
tree head. It does not yet detect a server showing different logs to
different people; that needs consistency proofs and outside witnesses.

## Configuration

All settings are environment variables; none are needed for the local demo.

| Variable | Purpose |
| --- | --- |
| `CUSTODY_DATA_DIR` | Data directory (default `.custody-data`) |
| `CUSTODY_PUBLIC_ORIGIN` | Origin used in email links |
| `CUSTODY_SMTP_HOST`, `_PORT`, `_FROM`, `_USER`, `_PASSWORD` | Verification and approval email (STARTTLS for non-loopback hosts) |
| `CUSTODY_BOARD_REVIEW_TOKEN` | Reviewer credential for `/review-board` |
| `CUSTODY_MEDIA_KEY` | Persistent Fernet key; otherwise an ignored `media.key` is created beside the database |
| `CUSTODY_CLAMSCAN`, `CUSTODY_REQUIRE_SCAN` | ClamAV executable; `1` blocks uploads when scanning cannot complete |
| `CUSTODY_OLLAMA_MODEL` | Local model for draft questionnaire summaries |
| `CUSTODY_FHIR_BASE`, `_TOKEN`, `_CLINIC` | Authorized synthetic FHIR sandbox for patient import |
| `CUSTODY_PORTFOLIO_DEMO` | `1` enables the example accounts (only with a `.custody-demo` data folder) |

Install `.[dicom]` for DICOM previews (uncompressed, single-frame grayscale).

## Testing and CI

`pytest -q` runs the suite; `tests/test_privacy_and_access.py` reads as a
specification of the access rules. GitHub Actions runs ruff and pytest on
Linux (Python 3.10 to 3.13), Windows and macOS, and the `demo-site` workflow
rebuilds and publishes the live demo on every push to `main`
(`python tools/static_demo/build.py` builds it locally into `dist/`).

## Limitations and roadmap

The deployment uses SQLite and an in-process worker, local password accounts
and manually copied invitation links. Verified real-world identity, managed
key storage and backups, full database encryption, SMS, and live EMR/PACS
connections would need separate integrations and validation.

Next: consistency proofs between tree heads, an identifier detector for
report text, and a re-identification risk meter for shared studies.
