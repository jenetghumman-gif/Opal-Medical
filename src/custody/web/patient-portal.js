// Patient portal screens: task-first views over the patient's own care record.
// Shared helpers (byId, api, action, activateWorkspace, jsonCall, carePath,
// questionnaire, clinicSelf, latestWorkspace, currentScreen) come from
// pilot.js and clinic.js, which load first.

const portal = {
  appointments: [], requests: [], messages: [], notifications: [], forms: [], responses: [], documents: [],
};
const PORTAL_KINDS = Object.keys(portal);
const VISIT_LABELS = { "in-person": "In person", video: "Video visit", phone: "Phone call" };
let careTeam = null;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svgIcon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "#i-" + name);
  svg.append(use);
  return svg;
}

function emptyState(list, text) {
  list.replaceChildren(el("li", "empty-state", text));
}

function relativeDay(seconds) {
  const days = Math.round((Date.now() / 1000 - seconds) / 86400);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return days + " days ago";
  return new Date(seconds * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

async function refreshPortal() {
  if (!patientPage || !clinicSelf) return;
  const results = await Promise.all(PORTAL_KINDS.map((kind) => jsonCall(carePath(clinicSelf, kind))));
  PORTAL_KINDS.forEach((kind, index) => { portal[kind] = results[index].records; });
  renderPortal();
}

function renderPortal() {
  renderHome();
  renderAppointments();
  renderMessages();
  renderImages();
  renderNotes();
  renderForms();
}

document.addEventListener("pilot-patient-ready", () => {
  refreshPortal().catch((error) => { status.textContent = error.message; });
});

for (const button of document.querySelectorAll("[data-go]")) {
  button.addEventListener("click", () => {
    activateWorkspace(button.dataset.go);
    if (button.hasAttribute("data-open-request")) showRequestForm();
  });
}

// ---- Appointments -------------------------------------------------------

const upcomingStates = ["scheduled", "held"];

function sortedAppointments() {
  const now = Date.now();
  const upcoming = portal.appointments
    .filter((row) => upcomingStates.includes(row.data.state) && new Date(row.data.starts) >= now)
    .sort((a, b) => new Date(a.data.starts) - new Date(b.data.starts));
  const past = portal.appointments.filter((row) => !upcoming.includes(row))
    .sort((a, b) => new Date(b.data.starts) - new Date(a.data.starts));
  return { upcoming, past };
}

const APPOINTMENT_STATUS = {
  scheduled: ["Confirmed", "badge-success"], held: ["Tentative", "badge-warning"],
  completed: ["Completed", "badge-neutral"], cancelled: ["Cancelled", "badge-danger"],
};

function appointmentItem(row) {
  const start = new Date(row.data.starts);
  const item = el("li", "appointment-item");
  const chip = el("div", "date-chip");
  chip.append(el("span", "date-chip-month", start.toLocaleDateString(undefined, { month: "short" })),
    el("span", "date-chip-day", String(start.getDate())));
  const body = el("div", "appointment-body");
  body.append(el("strong", "", row.data.title),
    el("span", "", start.toLocaleString(undefined, { weekday: "long", hour: "numeric", minute: "2-digit" })));
  const [label, tone] = APPOINTMENT_STATUS[row.data.state] || [row.data.state, "badge-neutral"];
  item.append(chip, body, el("span", "badge " + tone, label));
  return item;
}

function requestItem(row) {
  const item = el("li", "request-item request-" + row.data.state);
  const head = el("div", "request-head");
  const labels = { pending: ["Waiting for the clinic", "badge-warning"], booked: ["Booked", "badge-success"],
    declined: ["Clinic replied", "badge-neutral"] };
  const [label, tone] = labels[row.data.state] || [row.data.state, "badge-neutral"];
  head.append(el("strong", "", row.data.title), el("span", "badge " + tone, label));
  const details = [VISIT_LABELS[row.data.answers?.visit_type], row.data.answers?.availability,
    "Sent " + relativeDay(row.updated).toLowerCase()].filter(Boolean).join(" · ");
  item.append(head, el("p", "", details));
  if (row.data.reply) item.append(el("p", "request-reply", "Clinic: " + row.data.reply));
  return item;
}

function renderAppointments() {
  const { upcoming, past } = sortedAppointments();
  const upcomingList = byId("appointments-upcoming");
  upcomingList.replaceChildren(...upcoming.map(appointmentItem));
  if (!upcoming.length) emptyState(upcomingList, "No upcoming appointments. Use Request an appointment to ask for one.");
  const pastList = byId("appointments-past");
  pastList.replaceChildren(...past.slice(0, 10).map(appointmentItem));
  if (!past.length) emptyState(pastList, "No past visits yet.");
  const requests = [...portal.requests].sort((a, b) => b.updated - a.updated);
  const requestList = byId("appointments-requests");
  requestList.replaceChildren(...requests.map(requestItem));
  if (!requests.length) emptyState(requestList, "You haven’t requested any appointments.");
}

function showRequestForm() {
  byId("request-form").hidden = false;
  byId("request-form").elements.namedItem("title").focus();
}

byId("request-toggle").addEventListener("click", showRequestForm);
byId("request-cancel").addEventListener("click", () => {
  byId("request-form").reset();
  byId("request-form").hidden = true;
});
byId("request-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const fields = Object.fromEntries(new FormData(form));
  const button = event.submitter;
  button.disabled = true;
  try {
    await jsonCall(carePath(clinicSelf, "requests"), "POST", {
      title: fields.title, text: fields.text,
      answers: { visit_type: fields.visit_type, availability: fields.availability },
    });
    form.reset();
    form.hidden = true;
    await refreshPortal();
    status.textContent = "Request sent. The clinic will reply here and on your Home page.";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

// ---- Home ---------------------------------------------------------------

function renderHome() {
  const hour = new Date().getHours();
  const first = (latestWorkspace.name || "").split(" ")[0];
  byId("welcome-greeting").textContent = (hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening")
    + (first ? ", " + first : "");
  const { upcoming } = sortedAppointments();
  const outstanding = outstandingForms();
  const newImages = latestWorkspace.documents.length;
  byId("welcome-name").textContent = upcoming.length ? "Your next visit is coming up" : "You’re all set";
  byId("welcome-summary").textContent = [
    outstanding.length ? outstanding.length + " form" + (outstanding.length > 1 ? "s" : "") + " to complete" : "No forms waiting",
    newImages ? newImages + " image" + (newImages > 1 ? "s or reports" : " or report") + " available" : "",
  ].filter(Boolean).join(" · ");
  const next = byId("welcome-next");
  next.replaceChildren();
  if (upcoming[0]) {
    const start = new Date(upcoming[0].data.starts);
    next.append(el("span", "welcome-next-label", "Next appointment"),
      el("strong", "welcome-next-date", start.toLocaleDateString(undefined, { weekday: "short", month: "long", day: "numeric" })),
      el("span", "", start.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" }) + " · " + upcoming[0].data.title));
  } else {
    next.append(el("span", "welcome-next-label", "No visits booked"), el("strong", "welcome-next-date", "Need to be seen?"),
      el("span", "", "Request an appointment below."));
  }
  byId("qa-images").textContent = newImages ? newImages + " available" : "Nothing released yet";
  byId("qa-forms").textContent = outstanding.length ? outstanding.length + " to complete" : "All caught up";
  const appointments = byId("home-appointments");
  appointments.replaceChildren(...upcoming.slice(0, 3).map(appointmentItem));
  if (!upcoming.length) emptyState(appointments, "No upcoming appointments.");
  const updates = byId("home-updates");
  updates.replaceChildren(...portal.notifications.slice(0, 6).map((row) => {
    const item = el("li", "update-item");
    item.append(el("span", "update-dot"), el("span", "", row.data.title), el("time", "", relativeDay(row.updated)));
    return item;
  }));
  if (!portal.notifications.length) emptyState(updates, "No updates yet.");
}

// ---- Messages -----------------------------------------------------------

async function loadCareTeam() {
  if (careTeam) return careTeam;
  careTeam = (await (await api("/me/care-team")).json()).care_team;
  return careTeam;
}

function initials(name) {
  return name.replace(/^Dr\.?\s+/, "").split(/\s+/).map((part) => part[0]).join("").slice(0, 2).toUpperCase();
}

function renderMessages() {
  const thread = byId("message-thread");
  const messages = [...portal.messages].reverse();
  thread.replaceChildren(...messages.map((row) => {
    const mine = row.actor === clinicSelf;
    const item = el("li", "bubble " + (mine ? "bubble-mine" : "bubble-team"));
    item.append(el("span", "bubble-meta", (mine ? "You" : "Care team") + " · " + relativeDay(row.updated)),
      el("strong", "", row.data.title), el("p", "", row.data.text || ""));
    return item;
  }));
  if (!messages.length) emptyState(thread, "No messages yet. Start a conversation below.");
  loadCareTeam().then((team) => {
    byId("care-team").replaceChildren(el("span", "care-team-label", "Your care team"), ...team.map((member) => {
      const chip = el("span", "team-chip");
      chip.append(el("span", "avatar", initials(member.name)), el("span", "", member.name + " · " + member.clinic));
      return chip;
    }));
  }).catch(() => {});
}

byId("message-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = event.submitter;
  button.disabled = true;
  try {
    await jsonCall(carePath(clinicSelf, "messages"), "POST", Object.fromEntries(new FormData(form)));
    form.reset();
    await refreshPortal();
    byId("message-thread").lastElementChild?.scrollIntoView({ block: "nearest" });
    status.textContent = "Message sent to your care team.";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

// ---- Images & reports ---------------------------------------------------

async function fetchStudy(study, download) {
  const response = await api("/documents/" + encodeURIComponent(study.id) + "/image" + (download ? "?download=true" : ""));
  return response.blob();
}

function renderImages() {
  const gallery = byId("image-gallery");
  gallery.replaceChildren(...latestWorkspace.documents.map((study, index) => {
    const pdf = study.mime === "application/pdf";
    const card = el("li", "gallery-card");
    const art = el("div", "gallery-art gallery-art-" + (pdf ? "report" : ["a", "b", "c"][index % 3]));
    art.append(svgIcon(pdf ? "note" : "image"));
    const body = el("div", "gallery-body");
    body.append(el("strong", "", study.title), el("span", "", pdf ? "Report · PDF" : "Image"));
    const actions = el("div", "gallery-actions");
    if (!pdf) {
      actions.append(action("View", async () => {
        const url = URL.createObjectURL(await fetchStudy(study, false));
        const image = byId("viewer-image");
        image.onload = () => URL.revokeObjectURL(url);
        image.src = url;
        image.alt = study.title;
        byId("viewer-title").textContent = study.title;
        byId("viewer").showModal();
      }));
    }
    actions.append(action("Download", async () => {
      const url = URL.createObjectURL(await fetchStudy(study, true));
      const link = document.createElement("a");
      link.href = url;
      link.download = study.title.replace(/[^\w .-]+/g, "").trim() + (pdf ? ".pdf" : "");
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }));
    body.append(actions);
    card.append(art, body);
    return card;
  }));
  if (!latestWorkspace.documents.length) emptyState(gallery, "Nothing has been released to you yet.");
}

// ---- Notes & referrals --------------------------------------------------

function renderNotes() {
  const list = byId("shared-notes");
  list.replaceChildren(...portal.documents.map((row) => {
    const card = el("li", "note-card");
    const head = el("div", "note-head");
    head.append(el("span", "badge " + (row.data.reference ? "badge-success" : "badge-neutral"),
      row.data.reference ? "Shared note" : "Letter"), el("time", "", relativeDay(row.updated)));
    card.append(head, el("h3", "", row.data.title), el("p", "note-text", row.data.text || ""));
    return card;
  }));
  if (!portal.documents.length) emptyState(list, "No notes have been shared with you yet.");
}

// ---- Forms --------------------------------------------------------------

function outstandingForms() {
  const answered = new Set(portal.responses.map((row) => row.data.reference));
  return portal.forms.filter((row) => !answered.has(row.id));
}

function renderForms() {
  const todo = byId("forms-todo");
  const outstanding = outstandingForms();
  todo.replaceChildren(...outstanding.map((row) => {
    const card = el("article", "form-card");
    card.append(el("h3", "", row.data.title), questionnaire(clinicSelf, row));
    return card;
  }));
  if (!outstanding.length) todo.replaceChildren(el("p", "empty-state", "You’re all caught up. New forms will appear here."));
  const done = byId("forms-done");
  done.replaceChildren(...portal.responses.map((row) => {
    const item = el("li", "done-item");
    item.append(svgIcon("form"), el("span", "", row.data.title), el("time", "", "Submitted " + relativeDay(row.updated).toLowerCase()));
    return item;
  }));
  if (!portal.responses.length) emptyState(done, "No completed forms yet.");
}
