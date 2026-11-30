"""Build the static, click-through Opal demo (no server needed).

    python tools/static_demo/build.py [output_dir]

Seeds the real synthetic clinic in a temporary directory, runs the clinic
worker once, exports the data with times relative to "now", and writes one
self-contained index.html: the real portal markup, styles and scripts, plus
mock-api.js, which answers the API in the browser. Default output:
dist/opal-demo/index.html.
"""
import base64
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "src" / "custody" / "web"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))


def export_clinic():
    from custody import clinical, demo
    from custody.media_security import decrypt_media

    demo.provision()
    clinical.execute_due()
    clinical.execute_due()
    build_now = int(time.time())
    day0 = int(datetime.fromtimestamp(build_now, timezone.utc)
               .replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

    def starts_offset(value):
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()) - day0

    with clinical.clinical_db() as db:
        accounts = {}
        for row in db.execute(
            """SELECT a.id,a.role,a.name,a.email,a.password IS NOT NULL,i.birth_date,v.board,v.license,
                      v.board_verified IS NOT NULL
               FROM pilot_accounts a LEFT JOIN pilot_patient_identity i ON i.patient=a.id
               LEFT JOIN pilot_verification v ON v.account=a.id"""
        ):
            member, role, name, email, activated, birth, board, license_number, verified = row
            accounts[member] = {"id": member, "role": role, "name": name, "email": email,
                                "activated": bool(activated), "birth_date": birth, "board": board,
                                "license": license_number, "board_verified": bool(verified)}
        records = []
        for rowid, key, patient, kind, actor, text, updated in db.execute(
            "SELECT rowid,id,patient,kind,actor,data,updated FROM clinical_records ORDER BY rowid"
        ):
            data = json.loads(text)
            if data.get("starts"):
                data["starts_off"] = starts_offset(data.pop("starts"))
            records.append({"id": key, "patient": patient, "kind": kind, "actor": actor, "data": data,
                            "updated_off": updated - build_now, "seq": rowid})
        documents, files = [], {}
        for key, physician, patient, title, mime, content, released in db.execute(
            "SELECT id,physician,patient,title,mime,content,released FROM pilot_documents ORDER BY rowid"
        ):
            documents.append({"id": key, "physician": physician, "patient": patient, "title": title,
                              "mime": mime, "released": released})
            files[key] = base64.b64encode(decrypt_media(content)).decode()
        audit = [{"actor": actor, "patient": patient, "resource": resource, "action": action,
                  "t_off": timestamp - build_now, "seq": rowid}
                 for rowid, actor, patient, resource, action, timestamp in db.execute(
                     "SELECT id,actor,patient,resource,action,timestamp FROM pilot_audit ORDER BY id")]
        steps = []
        for run, workflow, version, step, state, attempts, error, trigger, patient, definition in db.execute(
            """SELECT s.event,s.workflow,s.version,s.step,s.state,s.attempts,s.error,e.event,e.patient,w.definition
               FROM clinic_steps s JOIN clinic_outbox e ON e.id=s.event
               JOIN clinic_workflows w ON w.clinic=e.clinic AND w.name=s.workflow AND w.version=s.version
               ORDER BY s.rowid DESC LIMIT 100"""
        ):
            text = next(item for item in json.loads(definition)["steps"] if item["id"] == step).get("text", "")
            steps.append({"run": run, "workflow": workflow, "version": version, "step": step, "state": state,
                          "attempts": attempts, "error": error, "trigger": trigger, "patient": patient, "text": text})
        care = [list(row) for row in db.execute("SELECT physician,patient FROM pilot_care")]
        clinic_id, clinic_name = db.execute("SELECT id,name FROM pilot_clinics").fetchone()
        versions = dict(db.execute("SELECT name,MAX(version) FROM clinic_workflows GROUP BY name"))
        seq = db.execute("SELECT MAX(id) FROM pilot_audit").fetchone()[0] + len(records) + 1000

    payload = json.loads(demo.example_accounts().body)
    return {
        "version": build_now,
        "demo": payload,
        "files": files,
        "state": {"clinic": {"id": clinic_id, "name": clinic_name}, "accounts": accounts, "care": care,
                  "records": records, "documents": documents, "audit": audit, "steps": steps,
                  "workflowVersions": versions, "seq": seq},
    }


def body_of(html):
    return re.search(r"<body[^>]*>(.*)</body>", html, re.DOTALL).group(1)


def demo_links(html):
    """Point the real pages' links at the demo's hash views."""
    html = re.sub(r'href="/review-board[^"]*"', 'href="#reviewer"', html)
    html = re.sub(r'href="/physician[^"]*"', 'href="#physician"', html)
    html = re.sub(r'href="/patient[^"]*"', 'href="#patient"', html)
    return html.replace('href="/"', 'href="#"')


