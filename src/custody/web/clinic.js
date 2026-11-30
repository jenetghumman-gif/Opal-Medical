const clinicPicker = byId("clinic-patient");
const clinicModule = byId("clinic-module");
const clinicEditor = byId("clinic-editor");
const clinicStatus = byId("clinic-status");
const clinicList = byId("clinic-records");
const calendar = byId("clinic-calendar");
let calendarMonth = new Date();
let clinicMember;
let moduleRequest = 0;
const modules = {
  appointments: "Appointments", profile: "Profile and preferences", notes: "Clinical notes",
  documents: "Reports and referrals", forms: "Questionnaires", responses: "Questionnaire responses",
  messages: "Messages", tasks: "Review tasks", notifications: "Notifications", requests: "Appointment requests",
};

async function jsonCall(path, method, body) {
  return (await api(path, { method, json: body !== undefined, body: JSON.stringify(body) })).json();
}

document.addEventListener("pilot-workspace", async () => {
  try {
    const { member } = await jsonCall("/care");
    const previousModule = clinicModule.value;
    clinicMember = member;
    clinicSelf = patientPage ? member : "";
    if (patientPage) document.dispatchEvent(new CustomEvent("pilot-patient-ready"));
    updatePatientPicker();
    byId("clinic-summary").hidden = patientPage;
    if (!patientPage) await loadMetrics();
    clinicModule.replaceChildren(...Object.entries(modules)
      .filter(([key]) => !patientPage || !["notes", "tasks"].includes(key))
      .map(([key, label]) => new Option(label, key)));
    const selected = document.querySelector(".workspace-navigation [aria-current='page']");
    if (selected?.dataset.module) clinicModule.value = selected.dataset.module;
    else if (previousModule) clinicModule.value = previousModule;
    await loadClinic();
  } catch (error) {
    clinicStatus.textContent = error.message;
  }
});

