const byId = (id) => document.getElementById(id);
const patientPage = location.pathname === "/patient";
const status = byId("status");
byId("portal").textContent = patientPage ? "Patient portal" : "Physician portal";
document.title = "Opal | " + byId("portal").textContent;
byId("portal-description").textContent = patientPage
  ? "See appointments, complete questionnaires, and open records shared by your care team."
  : "Coordinate patient care, manage appointments, and release imaging from your clinic workspace.";
let session = "";
let previewUrl;
let currentChart = null;
let example = null;

async function loadExample() {
  try {
    example = await (await api("/demo")).json();
  } catch {
    return;
  }
  byId("example-sign-in").hidden = false;
  byId("example-chart").hidden = patientPage;
  if (new URLSearchParams(location.search).get("demo") === "1") fillExample();
}

function fillExample() {
  const account = example[patientPage ? "patient" : "physician"];
  const fields = byId("signin").elements;
  fields.namedItem("email").value = account.email;
  fields.namedItem("password").value = account.password;
  status.textContent = "Example credentials filled. Select Sign in to open the workspace.";
}

byId("example-sign-in").addEventListener("click", fillExample);
byId("example-chart").addEventListener("click", () => {
  const fields = byId("chart-form").elements;
  fields.namedItem("name").value = example.chart.name;
  fields.namedItem("birth_date").value = example.chart.birth_date;
  fields.namedItem("record_id").value = "";
  fields.namedItem("purpose").focus();
});
loadExample();

function showOnboarding(title, description) {
  byId("sign-in-panel").hidden = true;
  byId("registration-panel").hidden = true;
  byId("activate-section").hidden = true;
  byId("self-registration").hidden = true;
  byId("onboarding-panel").hidden = false;
  byId("onboarding-title").textContent = title;
  byId("onboarding-description").textContent = description;
  byId("onboarding-sign-in").href = location.pathname;
}

function showRegistration() {
  byId("sign-in-panel").hidden = true;
  byId("registration-panel").hidden = false;
}

if (patientPage) {
  byId("create-account-link").hidden = true;
  byId("existing-board-fields").hidden = true;
  byId("self-registration").hidden = false;
  byId("register-section").hidden = true;
  byId("title").textContent = "Patient portal";
  byId("other-portal").href = "/physician";
  byId("other-portal").textContent = "Open physician portal";
  const invitation = new URLSearchParams(location.hash.slice(1)).get("invitation");
  if (invitation) {
    byId("activate-section").open = true;
    byId("activate").elements.namedItem("invitation").value = invitation;
    history.replaceState(null, "", location.pathname);
  }
} else {
  byId("activate-section").hidden = true;
  byId("title").textContent = "Physician portal";
  const invitation = new URLSearchParams(location.hash.slice(1)).get("team");
  const mode = new URLSearchParams(location.search).get("mode");
  if (mode === "create" || invitation) showRegistration();
  if (mode === "pending") showOnboarding("Medical board review pending",
    "Your email is verified. We’ll email you when a reviewer approves your physician account.");
  if (invitation) {
    const fields = byId("register").elements;
    fields.namedItem("team_invitation").value = invitation;
    fields.namedItem("clinic").value = "Invited clinic";
    history.replaceState(null, "", "/physician?mode=create");
  }
}