def script_text(text):
    return text.replace("</script", "<\\/script")


def build(output):
    with tempfile.TemporaryDirectory() as temporary:
        os.environ["CUSTODY_DATA_DIR"] = str(Path(temporary) / ".custody-demo")
        os.environ["CUSTODY_PORTFOLIO_DEMO"] = "1"
        os.environ.pop("CUSTODY_MEDIA_KEY", None)
        fixture = export_clinic()

    read = lambda name: (WEB / name).read_text(encoding="utf-8-sig")
    theme = read("theme.css")
    sources = {
        "theme": theme,
        "dashboard": read("dashboard.css").replace('@import url("/assets/theme.css");', ""),
        "landing": read("landing.css").replace('@import url("/assets/theme.css");', ""),
        "pilot": read("pilot.js")
        .replace('const patientPage = location.pathname === "/patient";', 'const patientPage = window.OPAL_ROLE === "patient";')
        .replace('new URLSearchParams(location.search).get("demo") === "1"', "true"),
        "clinic": read("clinic.js"),
        "patient-portal": read("patient-portal.js"),
        "verification": read("verification.js")
        .replace('if (location.pathname === "/review-board") {', "if (true) {")
        .replace('new URLSearchParams(location.search).get("demo") === "1"', "true"),
        "demo-links": read("demo-links.js"),
    }
    for name, marker in [("pilot", "window.OPAL_ROLE"), ("verification", "if (true) {")]:
        assert marker in sources[name], f"{name}.js changed; update the demo build replacements"

    templates = "\n".join(
        f'<template id="tpl-{name}">{demo_links(body_of(read(name + ".html")))}</template>'
        for name in ("landing", "pilot", "verification")
    )
    code = "\n".join(f'<script type="text/plain" id="src-{name}">{script_text(text)}</script>'
                     for name, text in sources.items())
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Opal demo</title>
<style>
/* Demo chrome only; the app's own styles are injected by the loader. */
.demo-bar {{ position: fixed; z-index: 50; right: 1rem; bottom: 1rem; display: flex; flex-wrap: wrap; align-items: center; gap: .25rem; padding: .35rem; border-radius: 999px; background: #201844f0; box-shadow: 0 .8rem 2rem #20184440; font: 600 14px/1 "Segoe UI", system-ui, sans-serif; }}
.demo-bar-label {{ padding: 0 .6rem; color: #cbbcf0; font-size: 12px; }}
.demo-bar a, .demo-bar button {{ min-height: 36px; display: inline-flex; align-items: center; padding: 0 .8rem; border: 0; border-radius: 999px; color: #fff; background: none; text-decoration: none; font: inherit; cursor: pointer; }}
.demo-bar a:hover, .demo-bar button:hover {{ background: #ffffff1f; }}
.demo-bar a[aria-current="page"] {{ background: #fff; color: #201844; }}
.demo-bar :focus-visible {{ outline: 3px solid #c9b4ff; outline-offset: 2px; }}
.demo-toast {{ position: fixed; z-index: 51; left: 50%; bottom: 5rem; transform: translate(-50%, 1rem); max-width: min(30rem, calc(100% - 2rem)); margin: 0; padding: .8rem 1rem; border-radius: .8rem; color: #fff; background: #201844; opacity: 0; pointer-events: none; transition: opacity .2s, transform .2s; font: 15px/1.4 "Segoe UI", system-ui, sans-serif; }}
.demo-toast-on {{ opacity: 1; transform: translate(-50%, 0); }}
body {{ padding-bottom: 4.5rem; }}
@media (max-width: 600px) {{ .demo-bar {{ left: .5rem; right: .5rem; bottom: .5rem; flex-wrap: nowrap; justify-content: space-between; gap: 0; font-size: 13px; }} .demo-bar a, .demo-bar button {{ padding: 0 .55rem; }} .demo-bar-label {{ display: none; }} }}
@media (prefers-reduced-motion: reduce) {{ .demo-toast {{ transition: none; }} }}
</style>
</head>
<body>
{templates}
{code}
<script>window.OPAL_FIXTURE = {script_text(json.dumps(fixture, separators=(",", ":")))};</script>
<script>{script_text((HERE / "mock-api.js").read_text(encoding="utf-8"))}</script>
<script>{script_text((HERE / "loader.js").read_text(encoding="utf-8"))}</script>
</body>
</html>
"""
    output.mkdir(parents=True, exist_ok=True)
    (output / "index.html").write_text(page, encoding="utf-8")
    return output / "index.html"


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "opal-demo"
    path = build(target)
    print(f"Wrote {path} ({path.stat().st_size // 1024} KB)")