function visitItem(visit) {
  const item = document.createElement("li");
  const when = document.createElement("time");
  when.dateTime = visit.starts;
  when.textContent = new Date(visit.starts).toLocaleString(undefined,
    { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const who = document.createElement("strong");
  who.textContent = visit.patient_name;
  const what = document.createElement("span");
  what.textContent = visit.title;
  item.append(when, who, what);
  if (visit.state === "held") {
    const badge = document.createElement("span");
    badge.className = "badge badge-warning";
    badge.textContent = "Tentative";
    item.append(badge);
  }
  return item;
}

function upcoming(appointments) {
  const now = Date.now();
  return appointments.filter((visit) => ["scheduled", "held"].includes(visit.state)
    && new Date(visit.starts).getTime() >= now);
}

function requestCard(request, respond) {
  const item = document.createElement("li");
  const head = document.createElement("div");
  const who = document.createElement("strong");
  who.textContent = request.patient_name ? request.patient_name + " \u00b7 " + request.reason : request.reason;
  const badge = document.createElement("span");
  badge.className = "badge badge-warning";
  badge.textContent = request.visit_type;
  head.append(who, badge);
  const detail = document.createElement("p");
  detail.textContent = [request.availability && "Available: " + request.availability, request.details]
    .filter(Boolean).join(" \u00b7 ");
  item.append(head, detail);
  if (respond) item.append(respond);
  return item;
}

async function loadRequestInbox() {
  const { requests } = await jsonCall("/appointment-requests");
  const inbox = byId("overview-requests");
  inbox.replaceChildren(...requests.map((request) => requestCard(request, action("Open chart to book", async () => {
    await openChart({ record_id: request.patient, purpose: "appointment" });
    activateWorkspace("schedule");
  }))));
  if (!requests.length) inbox.textContent = "No requests waiting.";
}

function bookingForm(patient, row) {
  const form = document.createElement("form");
  form.className = "booking-form";
  const local = new Date(Date.now() + 2 * 86400000);
  local.setHours(10, 0, 0, 0);
  const value = new Date(local.getTime() - local.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  form.append(input("Appointment time", "starts", "datetime-local", value), input("Visit title", "title", "text", row.data.title),
    input("Message to patient (optional)", "message"));
  form.elements.namedItem("starts").required = true;
  const book = document.createElement("button");
  book.textContent = "Book appointment";
  book.value = "book";
  const decline = document.createElement("button");
  decline.textContent = "Decline with message";
  decline.value = "decline";
  decline.className = "secondary";
  form.append(book, decline);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fields = Object.fromEntries(new FormData(form));
    try {
      await jsonCall(carePath(patient, "requests") + "/" + encodeURIComponent(row.id) + "/respond", "POST", {
        decision: event.submitter.value, starts: fields.starts ? new Date(fields.starts).toISOString() : "",
        title: fields.title, message: fields.message,
      });
      await Promise.all([loadClinic(), loadMetrics()]);
      status.textContent = event.submitter.value === "book" ? "Booked. The patient has been notified." : "Reply sent to the patient.";
    } catch (error) {
      clinicStatus.textContent = error.message;
    }
  });
  return form;
}

async function renderChartRequests(patient, current) {
  const box = byId("chart-requests");
  box.hidden = true;
  if (patientPage || !patient || clinicModule.value !== "appointments") return;
  const { records } = await jsonCall(carePath(patient, "requests"));
  if (current !== moduleRequest) return;
  const pending = records.filter((row) => row.data.state === "pending");
  box.replaceChildren(...pending.map((row) => requestCard({
    reason: row.data.title, visit_type: VISIT_NAMES[row.data.answers.visit_type] || row.data.answers.visit_type,
    availability: row.data.answers.availability, details: row.data.text,
  }, bookingForm(patient, row))));
  box.hidden = !pending.length;
}

const VISIT_NAMES = { "in-person": "In person", video: "Video visit", phone: "Phone call" };

async function loadMetrics() {
  loadRequestInbox().catch(() => {});
  const { appointments } = await jsonCall("/schedule");
  const next = upcoming(appointments).slice(0, 6);
  byId("overview-schedule").replaceChildren(...next.map(visitItem));
  if (!next.length) byId("overview-schedule").textContent = "No upcoming visits.";
  const data = await jsonCall("/clinic-metrics");
  const metrics = {
    "Appointment requests": data.requests,
    "Upcoming appointments": data.upcoming,
    "Questionnaires completed": data.completed + " / " + data.assigned,
    "Open review tasks": data.tasks,
    "Messages": data.messages,
    "Workflow steps needing approval": data.workflow_states.approval || 0,
    "Failed workflow steps": data.workflow_states["dead-letter"] || 0,
  };
  const attention = new Set(["Appointment requests", "Workflow steps needing approval", "Failed workflow steps", "Open review tasks"]);
  byId("clinic-metrics").replaceChildren(...Object.entries(metrics).map(([name, value]) => {
    const card = document.createElement("div");
    card.className = "summary-card" + (attention.has(name) && Number(value) > 0 ? " summary-card-attention" : "");
    const label = document.createElement("dt");
    label.textContent = name;
    const count = document.createElement("dd");
    count.className = "summary-value";
    count.textContent = value;
    card.append(label, count);
    return card;
  }));
}

document.addEventListener("pilot-automations", () => loadWorkflowHistory());

function updatePatientPicker() {
  const options = patientPage ? [new Option("My record", clinicMember)]
    : currentChart ? [new Option(currentChart.name, currentChart.id)] : [];
  clinicPicker.replaceChildren(...options);
}

byId("fhir-import").elements.namedItem("resource").value = JSON.stringify({
  resourceType: "Patient", active: true, name: [{ given: ["Demo"], family: "Patient" }],
  telecom: [{ system: "email", value: "fhir-patient@example.test" }],
}, null, 2);

clinicPicker.addEventListener("change", loadClinic);
clinicModule.addEventListener("change", loadClinic);
document.addEventListener("pilot-screen", ({ detail }) => {
  if (!detail.module) return;
  byId("clinic-heading").textContent = detail.screen === "care" ? "Care records"
    : detail.screen === "schedule" ? "Schedule & requests"
    : detail.screen === "notes" ? "Medical notes"
    : detail.screen === "reports" ? "Shared notes & referrals" : "Notifications";
  byId("clinic-module-label").hidden = detail.screen !== "care";
  if (clinicModule.options.length) {
    clinicModule.value = detail.module;
    loadClinic();
  }
});

function input(label, name, type = "text", value = "") {
  const wrapper = document.createElement("label");
  const element = type === "textarea" ? document.createElement("textarea") : document.createElement("input");
  if (type !== "textarea") element.type = type;
  element.name = name;
  if (type === "checkbox") element.checked = value;
  else element.value = value;
  wrapper.append(label, element);
  return wrapper;
}

function carePath(patient, kind) {
  return "/care/" + encodeURIComponent(patient) + "/" + kind;
}

function recordEditor(patient, kind, row) {
  const form = document.createElement("form");
  const names = { appointments: "Appointment title", notes: "Note title", forms: "Questionnaire title",
    documents: "Document title", messages: "Subject", tasks: "Task title", profile: "Preference or consent" };
  form.append(input(names[kind], "title", "text", row?.data.title));
  form.elements.namedItem("title").required = true;
  const description = { messages: "Message", forms: "Questions (JSON)", profile: "Details", documents: "Report or referral text" };
  if (kind !== "appointments") form.append(input(description[kind] || "Details", "text", "textarea", row?.data.text));
  if (kind === "appointments") {
    const date = row ? new Date(row.data.starts) : null;
    const current = date ? new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "";
    form.append(input("Start time (local)", "starts", "datetime-local", current));
    form.elements.namedItem("starts").required = true;
    const label = document.createElement("label");
    const state = document.createElement("select");
    state.name = "state";
    state.append(new Option("Confirmed appointment", "scheduled"), new Option("Tentative hold", "held"));
    state.value = row?.data.state === "held" ? "held" : "scheduled";
    label.append("Booking status", state);
    form.append(label);
  }
  if (kind === "forms") {
    form.elements.namedItem("text").value = JSON.stringify([
      { id: "rating", label: "Discomfort from 0 to 10", type: "rating", required: true },
      { id: "notes", label: "Additional comments", type: "text" },
    ], null, 2);
  }
  const button = document.createElement("button");
  button.textContent = row ? "Reschedule appointment" : "Save " + (kind === "forms" ? "and assign questionnaire" : "record");
  form.append(button);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    try {
      if (kind === "appointments") {
        data.starts = new Date(data.starts).toISOString();
        if (row) data.reference = row.id;
      }
      if (kind === "forms") {
        data.fields = JSON.parse(data.text);
        data.text = "";
      }
      await jsonCall(carePath(patient, kind), "POST", data);
      await loadClinic();
      clinicStatus.textContent = "Saved.";
    } catch (error) {
      clinicStatus.textContent = error.message;
    }
  });
  return form;
}