async function api(path, options = {}) {
  const response = await fetch("/pilot" + path, {
    method: options.method,
    body: options.body,
    headers: {
      ...(options.json ? { "Content-Type": "application/json" } : {}),
      ...(session ? { Authorization: "Bearer " + session } : {}),
    },
    cache: "no-store",
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    throw new Error(typeof problem.detail === "string" ? problem.detail : "Check the form and try again.");
  }
  return response;
}

function submit(id, handler) {
  byId(id).addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter;
    button.disabled = true;
    status.textContent = "";
    try {
      await handler(Object.fromEntries(new FormData(event.currentTarget)));
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

async function signIn(fields) {
  let result;
  try {
    result = await (await api("/sessions", { method: "POST", body: JSON.stringify(fields), json: true })).json();
  } catch (error) {
    if (error.message.includes("awaiting review")) {
      showOnboarding("Medical board review pending",
        "Your email is verified. We’ll email you when a reviewer approves your physician account.");
      return;
    }
    if (error.message.includes("Verify your email")) {
      byId("email-section").open = true;
      byId("request-verification").elements.namedItem("email").value = fields.email;
    }
    throw error;
  }
  session = result.token;
  if ((result.role === "patient") !== patientPage) {
    await api("/sessions", { method: "DELETE" });
    session = "";
    throw new Error(patientPage ? "Use the physician portal for this account." : "Use the patient portal for this account.");
  }
  await loadWorkspace();
  byId("signin").reset();
  byId("authentication").hidden = true;
  byId("workspace").hidden = false;
  document.querySelector(".workspace-grid").prepend(status);
  activateWorkspace(patientPage ? "home" : "overview");
}

submit("signin", signIn);
async function sendVerification(fields) {
  const result = await (await api("/verification/email", {
    method: "POST", body: JSON.stringify(fields), json: true,
  })).json();
  if (result.status === "sent") {
    showOnboarding("Check your email", "We sent a one-time verification link to " + fields.email + ".");
  } else {
    status.textContent = "Your email is already verified. You can return to sign-in.";
  }
}
submit("request-verification", sendVerification);
submit("register", async (fields) => {
  await api("/physicians", { method: "POST", body: JSON.stringify(fields), json: true });
  byId("register").reset();
  byId("registration-panel").hidden = true;
  byId("sign-in-panel").hidden = false;
  byId("email-section").open = true;
  byId("request-verification").elements.namedItem("email").value = fields.email;
  await sendVerification({ email: fields.email, password: fields.password });
});

const menu = [...document.querySelectorAll(".workspace-navigation [data-screen]")];
const screens = [...document.querySelectorAll("[data-workspace-screen]")];
for (const heading of document.querySelectorAll(".nav-heading")) {
  heading.hidden = patientPage ? heading.hasAttribute("data-physician") : heading.hasAttribute("data-patient");
}
for (const button of menu) {
  if (patientPage && button.hasAttribute("data-physician")) button.hidden = true;
  if (!patientPage && button.hasAttribute("data-patient")) button.hidden = true;
  button.addEventListener("click", () => activateWorkspace(button.dataset.screen));
}

function activateWorkspace(name) {
  const selected = menu.find((button) => button.dataset.screen === name && !button.hidden);
  if (!selected) return;
  for (const button of menu) {
    if (button === selected) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const screen of screens) {
    screen.toggleAttribute("data-inactive", !screen.dataset.workspaceScreen.split(" ").includes(name));
  }
  currentScreen = name;
  updateChartAccess();
  status.textContent = "";
  if (name === "workflow") document.dispatchEvent(new CustomEvent("pilot-automations"));
  document.dispatchEvent(new CustomEvent("pilot-screen", { detail: selected.dataset }));
}

const CHART_SCREENS = ["notes", "care", "notifications", "schedule", "imaging"];
let currentScreen = "";
let chartTimer;

function updateChartAccess() {
  const needsChart = !patientPage && CHART_SCREENS.includes(currentScreen);
  byId("chart-access").hidden = !needsChart || Boolean(currentChart);
  byId("chart-banner").hidden = patientPage || !currentChart;
  clearInterval(chartTimer);
  if (patientPage || !currentChart) return;
  byId("chart-banner-name").textContent = currentChart.name;
  byId("chart-banner-details").textContent = [
    currentChart.birth_date ? "Born " + currentChart.birth_date : "", "Record " + currentChart.id,
  ].filter(Boolean).join(" · ");
  const tick = () => {
    const remaining = currentChart.expires * 1000 - Date.now();
    if (remaining <= 0) {
      clearInterval(chartTimer);
      currentChart = null;
      status.textContent = "Chart access expired. Open the chart again to continue.";
      loadWorkspace().catch(() => {});
      return;
    }
    const minutes = Math.floor(remaining / 60000);
    const seconds = String(Math.floor(remaining / 1000) % 60).padStart(2, "0");
    byId("chart-banner-timer").textContent = "Access ends in " + minutes + ":" + seconds;
    byId("chart-banner").classList.toggle("chart-banner-ending", remaining < 120000);
  };
  tick();
  chartTimer = setInterval(tick, 1000);
}

byId("chart-close").addEventListener("click", async () => {
  try {
    await api("/patients/open-chart", { method: "DELETE" });
    currentChart = null;
    clearPreview();
    await loadWorkspace();
    status.textContent = "Chart closed. Closing is recorded in the access timeline.";
  } catch (error) {
    status.textContent = error.message;
  }
});

function clearPreview() {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = undefined;
  byId("preview").removeAttribute("src");
  byId("preview").hidden = true;
  byId("documents").replaceChildren();
}

async function openChart(fields) {
  const response = await api("/patients/open-chart", { method: "POST", body: JSON.stringify(fields), json: true });
  currentChart = await response.json();
  clearPreview();
  await loadWorkspace();
  status.textContent = "Opened " + currentChart.name + "’s chart for " + fields.purpose.replace("-", " ") + ".";
}

function renderRoster(patients) {
  const roster = byId("patient-roster");
  roster.replaceChildren(...patients.map((patient) => {
    const item = document.createElement("li");
    const who = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = patient.name;
    const details = document.createElement("span");
    details.textContent = [patient.birth_date ? "Born " + patient.birth_date : "Date of birth not recorded",
      "Record " + (patient.id.length > 12 ? patient.id.slice(0, 12) + "…" : patient.id)].join(" · ");
    who.append(name, details);
    const badge = document.createElement("span");
    badge.className = "badge " + (patient.activated ? "badge-success" : "badge-warning");
    badge.textContent = patient.activated ? "Portal active" : "Invitation sent";
    const form = document.createElement("form");
    const purpose = document.createElement("select");
    purpose.name = "purpose";
    purpose.required = true;
    purpose.setAttribute("aria-label", "Reason for opening " + patient.name + "’s chart");
    purpose.append(new Option("Reason for access…", ""), new Option("Appointment", "appointment"),
      new Option("Follow-up", "follow-up"), new Option("Care coordination", "care-coordination"));
    const button = document.createElement("button");
    button.textContent = "Open chart";
    form.append(purpose, button);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      button.disabled = true;
      try {
        await openChart({ record_id: patient.id, purpose: purpose.value });
      } catch (error) {
        status.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
    item.append(who, badge, form);
    return item;
  }));
  if (!patients.length) roster.textContent = "No patients yet. Invite one from Invite patients.";
}

const EVENT_LABELS = {
  "patient-invited": "Invitation created", "patient-activated": "Portal account activated",
  "email-verified": "Email verified", "mfa-enabled": "Authenticator enabled",
  "chart-closed": "Chart closed", "study-uploaded": "Study uploaded as draft",
  "study-released": "Study released to patient", "study-withdrawn": "Patient access to study withdrawn",
  "study-opened": "Study viewed", "study-downloaded": "Study downloaded", "access-denied": "Access denied",
  "care-access-granted": "Care team access granted", "care-access-revoked": "Care team access revoked",
  "notes.shared": "Note shared with patient", "record-exported": "Record downloaded by patient",
  "model-draft-created": "Questionnaire summary drafted", "tasks.completed": "Review task completed",
  "responses.created": "Questionnaire submitted", "messages.created": "Message sent",
  "appointments.created": "Appointment booked", "appointments.held": "Appointment slot held",
  "appointments.rescheduled": "Appointment rescheduled", "appointments.cancelled": "Appointment cancelled",
  "appointments.completed": "Appointment completed", "forms.created": "Questionnaire assigned",
  "notes.created": "Private note written", "profile.created": "Preferences updated",
  "documents.created": "Report or referral added",
  "requests.created": "Appointment requested", "requests.booked": "Appointment request booked",
  "requests.declined": "Appointment request declined", "medical-board-approved": "Medical registration approved",
};

function describeEvent(event, studies) {
  const [action, reason] = event.action.split(":");
  let label = action === "chart-opened" ? "Chart opened for " + (reason || "care").replace("-", " ")
    : EVENT_LABELS[action] || action.replaceAll("-", " ").replaceAll(".", " ");
  const study = studies.find((row) => row.id === event.resource);
  if (study) label += " · " + study.title;
  return label;
}

byId("export-record").addEventListener("click", async () => {
  const button = byId("export-record");
  button.disabled = true;
  try {
    const file = await (await api("/me/export")).blob();
    const url = URL.createObjectURL(file);
    const link = document.createElement("a");
    link.href = url;
    link.download = "my-opal-record.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    byId("privacy-status").textContent = "Your record was downloaded. Store the file somewhere private.";
  } catch (error) {
    byId("privacy-status").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function confirmAction(item, prompt, label, handler) {
  let panel = null;
  return action(label, () => {
    if (panel) return;
    panel = document.createElement("div");
    panel.className = "confirm-panel";
    const text = document.createElement("p");
    text.textContent = prompt;
    const close = () => { panel?.remove(); panel = null; };
    const confirm = action("Confirm", async () => { await handler(); close(); });
    confirm.className = "";
    panel.append(text, confirm, action("Cancel", close));
    item.append(panel);
    confirm.focus();
  });
}
submit("activate", async (fields) => {
  await api("/patients/activate", { method: "POST", body: JSON.stringify(fields), json: true });
  byId("activate").reset();
  byId("email-section").open = true;
  byId("request-verification").elements.namedItem("email").value = fields.email;
  await sendVerification({ email: fields.email, password: fields.password });
});
submit("request-account", async (fields) => {
  await api("/registration-requests", { method: "POST", body: JSON.stringify(fields), json: true });
  byId("request-account").reset();
  status.textContent = "Registration request sent. Your clinic will review it.";
});
submit("invite", async (fields) => {
  if (!fields.birth_date) delete fields.birth_date;
  const result = await (await api("/patients", { method: "POST", body: JSON.stringify(fields), json: true })).json();
  byId("invite").reset();
  await showInvitation(result);
});
byId("chart-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fields = Object.fromEntries(new FormData(event.currentTarget));
  if (!fields.birth_date) delete fields.birth_date;
  const feedback = byId("chart-status");
  const submitter = event.submitter;
  submitter.disabled = true;
  try {
    await openChart(fields);
    byId("chart-form").reset();
    feedback.textContent = "";
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    submitter.disabled = false;
  }
});
submit("invite-colleague", async (fields) => {
  const response = await api("/team/invitations", { method: "POST", body: JSON.stringify(fields), json: true });
  const result = await response.json();
  const link = new URL("/physician", location.origin);
  link.hash = new URLSearchParams({ team: result.invitation }).toString();
  byId("team-invitation-link").value = link.href;
  byId("team-invitation-result").hidden = false;
  status.textContent = "Clinic invitation created. Share it with your colleague.";
});
byId("assign-colleague").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fields = new FormData(event.currentTarget);
  const revoke = event.submitter.value === "revoke";
  try {
    await api("/team/patients/" + encodeURIComponent(fields.get("patient")) + "/physicians/"
      + encodeURIComponent(fields.get("colleague")), { method: revoke ? "DELETE" : "POST" });
    status.textContent = revoke ? "Care access revoked." : "Care access granted.";
  } catch (error) {
    status.textContent = error.message;
  }
});
byId("mfa-setup").addEventListener("click", async () => {
  try {
    const response = await api("/mfa/setup", { method: "POST" });
    const setup = await response.json();
    byId("mfa-key").value = setup.secret;
    byId("mfa-confirm").hidden = false;
    byId("security-status").textContent = "Add the setup key to a time-based authenticator, then enter its code.";
  } catch (error) {
    byId("security-status").textContent = error.message;
  }
});
submit("mfa-confirm", async (fields) => {
  await api("/mfa/confirm", { method: "POST", body: JSON.stringify(fields), json: true });
  byId("mfa-confirm").reset();
  byId("mfa-key").value = "";
  byId("mfa-confirm").hidden = true;
  byId("security-status").textContent = "Authenticator enabled. Use it the next time you sign in.";
});
submit("fhir-import", async ({ resource }) => {
  const result = await (await api("/integrations/fhir/patients", { method: "POST", body: JSON.stringify(JSON.parse(resource)), json: true })).json();
  await showInvitation(result);
});
async function showInvitation(result) {
  const link = new URL("/patient", location.origin);
  link.hash = new URLSearchParams({ invitation: result.invitation }).toString();
  byId("invitation-link").value = link.href;
  byId("invitation-result").hidden = false;
  await loadWorkspace();
  status.textContent = "Invitation created. Send the activation URL to the patient.";
}
submit("upload", async ({ patient, title, image }) => {
  await api("/documents?" + new URLSearchParams({ patient, title }), { method: "POST", body: image });
  byId("upload").reset();
  await loadWorkspace();
  status.textContent = "Study saved. Review it before release.";
});

byId("signout").addEventListener("click", async () => {
  try {
    await api("/sessions", { method: "DELETE" });
  } catch (error) {
    status.textContent = error.message;
  } finally {
    location.reload();
  }
});

byId("refresh-workspace").addEventListener("click", async () => {
  try {
    await loadWorkspace();
    status.textContent = "Workspace refreshed.";
  } catch (error) {
    status.textContent = error.message;
  }
});

function action(label, handler) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary";
  button.textContent = label;
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await handler();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

async function openStudy(study, download) {
  const response = await api("/documents/" + study.id + "/image" + (download ? "?download=true" : ""));
  const file = await response.blob();
  const url = URL.createObjectURL(file);
  if (download) {
    const link = document.createElement("a");
    link.href = url;
    const extensions = { "image/png": "png", "image/jpeg": "jpg", "application/pdf": "pdf", "application/dicom": "dcm" };
    link.download = "study." + (extensions[file.type] || "bin");
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } else {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = url;
    byId("preview").src = url;
    byId("preview").hidden = false;
  }
  await loadWorkspace();
}

let latestWorkspace = { documents: [] };
let clinicSelf = "";

async function loadWorkspace() {
  const data = await (await api("/workspace")).json();
  latestWorkspace = data;
  byId("title").textContent = data.name;
  byId("portal").textContent = patientPage ? "Patient portal" : "Physician portal";
  byId("physician-tools").hidden = patientPage;
  for (const screen of document.querySelectorAll(".patient-screen")) screen.hidden = !patientPage;
  byId("privacy-panel").hidden = !patientPage;
  byId("workflow-editor").hidden = patientPage;
  if (!patientPage) {
    currentChart = data.chart;
    renderRoster(data.patients);
    updateChartAccess();
    byId("patient-record-ids").replaceChildren(...data.patients.map((row) => {
      const item = document.createElement("li");
      item.textContent = row.name + " · " + row.id;
      return item;
    }));
    const assignment = byId("assign-colleague");
    assignment.elements.namedItem("patient").replaceChildren(...data.patients.map((row) => new Option(row.name, row.id)));
    assignment.elements.namedItem("colleague").replaceChildren(...data.colleagues.map((row) => new Option(row.name, row.id)));
    byId("clinic-code").value = data.clinic_code;
    const requests = byId("registration-requests");
    requests.replaceChildren(...data.registration_requests.map((registration) => {
      const item = document.createElement("li");
      item.textContent = registration.name + " · " + registration.email;
      item.append(action("Approve and invite", async () => {
        const response = await api("/registration-requests/" + registration.id + "/approve", { method: "POST" });
        await showInvitation(await response.json());
      }));
      return item;
    }));
    if (!data.registration_requests.length) requests.textContent = "No registration requests awaiting review.";
  }
  byId("imaging-upload").hidden = patientPage || !currentChart;
  const selector = byId("upload").elements.namedItem("patient");
  selector.replaceChildren(...(currentChart ? [new Option(currentChart.name, currentChart.id)] : []));
  byId("upload").querySelector("button").disabled = !currentChart;
  const patientNames = new Map(data.patients.map((patient) => [patient.id, patient.name]));
  byId("documents").replaceChildren(...data.documents.map((study) => {
    const item = document.createElement("li");
    const title = document.createElement("strong");
    title.textContent = study.title;
    item.append(title);
    if (!patientPage) {
      const badge = document.createElement("span");
      badge.className = "badge " + (study.released ? "badge-success" : "badge-warning");
      badge.textContent = study.released ? "Released to patient" : "Draft · not visible to patient";
      item.append(" ", badge, document.createElement("br"), patientNames.get(study.patient) || "");
    }
    if (study.mime !== "application/pdf") item.append(action("View", () => openStudy(study, false)));
    if (patientPage || study.mime === "application/pdf") item.append(action("Download", () => openStudy(study, true)));
    if (!patientPage && study.can_release && !study.released) {
      item.append(confirmAction(item, "Release “" + study.title + "” to " + (patientNames.get(study.patient) || "the patient")
        + "? They will be notified and can view it in their portal.", "Release to patient", async () => {
        await api("/documents/" + study.id + "/release", { method: "POST" });
        await loadWorkspace();
        status.textContent = "Study released to the patient portal.";
      }));
    }
    if (!patientPage && study.can_release && study.released) {
      item.append(confirmAction(item, "Withdraw patient access to “" + study.title
        + "”? Future views are blocked; copies already downloaded cannot be recalled.", "Withdraw access", async () => {
        await api("/documents/" + study.id + "/release", { method: "DELETE" });
        await loadWorkspace();
        status.textContent = "Patient access withdrawn.";
      }));
    }
    return item;
  }));
  if (!data.documents.length) byId("documents").textContent = "No studies yet.";
  byId("events").replaceChildren(...data.events.map((event) => {
    const item = document.createElement("li");
    item.className = "timeline-item" + (event.action === "access-denied" ? " timeline-denied" : "");
    const what = document.createElement("strong");
    what.textContent = describeEvent(event, data.documents);
    const who = document.createElement("p");
    const when = new Date(event.timestamp * 1000).toLocaleString();
    who.textContent = event.actor_name + (!patientPage && event.patient_name ? " · Patient: " + event.patient_name : "")
      + " · " + when;
    item.append(what, who);
    return item;
  }));
  if (!data.events.length) byId("events").textContent = "No recent activity.";
  document.dispatchEvent(new CustomEvent("pilot-workspace", { detail: data }));
}
