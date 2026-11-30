const uploadStudy = document.querySelector("#upload-study");
const revokeStudy = document.querySelector("#revoke-study");
const shareStatus = document.querySelector("#share-status");
const shareResult = document.querySelector("#share-result");
const patientLink = document.querySelector("#patient-link");
const openLink = document.querySelector("#open-link");
const linkState = document.querySelector("#link-state");
const activeLink = document.querySelector("#active-link");
const revokeCurrent = document.querySelector("#revoke-current");
const earlierLinkStatus = document.querySelector("#earlier-link-status");
const passcode = uploadStudy.elements.namedItem("passcode");
const shareId = revokeStudy.elements.namedItem("shareId");
const providerEvent = document.querySelector("#provider-event");
const workflowStatus = document.querySelector("#workflow-status");
const workflowRuns = document.querySelector("#workflow-runs");
let displayedShare;

async function shareRequest(path, options) {
  const response = await fetch(path, {
    ...options,
    headers: { ...options?.headers, Authorization: `Bearer ${passcode.value}` },
    cache: "no-store",
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new Error(typeof result.detail === "string" ? result.detail : "The request failed. Check the form and try again.");
  }
  return response;
}

uploadStudy.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = uploadStudy.querySelector("button");
  const fields = new FormData(uploadStudy);
  submit.disabled = true;
  shareStatus.textContent = "Uploading image…";
  try {
    const params = new URLSearchParams({ label: fields.get("label") });
    const response = await shareRequest(`/shares?${params}`, {
      method: "POST",
      body: fields.get("image"),
    });
    const grant = await response.json();
    studyLabels.set(grant.id, grant.label);
    const url = new URL("/view", window.location.origin);
    url.hash = new URLSearchParams({ id: grant.id, token: grant.token }).toString();
    patientLink.value = url.href;
    openLink.href = url.href;
    displayedShare = grant.id;
    document.querySelector("#patient-link-title").textContent = grant.label;
    linkState.textContent = `Link expires ${new Date(grant.expires_at * 1000).toLocaleString()}.`;
    activeLink.hidden = false;
    shareId.value = grant.id;
    providerEvent.elements.namedItem("workflowShareId").value = grant.id;
    shareResult.hidden = false;
    shareStatus.textContent = "Patient link created.";
    await loadActivity();
  } catch (error) {
    shareStatus.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
});

async function loadWorkflowRuns() {
  const response = await shareRequest("/workflows");
  const { runs } = await response.json();
  workflowRuns.replaceChildren(...runs.map((run) => {
    const item = document.createElement("li");
    const heading = document.createElement("strong");
    heading.textContent = `${run.event_id} · ${run.state}`;
    const detail = document.createElement("p");
    detail.textContent = run.reason;
    const metadata = document.createElement("p");
    metadata.textContent = `${new Date(run.updated_at * 1000).toLocaleString()} · Share ${run.study_id}`;
    item.append(heading, detail, metadata);
    return item;
  }));
  return runs.length;
}

async function updateWorkflows(button, operation) {
  if (!passcode.reportValidity()) return;
  button.disabled = true;
  workflowStatus.textContent = "Checking workflow state…";
  try {
    workflowStatus.textContent = await operation();
  } catch (error) {
    workflowStatus.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

providerEvent.addEventListener("submit", (event) => {
  event.preventDefault();
  const fields = new FormData(providerEvent);
  updateWorkflows(event.submitter, async () => {
    const response = await shareRequest("/integrations/provider/study-ready", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event_id: fields.get("eventId"), share_id: fields.get("workflowShareId") }),
    });
    const run = await response.json();
    await loadWorkflowRuns();
    return `${run.state} · ${run.reason}`;
  });
});

document.querySelector("#refresh-workflows").addEventListener("click", (event) => {
  updateWorkflows(event.currentTarget, async () => {
    const count = await loadWorkflowRuns();
    return count ? `Loaded ${count} recent runs.` : "No workflow runs yet.";
  });
});

revokeStudy.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = revokeStudy.querySelector("button");
  await revokeLink(shareId.value, submit, earlierLinkStatus);
});

revokeCurrent.addEventListener("click", () => {
  revokeLink(displayedShare, revokeCurrent, shareStatus);
});

async function revokeLink(id, submit, status) {
  if (!passcode.reportValidity()) return;
  submit.disabled = true;
  status.textContent = "Revoking access…";
  try {
    await shareRequest(`/shares/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (id === displayedShare) {
      activeLink.hidden = true;
      linkState.textContent = "Access revoked. The patient link can no longer open the study.";
      patientLink.value = "";
      openLink.removeAttribute("href");
    }
    status.textContent = "Patient link revoked.";
    await loadActivity();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
}

document.querySelector("#copy-link").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(patientLink.value);
    shareStatus.textContent = "Patient link copied.";
  } catch {
    patientLink.select();
    shareStatus.textContent = "Copy the selected patient link.";
  }
});