function questionnaire(patient, row) {
  const form = document.createElement("form");
  const readers = new Map();
  for (const field of row.data.fields || []) {
    let layer;
    if (field.type === "choice") {
      layer = document.createElement("label");
      const select = document.createElement("select");
      select.name = field.id;
      select.append(new Option("Choose an answer", ""), ...field.options.map((value) => new Option(value, value)));
      layer.append(field.label, select);
    } else {
      const types = { checkbox: "checkbox", consent: "checkbox", rating: "number", number: "number" };
      layer = input(field.label, field.id, types[field.type] || "text");
    }
    const element = layer.lastElementChild;
    if (field.type === "rating") {
      element.min = 0;
      element.max = 10;
    }
    readers.set(field.id, { layer, element, field });
    form.append(layer);
  }
  function answers() {
    const result = {};
    for (const [key, { layer, element, field }] of readers) {
      const show = !field.when || result[field.when.field] === field.when.equals;
      layer.hidden = !show;
      element.required = Boolean(show && field.required && field.type !== "checkbox");
      if (!show) continue;
      if (element.type === "checkbox") result[key] = element.checked;
      else if (element.value !== "") result[key] = element.type === "number" ? element.valueAsNumber : element.value;
    }
    return result;
  }
  form.addEventListener("input", answers);
  answers();
  const button = document.createElement("button");
  button.textContent = "Submit questionnaire";
  form.append(button);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    try {
      await jsonCall(carePath(patient, "responses"), "POST", { title: row.data.title, reference: row.id, answers: answers() });
      clinicStatus.textContent = "Questionnaire submitted for review.";
      status.textContent = "Thanks — your answers were sent to your care team.";
      if (patientPage) document.dispatchEvent(new CustomEvent("pilot-patient-ready"));
      else await loadClinic();
    } catch (error) {
      clinicStatus.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  return form;
}

function renderCalendar(rows, focusedControl) {
  const year = calendarMonth.getFullYear();
  const month = calendarMonth.getMonth();
  const today = new Date();
  const toolbar = document.createElement("div");
  toolbar.className = "calendar-toolbar";
  const title = document.createElement("div");
  const heading = document.createElement("h3");
  heading.id = "calendar-heading";
  heading.textContent = calendarMonth.toLocaleDateString(undefined, { month: "long", year: "numeric" });
  heading.setAttribute("aria-live", "polite");
  const label = document.createElement("p");
  label.textContent = "Appointment calendar";
  title.append(label, heading);
  const controls = document.createElement("div");
  controls.className = "calendar-controls";
  for (const [name, date] of [
    ["Previous", new Date(year, month - 1, 1)],
    ["Today", today],
    ["Next", new Date(year, month + 1, 1)],
  ]) {
    const button = action(name, () => {
      calendarMonth = date;
      renderCalendar(rows, name);
    });
    if (name !== "Today") button.setAttribute("aria-label", name + " month");
    controls.append(button);
  }
  toolbar.append(title, controls);
  const grid = document.createElement("div");
  grid.className = "calendar-grid";
  for (const weekday of ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]) {
    const header = document.createElement("strong");
    header.textContent = weekday;
    grid.append(header);
  }
  const visitsByDay = new Map();
  for (const { data } of rows) {
    const date = new Date(data.starts);
    if (data.state === "cancelled" || date.getFullYear() !== year || date.getMonth() !== month) continue;
    const day = date.getDate();
    if (!visitsByDay.has(day)) visitsByDay.set(day, []);
    visitsByDay.get(day).push({ date, title: data.title, state: data.state });
  }
  const first = new Date(year, month, 1).getDay();
  const days = new Date(year, month + 1, 0).getDate();
  const slots = Math.ceil((first + days) / 7) * 7;
  for (let index = 0; index < slots; index += 1) {
    const day = index - first + 1;
    const cell = document.createElement("div");
    cell.className = "calendar-day";
    grid.append(cell);
    if (day < 1 || day > days) {
      cell.classList.add("calendar-day-outside");
      cell.setAttribute("aria-hidden", "true");
      continue;
    }
    const number = document.createElement("span");
    number.className = "calendar-date";
    number.textContent = day;
    if (year === today.getFullYear() && month === today.getMonth() && day === today.getDate()) {
      cell.classList.add("calendar-day-today");
      number.setAttribute("aria-current", "date");
    }
    cell.append(number);
    const visits = visitsByDay.get(day) || [];
    for (const { date, title: visitTitle, state } of visits.sort((a, b) => a.date - b.date)) {
      const visit = document.createElement("p");
      visit.className = "calendar-visit";
      if (state === "held") visit.classList.add("calendar-hold");
      const time = document.createElement("time");
      time.dateTime = date.toISOString();
      time.textContent = date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
      visit.append(time, document.createTextNode(state === "held" ? "Tentative · " + visitTitle : visitTitle));
      cell.append(visit);
    }
  }
  const scroll = document.createElement("div");
  scroll.className = "calendar-scroll";
  scroll.setAttribute("role", "region");
  scroll.setAttribute("aria-labelledby", heading.id);
  scroll.tabIndex = 0;
  scroll.append(grid);
  calendar.replaceChildren(toolbar, scroll);
  calendar.hidden = false;
  if (focusedControl) {
    [...controls.children].find((button) => button.textContent === focusedControl)?.focus();
  }
}

