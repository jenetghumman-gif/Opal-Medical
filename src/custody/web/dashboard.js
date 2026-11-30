const entries = document.querySelector("#entries");
const activityStatus = document.querySelector("#activity-status");
const refresh = document.querySelector("#refresh");
const record = document.querySelector("#record");
const recordStatus = document.querySelector("#record-status");
const dialog = document.querySelector("#receipt");
const receiptStatus = document.querySelector("#receipt-status");
const receiptData = document.querySelector("#receipt-data");
const download = document.querySelector("#download");
let activityRequest = 0;
let receiptRequest = 0;

async function request(path, options) {
  const response = await fetch(path, { cache: "no-store", ...options });
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.json();
}

const activityLabels = {
  "image-shared": "Patient link created",
  "view-allowed": "Image opened with patient link",
  "view-denied": "Access denied",
  "share-revoked": "Patient link revoked",
};

const studyLabels = new Map();

function entryRow(entry) {
  const row = document.createElement("tr");
  const study = row.insertCell();
  const label = studyLabels.get(entry.study);
  study.textContent = label || (entry.study === "unknown" ? "Unknown study" : entry.study);
  if (label) {
    const reference = document.createElement("span");
    reference.textContent = entry.study;
    study.append(reference);
  }
  const activity = row.insertCell();
  const action = document.createElement("span");
  action.textContent = entry.actor;
  const description = Object.hasOwn(activityLabels, entry.action)
    ? activityLabels[entry.action] : entry.action;
  activity.append(description, action);
  row.insertCell().textContent = new Date(entry.ts * 1000).toLocaleString();
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary";
  button.textContent = "View";
  button.setAttribute("aria-label", `View receipt ${entry.index} for ${entry.study}`);
  button.addEventListener("click", () => showReceipt(entry.index));
  row.insertCell().append(button);
  return row;
}

async function loadActivity() {
  const current = ++activityRequest;
  refresh.disabled = true;
  activityStatus.textContent = "Loading activity…";
  try {
    const data = await request("/entries");
    if (current !== activityRequest) return;
    const { size, root } = data.tree_head;
    document.querySelector("#count").textContent = `${size} ${size === 1 ? "entry" : "entries"}`;
    document.querySelector("#root").textContent = root;
    entries.replaceChildren(...data.entries.map(entryRow));
    entries.closest(".table-wrap").hidden = data.entries.length === 0;
    activityStatus.textContent = data.entries.length
      ? `Showing ${data.entries.length} of ${size} entries.`
      : "No access events recorded yet.";
  } catch (error) {
    if (current !== activityRequest) return;
    entries.closest(".table-wrap").hidden = true;
    document.querySelector("#count").textContent = "Unavailable";
    document.querySelector("#root").textContent = "Unavailable";
    activityStatus.textContent = "Could not load activity. Use Refresh to try again.";
  } finally {
    if (current === activityRequest) refresh.disabled = false;
  }
}

async function showReceipt(index) {
  const current = ++receiptRequest;
  receiptStatus.textContent = "Loading receipt…";
  receiptData.hidden = true;
  download.hidden = true;
  dialog.showModal();
  try {
    const data = await request(`/receipts/${index}/verification`);
    if (current !== receiptRequest || !dialog.open) return;
    receiptStatus.textContent = data.verified
      ? "Server verified the inclusion proof and tree-head signature."
      : "Server verification failed.";
    receiptData.textContent = JSON.stringify(data.receipt, null, 2);
    receiptData.hidden = false;
    download.hidden = false;
    download.onclick = () => {
      const url = URL.createObjectURL(new Blob([receiptData.textContent], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `custody-receipt-${index}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
  } catch (error) {
    if (current === receiptRequest && dialog.open) {
      receiptStatus.textContent = "Could not load this receipt. Close and reopen it to try again.";
    }
  }
}

record.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = record.querySelector("button");
  const fields = Object.fromEntries(new FormData(record));
  for (const name of Object.keys(fields)) {
    fields[name] = fields[name].trim();
    if (!fields[name]) {
      recordStatus.textContent = "Fill in the actor, action and study.";
      record.elements.namedItem(name).focus();
      return;
    }
  }

  submit.disabled = true;
  recordStatus.textContent = "Recording access…";
  try {
    await request("/entries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    });
    record.reset();
    recordStatus.textContent = "Access recorded.";
    await loadActivity();
  } catch (error) {
    recordStatus.textContent = "Could not confirm the access was recorded. Refresh the log before retrying.";
  } finally {
    submit.disabled = false;
  }
});

refresh.addEventListener("click", loadActivity);
loadActivity();
