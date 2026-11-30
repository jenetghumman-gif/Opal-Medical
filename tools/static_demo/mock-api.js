// In-browser stand-in for the Opal API, used only by the static click-through demo.
// It answers the same /pilot/* routes as custody/pilot.py, clinical.py and privacy.py
// against a synthetic clinic exported from the real seed (window.OPAL_FIXTURE), and
// mirrors their access rules. State is kept per browser in localStorage.
(() => {
  const FIXTURE = window.OPAL_FIXTURE;
  const KEY = "opal-demo-state";
  const realFetch = window.fetch.bind(window);
  const KINDS = new Set(["appointments", "notes", "forms", "messages", "tasks", "documents", "responses",
    "notifications", "profile", "requests"]);
  const PHYSICIAN_ONLY = new Set(["notes", "tasks"]);
  const PATIENT_WRITES = new Set(["messages", "responses", "profile", "requests"]);
  const VISITS = { "in-person": "In person", video: "Video visit", phone: "Phone call" };
  const PURPOSES = new Set(["appointment", "follow-up", "care-coordination"]);
  const SYSTEM = { workflow: "Clinic automation", "board-reviewer": "Medical board reviewer" };
  const CHART_SECONDS = 900;
  const now = () => Math.floor(Date.now() / 1000);
  const token = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

  class HttpError extends Error {
    constructor(status, message) { super(message); this.status = status; }
  }
  const fail = (status, message) => { throw new HttpError(status, message); };

  function fresh() {
    const at = now();
    const d = new Date();
    const day = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) / 1000;
    const state = structuredClone(FIXTURE.state);
    for (const row of state.records) {
      row.updated = at + row.updated_off;
      delete row.updated_off;
      if (row.data.starts_off !== undefined) {
        row.data.starts = new Date((day + row.data.starts_off) * 1000).toISOString();
        delete row.data.starts_off;
      }
    }
    for (const row of state.audit) { row.timestamp = at + row.t_off; delete row.t_off; }
    state.version = FIXTURE.version;
    state.uploads = {};
    return state;
  }

  let S = null;
  try { S = JSON.parse(localStorage.getItem(KEY)); } catch { S = null; }
  if (!S || S.version !== FIXTURE.version) S = fresh();
  const persist = () => { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch { /* private mode or full */ } };
  window.OPAL_DEMO_RESET = () => { try { localStorage.removeItem(KEY); } catch { /* ignore */ } };

  const sessions = new Map();
  const account = (id) => S.accounts[id];
  const careOf = (physician) => S.care.filter(([p]) => p === physician).map(([, patient]) => patient);
  const inCare = (physician, patient) => S.care.some(([p, q]) => p === physician && q === patient);
  const chartOpen = (session, patient) => session.chart && session.chart.patient === patient && session.chart.expires > now();

  function auth(headers, role) {
    const [scheme, value] = (headers.Authorization || "").split(" ");
    const session = scheme === "Bearer" ? sessions.get(value) : null;
    if (!session) fail(401, "Sign in to continue.");
    const me = account(session.account);
    if (role && me.role !== role) fail(403, "This account cannot perform that action.");
    return { me, session };
  }

  function access(headers, patient) {
    const { me, session } = auth(headers);
    if (me.role === "patient") {
      if (me.id !== patient) fail(404, "Patient record not found.");
    } else {
      if (!inCare(me.id, patient)) fail(404, "Patient record not found.");
      if (!chartOpen(session, patient)) fail(403, "Confirm the patient and choose a reason to open this record.");
    }
    return { me, session };
  }

  function records(patient, kind) {
    return S.records.filter((row) => row.patient === patient && row.kind === kind)
      .sort((a, b) => b.updated - a.updated || b.seq - a.seq)
      .map(({ id, actor, data, updated }) => ({ id, actor, data, updated }));
  }

  function save(patient, kind, actor, data, id) {
    const existing = id && S.records.find((row) => row.id === id);
    if (existing) {
      existing.data = data;
      existing.updated = now();
      return id;
    }
    const key = id || token();
    S.seq += 1;
    S.records.push({ id: key, patient, kind, actor, data, updated: now(), seq: S.seq });
    return key;
  }

  function audit(actor, patient, resource, action) {
    S.seq += 1;
    S.audit.push({ actor, patient, resource, action, timestamp: now(), seq: S.seq });
  }

  const notify = (patient, title, reference = "") => save(patient, "notifications", "workflow", { title, reference });
  const blank = (body) => ({ title: (body.title || "").trim(), text: body.text || "", starts: body.starts || "",
    state: body.state || "", reference: body.reference || "", fields: body.fields || [], answers: body.answers || {} });

  function events(me, include) {
    return S.audit.filter(include).sort((a, b) => b.timestamp - a.timestamp || b.seq - a.seq).slice(0, 50)
      .map((row) => {
        const actor = account(row.actor);
        return {
          action: row.action, resource: row.resource, timestamp: row.timestamp,
          actor_name: row.actor === me ? "You" : actor ? actor.name : SYSTEM[row.actor] || "System",
          actor_role: actor ? actor.role : "system", patient_name: account(row.patient)?.name || "",
        };
      });
  }

  function documentBytes(doc) {
    const encoded = S.uploads[doc.id] || FIXTURE.files[doc.id];
    const binary = atob(encoded);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
    return bytes;
  }

  function encode(bytes) {
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return btoa(binary);
  }

  const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  const empty = (status = 204) => new Response(null, { status });

  function parseStart(value) {
    const date = new Date(value);
    if (!value || Number.isNaN(date.getTime())) return null;
    return date.toISOString();
  }

  // ---- routes -------------------------------------------------------------

  const routes = [];
  const on = (method, pattern, handler) => routes.push({ method, pattern: new RegExp("^" + pattern + "$"), handler });

  on("GET", "/demo", () => json(FIXTURE.demo));

  on("POST", "/sessions", ({ body }) => {
    const me = Object.values(S.accounts).find((row) => row.email === (body.email || "").toLowerCase());
    if (!me || !me.activated || body.password !== FIXTURE.demo.physician.password) {
      fail(401, "Email or password could not be verified.");
    }
    if (me.role === "physician" && !me.board_verified) fail(403, "Your medical board registration is awaiting review.");
    const value = token();
    sessions.set(value, { account: me.id, chart: null });
    return json({ token: value, role: me.role });
  });

  on("DELETE", "/sessions", ({ headers }) => {
    auth(headers);
    sessions.delete(headers.Authorization.split(" ")[1]);
    return empty();
  });

  on("GET", "/workspace", ({ headers }) => {
    const { me, session } = auth(headers);
    if (me.role === "patient") {
      const documents = S.documents.filter((doc) => doc.patient === me.id && doc.released)
        .map(({ id, title, patient, released, mime }) => ({ id, title, patient, released, mime })).reverse();
      return json({ role: "patient", name: me.name, patients: [], clinic_code: "", registration_requests: [],
        colleagues: [], chart: null, documents, events: [] });
    }
    const mine = careOf(me.id);
    const patients = mine.map((id) => account(id)).sort((a, b) => a.name.localeCompare(b.name) || (a.birth_date || "").localeCompare(b.birth_date || ""))
      .map(({ id, name, email, birth_date: birth, activated }) => ({ id, name, email, birth_date: birth, activated: activated ? 1 : 0 }));
    const chart = session.chart && session.chart.expires > now() ? session.chart.patient : null;
    const documents = chart ? S.documents.filter((doc) => doc.patient === chart && (doc.physician === me.id || doc.released))
      .map((doc) => ({ id: doc.id, title: doc.title, patient: doc.patient, released: doc.released, mime: doc.mime,
        can_release: doc.physician === me.id ? 1 : 0 })).reverse() : [];
    const colleagues = Object.values(S.accounts).filter((row) => row.role === "physician" && row.id !== me.id && row.board_verified)
      .map(({ id, name }) => ({ id, name }));
    const open = chart ? { id: chart, name: account(chart).name, expires: session.chart.expires, birth_date: account(chart).birth_date } : null;
    return json({ role: "physician", name: me.name, patients, clinic_code: S.clinic.id, registration_requests: [],
      colleagues, chart: open, documents, events: events(me.id, (row) => mine.includes(row.patient)) });
  });

  on("GET", "/care", ({ headers }) => {
    const { me } = auth(headers);
    return json({ member: me.id, role: me.role });
  });

  on("POST", "/patients/open-chart", ({ headers, body }) => {
    const { me, session } = auth(headers, "physician");
    if (!PURPOSES.has(body.purpose)) fail(422, "Choose a reason for opening the chart.");
    let matches;
    if ((body.record_id || "").trim()) {
      matches = careOf(me.id).filter((id) => id === body.record_id.trim());
    } else if ((body.name || "").trim() && body.birth_date) {
      matches = careOf(me.id).filter((id) => account(id).name.toLowerCase() === body.name.trim().toLowerCase()
        && account(id).birth_date === body.birth_date);
    } else {
      fail(422, "Enter a record ID or the full name and date of birth.");
    }
    if (!matches.length) fail(404, "No assigned patient matches those identifiers.");
    if (matches.length > 1) fail(409, "More than one record matches. Use the patient’s unique record ID.");
    session.chart = { patient: matches[0], expires: now() + CHART_SECONDS };
    audit(me.id, matches[0], matches[0], "chart-opened:" + body.purpose);
    return json({ id: matches[0], name: account(matches[0]).name, expires: session.chart.expires });
  });

  on("DELETE", "/patients/open-chart", ({ headers }) => {
    const { me, session } = auth(headers, "physician");
    if (session.chart && session.chart.expires > now()) audit(me.id, session.chart.patient, session.chart.patient, "chart-closed");
    session.chart = null;
    return empty();
  });

  on("GET", "/care/([^/]+)/([a-z]+)", ({ headers, match }) => {
    const [patient, kind] = [decodeURIComponent(match[1]), match[2]];
    const { me } = access(headers, patient);
    if (!KINDS.has(kind) || (me.role === "patient" && PHYSICIAN_ONLY.has(kind))) fail(404, "Module not found.");
    return json({ records: records(patient, kind) });
  });

  on("POST", "/care/([^/]+)/([a-z]+)", ({ headers, body, match }) => {
    const [patient, kind] = [decodeURIComponent(match[1]), match[2]];
    const { me } = access(headers, patient);
    if (!KINDS.has(kind) || kind === "notifications" || (me.role === "patient" && !PATIENT_WRITES.has(kind))) {
      fail(403, "This account cannot change that module.");
    }
    if (!(body.title || "").trim()) fail(422, "Add a title or subject.");
    let data = blank(body);
    let key;
    let event = kind + ".created";
    if (kind === "appointments") {
      data.starts = parseStart(body.starts) || fail(422, "Enter an appointment time with its time zone.");
      if (!["held", "scheduled", "cancelled", "completed"].includes(data.state)) fail(422, "Choose a valid appointment status.");
      if (data.reference) {
        key = data.reference;
        if (!S.records.some((row) => row.id === key && row.kind === "appointments" && row.patient === patient)) fail(404, "Appointment not found.");
        event = "appointments." + (data.state === "scheduled" ? "rescheduled" : data.state);
      } else if (data.state === "held") {
        event = "appointments.held";
      } else if (data.state !== "scheduled") {
        fail(422, "New appointments must be held or scheduled.");
      }
      const notices = { "appointments.created": "Your appointment has been booked.",
        "appointments.rescheduled": "Your appointment has been rescheduled.", "appointments.cancelled": "Your appointment was cancelled." };
      if (notices[event]) notify(patient, notices[event]);
    }
    if (kind === "forms") {
      if (!Array.isArray(body.fields) || !body.fields.length) fail(422, "Each question needs a unique ID and a label.");
      notify(patient, "A new form is waiting for you: " + data.title);
    }
    if (kind === "responses") {
      if (me.role !== "patient") fail(403, "The patient must submit their own answers.");
      const form = S.records.find((row) => row.id === data.reference && row.kind === "forms" && row.patient === patient);
      if (!form) fail(404, "Questionnaire not found.");
      for (const field of form.data.fields) {
        if (field.required && (data.answers[field.id] === undefined || data.answers[field.id] === "")) {
          fail(422, "Answer the required question: " + field.label);
        }
      }
      data.text = "";
      save(patient, "tasks", "workflow", { title: "Review questionnaire: " + data.title, reference: data.reference,
        text: Object.entries(data.answers).map(([k, v]) => k + ": " + v).join("\n") });
    }
    if (kind === "requests") {
      if (me.role !== "patient") fail(403, "Appointment requests come from the patient.");
      const visit = body.answers?.visit_type;
      if (!VISITS[visit]) fail(422, "Choose in person, video or phone.");
      data = { title: data.title, text: data.text.trim(), state: "pending",
        answers: { visit_type: visit, availability: (body.answers.availability || "").trim() } };
    }
    if (kind === "messages" && me.role === "physician") notify(patient, me.name + " sent you a message.");
    if (kind === "documents") notify(patient, "A new report or letter is available.");
    key = save(patient, kind, me.id, data, key);
    audit(me.id, patient, key, event);
    return json({ id: key }, 201);
  });

  on("POST", "/care/([^/]+)/requests/([^/]+)/respond", ({ headers, body, match }) => {
    const [patient, id] = [decodeURIComponent(match[1]), decodeURIComponent(match[2])];
    const { me } = access(headers, patient);
    if (me.role !== "physician") fail(403, "A physician must respond to the request.");
    const row = S.records.find((r) => r.id === id && r.patient === patient && r.kind === "requests") || fail(404, "Appointment request not found.");
    if (row.data.state !== "pending") fail(409, "This request has already been answered.");
    const data = { ...row.data };
    let notice;
    if (body.decision === "book") {
      const starts = parseStart(body.starts) || fail(422, "Choose a date and time for the appointment.");
      const title = (body.title || "").trim() || data.title;
      const appointment = save(patient, "appointments", me.id, { title, state: "scheduled", starts, text: "", reference: "" });
      audit(me.id, patient, appointment, "appointments.created");
      Object.assign(data, { state: "booked", reference: appointment, starts });
      notice = "Your appointment request was booked: " + title + ".";
    } else {
      data.state = "declined";
      notice = "Your clinic replied to your appointment request.";
    }
    data.reply = (body.message || "").trim();
    save(patient, "requests", patient, data, id);
    notify(patient, notice, id);
    audit(me.id, patient, id, "requests." + (body.decision === "book" ? "booked" : "declined"));
    return json({ state: data.state });
  });

  on("POST", "/care/([^/]+)/notes/([^/]+)/share", ({ headers, match }) => {
    const [patient, id] = [decodeURIComponent(match[1]), decodeURIComponent(match[2])];
    const { me } = access(headers, patient);
    if (me.role !== "physician") fail(403, "A physician must share the note.");
    const note = S.records.find((r) => r.id === id && r.patient === patient && r.kind === "notes" && r.actor === me.id)
      || fail(404, "Your note was not found.");
    const existing = S.records.find((r) => r.kind === "documents" && r.patient === patient && r.data.reference === id);
    if (existing) return json({ id: existing.id, status: "already-shared" });
    const doc = save(patient, "documents", me.id, { title: note.data.title, text: note.data.text, reference: id });
    notify(patient, me.name + " shared a note with you.", doc);
    audit(me.id, patient, doc, "notes.shared");
    return json({ id: doc, status: "shared" });
  });

  on("POST", "/care/([^/]+)/tasks/([^/]+)/complete", ({ headers, match }) => {
    const [patient, id] = [decodeURIComponent(match[1]), decodeURIComponent(match[2])];
    const { me } = access(headers, patient);
    if (me.role !== "physician") fail(403, "A physician must complete this task.");
    const task = S.records.find((r) => r.id === id && r.patient === patient && r.kind === "tasks") || fail(404, "Task not found.");
    if (task.data.state !== "done") {
      save(patient, "tasks", me.id, { ...task.data, state: "done" }, id);
      audit(me.id, patient, id, "tasks.completed");
    }
    return json({ state: "done" });
  });

  on("POST", "/care/([^/]+)/responses/([^/]+)/draft", () =>
    fail(503, "Model-drafted summaries need a local Ollama model, which the online demo does not include."));

  on("GET", "/schedule", ({ headers }) => {
    const { me } = auth(headers, "physician");
    const mine = careOf(me.id);
    const visits = S.records.filter((r) => r.kind === "appointments" && mine.includes(r.patient)).map((r) => ({
      id: r.id, patient: r.patient, patient_name: account(r.patient).name, title: r.data.title,
      starts: r.data.starts, state: r.data.state,
    })).sort((a, b) => new Date(a.starts) - new Date(b.starts));
    return json({ appointments: visits });
  });

  on("GET", "/appointment-requests", ({ headers }) => {
    const { me } = auth(headers, "physician");
    const mine = careOf(me.id);
    const pending = S.records.filter((r) => r.kind === "requests" && r.data.state === "pending" && mine.includes(r.patient))
      .sort((a, b) => a.updated - b.updated).map((r) => ({
        id: r.id, patient: r.patient, patient_name: account(r.patient).name, reason: r.data.title, details: r.data.text || "",
        visit_type: VISITS[r.data.answers.visit_type], availability: r.data.answers.availability || "", requested: r.updated,
      }));
    return json({ requests: pending });
  });

  on("GET", "/clinic-metrics", ({ headers }) => {
    const { me } = auth(headers, "physician");
    const mine = careOf(me.id);
    const rows = S.records.filter((r) => mine.includes(r.patient));
    const assigned = new Set(rows.filter((r) => r.kind === "forms").map((r) => r.id));
    const completed = new Set(rows.filter((r) => r.kind === "responses").map((r) => r.data.reference));
    const states = {};
    for (const step of S.steps) states[step.state] = (states[step.state] || 0) + 1;
    return json({
      upcoming: rows.filter((r) => r.kind === "appointments" && r.data.state === "scheduled" && new Date(r.data.starts) >= new Date()).length,
      assigned: assigned.size, completed: [...completed].filter((id) => assigned.has(id)).length,
      tasks: rows.filter((r) => r.kind === "tasks" && r.data.state !== "done").length,
      messages: rows.filter((r) => r.kind === "messages").length,
      requests: rows.filter((r) => r.kind === "requests" && r.data.state === "pending").length,
      workflow_states: states,
    });
  });

  on("POST", "/documents", async ({ headers, url, rawBody }) => {
    const { me, session } = auth(headers, "physician");
    const patient = url.searchParams.get("patient");
    const title = (url.searchParams.get("title") || "").trim();
    if (!chartOpen(session, patient)) fail(403, "Confirm the patient and choose a reason to open this record.");
    if (!title) fail(422, "Enter a study title between 1 and 100 characters.");
    const bytes = new Uint8Array(await rawBody.arrayBuffer());
    if (bytes.length > 10 * 1024 * 1024) fail(413, "Images must be 10 MB or less.");
    const head = String.fromCharCode(...bytes.subarray(0, 8));
    const mime = head.startsWith("\x89PNG") ? "image/png" : head.startsWith("\xff\xd8\xff") ? "image/jpeg"
      : head.startsWith("%PDF-") ? "application/pdf" : null;
    if (!mime) fail(415, "The online demo accepts PNG, JPEG or PDF. Run Opal locally for DICOM.");
    const id = token();
    S.uploads[id] = encode(bytes);
    S.documents.push({ id, physician: me.id, patient, title, mime, released: 0 });
    audit(me.id, patient, id, "study-uploaded");
    return json({ id }, 201);
  });

  const releaseRoute = (released) => ({ headers, match }) => {
    const { me, session } = auth(headers, "physician");
    const doc = S.documents.find((d) => d.id === decodeURIComponent(match[1]) && d.physician === me.id) || fail(404, "Study not found.");
    if (!chartOpen(session, doc.patient)) fail(403, "Confirm the patient and choose a reason to open this record.");
    if (Boolean(doc.released) !== released) {
      doc.released = released ? 1 : 0;
      audit(me.id, doc.patient, doc.id, released ? "study-released" : "study-withdrawn");
      if (released) notify(doc.patient, "A study or report is available in your patient portal.", doc.id);
    }
    return empty();
  };
  on("POST", "/documents/([^/]+)/release", releaseRoute(true));
  on("DELETE", "/documents/([^/]+)/release", releaseRoute(false));

  on("GET", "/documents/([^/]+)/image", ({ headers, match, url }) => {
    const { me, session } = auth(headers);
    const doc = S.documents.find((d) => d.id === decodeURIComponent(match[1]));
    const allowed = doc && (me.role === "patient" ? doc.patient === me.id && doc.released
      : inCare(me.id, doc.patient) && (doc.physician === me.id || doc.released) && chartOpen(session, doc.patient));
    if (!allowed) {
      audit(me.id, me.role === "patient" ? me.id : "", match[1], "access-denied");
      fail(404, "Study not found.");
    }
    const download = url.searchParams.get("download") === "true" || doc.mime === "application/pdf";
    audit(me.id, doc.patient, doc.id, download ? "study-downloaded" : "study-opened");
    return new Response(new Blob([documentBytes(doc)], { type: doc.mime }), { status: 200, headers: { "Content-Type": doc.mime } });
  });

  on("GET", "/me/care-team", ({ headers }) => {
    const { me } = auth(headers, "patient");
    const team = S.care.filter(([, patient]) => patient === me.id).map(([physician]) => ({ name: account(physician).name, clinic: S.clinic.name }));
    return json({ care_team: team });
  });

  on("GET", "/me/export", ({ headers }) => {
    const { me } = auth(headers, "patient");
    audit(me.id, me.id, me.id, "record-exported");
    const exported = { format: "opal-patient-export/1", generated_at: now(),
      patient: { name: me.name, email: me.email, birth_date: me.birth_date },
      records: Object.fromEntries([...KINDS].filter((k) => !PHYSICIAN_ONLY.has(k)).sort().map((k) => [k, records(me.id, k)])) };
    return new Response(new Blob([JSON.stringify(exported, null, 2)], { type: "application/json" }));
  });

  on("GET", "/workflow-steps", ({ headers }) => { auth(headers, "physician"); return json({ steps: S.steps }); });
  on("POST", "/workflow-steps/([^/]+)/([^/]+)/([^/]+)/([^/]+)/approve", ({ headers, match }) => {
    auth(headers, "physician");
    const [run, workflow, , step] = match.slice(1).map(decodeURIComponent);
    const target = S.steps.find((s) => s.run === run && s.workflow === workflow && s.step === step && s.state === "approval")
      || fail(404, "Pending approval not found.");
    target.state = "done";
    for (const next of S.steps.filter((s) => s.run === run && s.workflow === workflow && s.state === "queued")) {
      next.state = "done";
      if (next.patient && next.text) notify(next.patient, next.text);
    }
    return empty();
  });
  on("POST", "/workflow-definitions", ({ headers, body }) => {
    auth(headers, "physician");
    if (!/^[A-Za-z0-9_-]{1,60}$/.test(body.name || "") || !Array.isArray(body.steps) || !body.steps.length) {
      fail(422, "Use unique step IDs and supported tools.");
    }
    S.workflowVersions[body.name] = (S.workflowVersions[body.name] || 0) + 1;
    return json({ name: body.name, version: S.workflowVersions[body.name] }, 201);
  });

  function invite(headers, name, email, birth) {
    const { me } = auth(headers, "physician");
    email = (email || "").trim().toLowerCase();
    if (!name || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) fail(422, "The resource needs a patient name and an email contact.");
    if (Object.values(S.accounts).some((a) => a.email === email)) fail(409, "An account already uses that email.");
    const id = token();
    S.accounts[id] = { id, role: "patient", name: name.trim(), email, birth_date: birth || null, activated: false };
    S.care.push([me.id, id]);
    audit(me.id, id, id, "patient-invited");
    return json({ id, invitation: token() }, 201);
  }
  on("POST", "/patients", ({ headers, body }) => invite(headers, body.name, body.email, body.birth_date));
  on("POST", "/integrations/fhir/patients", ({ headers, body }) => {
    const name = body.name?.[0];
    const label = name ? (name.text || [...(name.given || []), name.family || ""].join(" ")).trim() : "";
    return invite(headers, label, (body.telecom || []).find((t) => t.system === "email")?.value);
  });
  on("POST", "/team/invitations", ({ headers }) => { auth(headers, "physician"); return json({ invitation: token() }, 201); });
  const careChange = (grant) => ({ headers, match }) => {
    const { me } = auth(headers, "physician");
    const [patient, colleague] = [decodeURIComponent(match[1]), decodeURIComponent(match[2])];
    if (!inCare(me.id, patient) || account(colleague)?.role !== "physician" || colleague === me.id) fail(404, "Patient or clinic colleague not found.");
    const has = inCare(colleague, patient);
    if (grant && !has) S.care.push([colleague, patient]);
    if (!grant && has) S.care = S.care.filter(([p, q]) => !(p === colleague && q === patient));
    if (grant !== has) audit(me.id, patient, colleague, grant ? "care-access-granted" : "care-access-revoked");
    return empty();
  };
  on("POST", "/team/patients/([^/]+)/physicians/([^/]+)", careChange(true));
  on("DELETE", "/team/patients/([^/]+)/physicians/([^/]+)", careChange(false));

  on("POST", "/registration-requests", ({ body }) => {
    if (body.clinic !== S.clinic.id) fail(404, "Clinic registration code was not recognized.");
    return json({ status: "pending-review" }, 202);
  });
  on("POST", "/mfa/setup", () => fail(403, "Authenticator enrollment is unavailable on shared example accounts."));
  on("POST", "/mfa/confirm", () => fail(409, "Start authenticator setup first."));
  on("POST", "/physicians", () => fail(503, "New accounts need email delivery, which the online demo does not include. Run Opal locally to try onboarding."));
  on("POST", "/patients/activate", () => fail(403, "Invitation is invalid or expired."));
  on("POST", "/verification/email", () => fail(503, "Email isn’t available in the online demo. Use the example accounts."));
  on("POST", "/verification/email/confirm", () => fail(400, "This verification link is expired or already used."));

  const reviewer = (headers) => {
    if (headers.Authorization !== "Bearer " + FIXTURE.demo.reviewer.token) fail(403, "Medical board reviewer access required.");
  };
  on("GET", "/verification/board", ({ headers }) => {
    reviewer(headers);
    const reviews = Object.values(S.accounts).filter((a) => a.role === "physician" && a.board)
      .sort((a, b) => Number(a.board_verified) - Number(b.board_verified))
      .map((a) => ({ id: a.id, name: a.name, email: a.email, board: a.board, license: a.license,
        state: a.board_verified ? "sent" : "awaiting-review" }));
    return json({ reviews });
  });
  on("POST", "/verification/board/([^/]+)", ({ headers, match }) => {
    reviewer(headers);
    const doctor = account(decodeURIComponent(match[1]));
    if (!doctor || doctor.role !== "physician" || doctor.board_verified) fail(404, "No email-verified physician is awaiting review.");
    doctor.board_verified = true;
    audit("board-reviewer", "", doctor.id, "medical-board-approved");
    return json({ status: "approved", email: "sent" });
  });
  on("POST", "/verification/board/([^/]+)/email", ({ headers }) => { reviewer(headers); return json({ email: "sent" }); });

  // ---- fetch shim ---------------------------------------------------------

  window.fetch = async (input, init = {}) => {
    const raw = typeof input === "string" ? input : input.url;
    if (!raw.startsWith("/pilot/")) return realFetch(input, init);
    const url = new URL(raw, "https://opal.demo");
    const path = url.pathname.slice("/pilot".length);
    const method = (init.method || "GET").toUpperCase();
    const headers = init.headers || {};
    await new Promise((resolve) => setTimeout(resolve, 90));
    for (const route of routes) {
      const match = route.method === method && path.match(route.pattern);
      if (!match) continue;
      try {
        let body = {};
        if (typeof init.body === "string") { try { body = JSON.parse(init.body); } catch { body = {}; } }
        const response = await route.handler({ headers, body, rawBody: init.body, match, url });
        persist();
        return response;
      } catch (error) {
        if (error instanceof HttpError) return json({ detail: error.message }, error.status);
        console.error(error);
        return json({ detail: "Something went wrong in the demo." }, 500);
      }
    }
    return json({ detail: "This action isn’t part of the online demo." }, 404);
  };

  // Downloads are refused when the demo runs inside an embedding frame (such as a
  // hosted preview): explain instead of failing silently. On its own site they work.
  const framed = window.self !== window.top;
  const click = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function demoClick() {
    if (framed && this.hasAttribute("download")) {
      window.dispatchEvent(new CustomEvent("opal-demo-toast", {
        detail: "Downloads are turned off in the online demo. Run Opal locally to save files.",
      }));
      return;
    }
    click.call(this);
  };
})();