async function loadClinic() {
  const current = ++moduleRequest;
  const patient = clinicPicker.value;
  const kind = clinicModule.value;
  clinicList.replaceChildren();
  clinicEditor.replaceChildren();
  calendar.hidden = true;
  byId("chart-requests").hidden = true;
  clinicStatus.textContent = "";
  if (!patient && kind === "appointments" && !patientPage) {
    try {
      const { appointments } = await jsonCall("/schedule");
      if (current !== moduleRequest) return;
      renderCalendar(appointments.map((visit) => ({ data: { ...visit, title: visit.patient_name + " \u00b7 " + visit.title } })));
      clinicList.replaceChildren(...upcoming(appointments).map(visitItem));
      clinicList.classList.add("visit-list");
      clinicStatus.textContent = "Clinic schedule for all your patients. Open a chart to book or change a visit.";
    } catch (error) {
      clinicStatus.textContent = error.message;
    }
    return;
  }
  clinicList.classList.remove("visit-list");
  if (!patient || !kind) {
    if (kind === "appointments") renderCalendar([]);
    clinicStatus.textContent = patientPage ? "Loading your care record…"
      : "Open a patient chart above to view this area.";
    return;
  }
  try {
    renderChartRequests(patient, current).catch(() => {});
    const data = await jsonCall(carePath(patient, kind));
    // Questionnaire labels and completion state come from the paired module.
    const related = kind === "responses" ? await jsonCall(carePath(patient, "forms"))
      : kind === "forms" ? await jsonCall(carePath(patient, "responses")) : { records: [] };
    if (current !== moduleRequest) return;
    const formsById = new Map(kind === "responses" ? related.records.map((row) => [row.id, row]) : []);
    const answeredForms = new Set(kind === "forms" ? related.records.map((row) => row.data.reference) : []);
    if (kind === "appointments") renderCalendar(data.records);
    if ((!patientPage && !["responses", "notifications"].includes(kind)) || ["profile", "messages"].includes(kind)) {
      clinicEditor.append(recordEditor(patient, kind));
    }
    for (const row of data.records) {
      const item = document.createElement("li");
      const title = document.createElement("strong");
      title.textContent = row.data.title;
      item.append(title);
      const detail = document.createElement("p");
      detail.textContent = row.data.starts ? new Date(row.data.starts).toLocaleString() + " · " + row.data.state : row.data.text || "";
      if (detail.textContent) item.append(detail);
      if (kind === "responses" && row.data.answers) {
        const fields = formsById.get(row.data.reference)?.data.fields || [];
        const labels = new Map(fields.map((field) => [field.id, field.label]));
        const answers = document.createElement("dl");
        answers.className = "answer-list";
        for (const [key, value] of Object.entries(row.data.answers)) {
          const question = document.createElement("dt");
          question.textContent = labels.get(key) || key;
          const answer = document.createElement("dd");
          answer.textContent = value === true ? "Yes" : value === false ? "No" : String(value);
          answers.append(question, answer);
        }
        item.append(answers);
        if (!patientPage) item.append(action("Draft summary with local model", async () => {
          try {
            await jsonCall(carePath(patient, "responses") + "/" + row.id + "/draft", "POST");
            clinicStatus.textContent = "Draft saved to physician review tasks.";
          } catch (error) {
            clinicStatus.textContent = error.message;
          }
        }));
      }
      if (kind === "messages") {
        const sender = document.createElement("p");
        sender.textContent = row.actor === clinicMember ? "Sent by you"
          : patientPage ? "From your care team" : "From the patient or care team";
        item.append(sender);
      }
      if (kind === "forms") {
        const done = answeredForms.has(row.id);
        const badge = document.createElement("span");
        badge.className = "badge " + (done ? "badge-success" : "badge-warning");
        badge.textContent = done ? "Submitted" : "Waiting for patient";
        item.append(" ", badge);
        if (patientPage && !done) item.append(questionnaire(patient, row));
      }
      if (!patientPage && kind === "notes" && row.actor === clinicMember) {
        let confirmation = null;
        item.append(action("Share with patient", () => {
          if (confirmation) return;
          confirmation = document.createElement("div");
          const prompt = document.createElement("p");
          prompt.textContent = "Share a copy of this note with the selected patient?";
          confirmation.append(prompt, action("Confirm share", async () => {
            const result = await jsonCall(carePath(patient, "notes") + "/" + row.id + "/share", "POST");
            confirmation.remove();
            confirmation = null;
            clinicStatus.textContent = result.status === "shared"
              ? "Note shared. The patient can open it under Shared notes & referrals."
              : "This note was already shared.";
          }), action("Cancel", () => {
            confirmation.remove();
            confirmation = null;
          }));
          item.append(confirmation);
        }));
      }
      if (!patientPage && kind === "tasks" && row.data.state !== "done") {
        item.append(action("Complete task", async () => {
          await jsonCall(carePath(patient, "tasks") + "/" + row.id + "/complete", "POST");
          await Promise.all([loadClinic(), loadMetrics()]);
        }));
      }
      if (!patientPage && kind === "appointments" && ["scheduled", "held"].includes(row.data.state)) {
        item.append(action("Reschedule", async () => clinicEditor.replaceChildren(recordEditor(patient, kind, row))));
        const changes = [["Cancel", "cancelled"],
          row.data.state === "held" ? ["Confirm hold", "scheduled"] : ["Mark complete", "completed"]];
        for (const [label, state] of changes) {
          item.append(action(label, async () => {
            await jsonCall(carePath(patient, kind), "POST", { ...row.data, state, reference: row.id });
            await loadClinic();
          }));
        }
      }
      clinicList.append(item);
    }
    if (!data.records.length) clinicStatus.textContent = "No records in this module yet.";
  } catch (error) {
    if (current === moduleRequest) clinicStatus.textContent = error.message;
  }
}

