const byId = (id) => document.getElementById(id);
const patientPage = location.pathname === "/patient";
const status = byId("status");
let session = "";
let previewUrl;

if (patientPage) {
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
  const result = await (await api("/sessions", { method: "POST", body: JSON.stringify(fields), json: true })).json();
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
}

submit("signin", signIn);
submit("register", async (fields) => {
  await api("/physicians", { method: "POST", body: JSON.stringify(fields), json: true });
  byId("register").reset();
  await signIn({ email: fields.email, password: fields.password });
});
submit("activate", async (fields) => {
  await api("/patients/activate", { method: "POST", body: JSON.stringify(fields), json: true });
  byId("activate").reset();
  await signIn({ email: fields.email, password: fields.password });
});
submit("request-account", async (fields) => {
  await api("/registration-requests", { method: "POST", body: JSON.stringify(fields), json: true });
  byId("request-account").reset();
  status.textContent = "Registration request sent. Your clinic will review it.";
});
submit("invite", async (fields) => {
  const result = await (await api("/patients", { method: "POST", body: JSON.stringify(fields), json: true })).json();
  byId("invite").reset();
  await showInvitation(result);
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

async function loadWorkspace() {
  const data = await (await api("/workspace")).json();
  byId("title").textContent = data.name;
  byId("portal").textContent = patientPage ? "Patient portal" : "Physician portal";
  byId("physician-tools").hidden = patientPage;
  if (!patientPage) {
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
  const selector = byId("upload").elements.namedItem("patient");
  selector.replaceChildren(...data.patients.map((patient) => new Option(patient.name, patient.id)));
  byId("upload").querySelector("button").disabled = !data.patients.length;
  const patientNames = new Map(data.patients.map((patient) => [patient.id, patient.name]));
  byId("documents").replaceChildren(...data.documents.map((study) => {
    const item = document.createElement("li");
    item.textContent = patientPage ? study.title : study.title + " · " + patientNames.get(study.patient) + (study.released ? " · Released" : " · Draft");
    if (study.mime !== "application/pdf") item.append(action("View", () => openStudy(study, false)));
    if (patientPage || study.mime === "application/pdf") item.append(action("Download", () => openStudy(study, true)));
    if (!patientPage && !study.released) {
      item.append(action("Release to patient", async () => {
        await api("/documents/" + study.id + "/release", { method: "POST" });
        await loadWorkspace();
        status.textContent = "Study released to the patient portal.";
      }));
    }
    if (!patientPage && study.released) {
      item.append(action("Withdraw access", async () => {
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
    const study = data.documents.find((row) => row.id === event.resource);
    item.textContent = event.action.replaceAll("-", " ") + (study ? " · " + study.title : "")
      + " · " + new Date(event.timestamp * 1000).toLocaleString();
    return item;
  }));
  if (!data.events.length) byId("events").textContent = "No recent activity.";
  document.dispatchEvent(new CustomEvent("pilot-workspace", { detail: data }));
}