const workflowFeedback = byId("workflow-feedback");
const workflowJson = byId("workflow-definition").elements.namedItem("definition");
workflowJson.value = JSON.stringify({
  name: "booking-confirmation",
  trigger: "appointments.created",
  steps: [
    { id: "confirmation", tool: "notify", text: "Your appointment has been booked." },
    { id: "review", tool: "review", after: ["confirmation"], approval: true, text: "Review appointment intake." },
  ],
}, null, 2);

function drawWorkflow() {
  const builder = byId("workflow-builder");
  let spec;
  try {
    spec = JSON.parse(workflowJson.value);
    if (!Array.isArray(spec.steps) || !spec.steps.every((step) => step && typeof step === "object")) {
      throw new Error();
    }
  } catch {
    builder.textContent = "Correct the workflow JSON to edit its steps.";
    return;
  }
  builder.replaceChildren();
  const update = () => { workflowJson.value = JSON.stringify(spec, null, 2); };
  const bound = (parent, label, target, key, type = "text", read = (value) => value) => {
    const wrapper = input(label, key, type, target[key] ?? "");
    wrapper.lastElementChild.addEventListener("input", (event) => {
      target[key] = read(type === "checkbox" ? event.target.checked : event.target.value);
      update();
    });
    parent.append(wrapper);
  };
  bound(builder, "Workflow name", spec, "name");
  bound(builder, "Trigger event", spec, "trigger");
  for (const [index, step] of spec.steps.entries()) {
    const card = document.createElement("fieldset");
    card.className = "workflow-step-editor";
    const legend = document.createElement("legend");
    legend.textContent = "Workflow step";
    card.append(legend);
    bound(card, "Step ID", step, "id");
    const tool = document.createElement("select");
    for (const [value, label] of [
      ["notify", "Send portal notification"], ["review", "Create review task"],
      ["assign-form", "Assign questionnaire"], ["draft-summary", "Draft questionnaire summary"],
      ["wait-for-view", "Check for a study view"], ["cancel-reminders", "Cancel appointment reminders"],
    ]) tool.add(new Option(label, value));
    tool.value = step.tool;
    tool.addEventListener("change", () => { step.tool = tool.value; update(); });
    const toolLabel = document.createElement("label");
    toolLabel.append("Tool", tool);
    card.append(toolLabel);
    const dependencies = input("Run after step IDs (comma separated)", "after", "text", (step.after || []).join(", "));
    dependencies.lastElementChild.addEventListener("input", (event) => {
      step.after = event.target.value.split(",").map((id) => id.trim()).filter(Boolean);
      update();
    });
    card.append(dependencies);
    bound(card, "Offset in seconds", step, "delay", "number", Number);
    bound(card, "Require physician approval", step, "approval", "checkbox");
    bound(card, "Notification or task text", step, "text");
    card.append(action("Remove step", () => {
      spec.steps.splice(index, 1);
      update();
      drawWorkflow();
    }));
    builder.append(card);
  }
  builder.append(action("Add workflow step", () => {
    const existing = new Set(spec.steps.map((step) => step.id));
    let index = spec.steps.length + 1;
    while (existing.has("step-" + index)) index += 1;
    spec.steps.push({ id: "step-" + index, tool: "notify" });
    update();
    drawWorkflow();
  }));
}

workflowJson.addEventListener("input", drawWorkflow);
drawWorkflow();

byId("workflow-definition").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    const result = await jsonCall("/workflow-definitions", "POST", JSON.parse(form.elements.namedItem("definition").value));
    workflowFeedback.textContent = result.name + " · Published version " + result.version;
  } catch (error) {
    workflowFeedback.textContent = error.message;
  }
});

async function loadWorkflowHistory() {
  try {
    const { steps } = await jsonCall("/workflow-steps");
    byId("workflow-history").replaceChildren(...steps.map((step) => {
      const item = document.createElement("li");
      item.textContent = step.workflow + " v" + step.version + " · " + step.step + " · " + step.state
        + " · " + step.attempts + " retries" + (step.error ? " · " + step.error : "");
      if (step.state === "approval") {
        item.append(action("Approve", async () => {
          const path = [step.run, step.workflow, step.version, step.step].map(encodeURIComponent).join("/");
          await api("/workflow-steps/" + path + "/approve", { method: "POST" });
          await loadWorkflowHistory();
        }));
      }
      return item;
    }));
    if (!steps.length) workflowFeedback.textContent = "No workflow executions yet.";
  } catch (error) {
    workflowFeedback.textContent = error.message;
  }
}

byId("workflow-refresh").addEventListener("click", loadWorkflowHistory);
