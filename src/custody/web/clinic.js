const clinicPicker = byId("clinic-patient");
const clinicModule = byId("clinic-module");
const clinicEditor = byId("clinic-editor");
const clinicStatus = byId("clinic-status");
const clinicList = byId("clinic-records");
const calendar = byId("clinic-calendar");
let calendarMonth = new Date();
let clinicMember;
let clinicPatients = [];
let moduleRequest = 0;
const modules = {
  appointments: "Appointments", profile: "Profile and preferences", notes: "Clinical notes",
  documents: "Reports and referrals", forms: "Questionnaires", responses: "Questionnaire responses",
  messages: "Messages", tasks: "Review tasks", notifications: "Notifications",
};

async function jsonCall(path, method, body) {
  return (await api(path, { method, json: body !== undefined, body: JSON.stringify(body) })).json();
}

document.addEventListener("pilot-workspace", async (event) => {
  const { patients } = event.detail;
  try {
    const { member } = await jsonCall("/care");
    const previousModule = clinicModule.value;
    clinicMember = member;
    clinicPatients = patients;
    updatePatientPicker();
    byId("clinic-patient-label").hidden = patientPage;
    byId("clinic-search-label").hidden = patientPage;
    byId("workflow-editor").hidden = patientPage;
    byId("clinic-summary").hidden = patientPage;
    if (!patientPage) await loadMetrics();
    clinicModule.replaceChildren(...Object.entries(modules)
      .filter(([key]) => !patientPage || !["notes", "tasks"].includes(key))
      .map(([key, label]) => new Option(label, key)));
    if (previousModule) clinicModule.value = previousModule;
    await loadClinic();
  } catch (error) {
    clinicStatus.textContent = error.message;
  }
});

async function loadMetrics() {
  const data = await jsonCall("/clinic-metrics");
  const metrics = {
    "Upcoming appointments": data.upcoming,
    "Questionnaires completed": data.completed + " / " + data.assigned,
    "Open review tasks": data.tasks,
    "Messages": data.messages,
    "Workflow steps needing approval": data.workflow_states.approval || 0,
    "Failed workflow steps": data.workflow_states["dead-letter"] || 0,
  };
  byId("clinic-metrics").replaceChildren(...Object.entries(metrics).flatMap(([name, value]) => {
    const label = document.createElement("dt");
    label.textContent = name;
    const count = document.createElement("dd");
    count.textContent = value;
    return [label, count];
  }));
}

function updatePatientPicker() {
  const previous = clinicPicker.value;
  const search = byId("clinic-search").value.trim().toLowerCase();
  const options = patientPage ? [new Option("My record", clinicMember)]
    : clinicPatients.filter((row) => (row.name + " " + row.email).toLowerCase().includes(search))
      .map((row) => new Option(row.name, row.id));
  clinicPicker.replaceChildren(...options);
  if (options.some((option) => option.value === previous)) clinicPicker.value = previous;
}
byId("clinic-search").addEventListener("input", () => {
  updatePatientPicker();
  loadClinic();
});

byId("fhir-import").elements.namedItem("resource").value = JSON.stringify({
  resourceType: "Patient", active: true, name: [{ given: ["Demo"], family: "Patient" }],
  telecom: [{ system: "email", value: "fhir-patient@example.test" }],
}, null, 2);

clinicPicker.addEventListener("change", loadClinic);
clinicModule.addEventListener("change", loadClinic);
byId("calendar-link").addEventListener("click", () => {
  if (clinicModule.value === "appointments") return;
  clinicModule.value = "appointments";
  loadClinic();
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
        data.state = "scheduled";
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
      form.reset();
      answers();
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
    visitsByDay.get(day).push({ date, title: data.title });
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
    for (const { date, title: visitTitle } of visits.sort((a, b) => a.date - b.date)) {
      const visit = document.createElement("p");
      visit.className = "calendar-visit";
      const time = document.createElement("time");
      time.dateTime = date.toISOString();
      time.textContent = date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
      visit.append(time, document.createTextNode(visitTitle));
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
  clinicStatus.textContent = "";
  if (!patient || !kind) {
    if (kind === "appointments") renderCalendar([]);
    clinicStatus.textContent = "Invite a patient to open their care record.";
    return;
  }
  try {
    const data = await jsonCall(carePath(patient, kind));
    if (current !== moduleRequest) return;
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
        const answers = document.createElement("pre");
        answers.textContent = JSON.stringify(row.data.answers, null, 2);
        item.append(answers);
      }
      if (kind === "messages") {
        const sender = document.createElement("p");
        sender.textContent = row.actor === clinicMember ? "Sent by you"
          : patientPage ? "From your care team" : "From the patient or care team";
        item.append(sender);
      }
      if (patientPage && kind === "forms") item.append(questionnaire(patient, row));
      if (!patientPage && kind === "tasks" && row.data.state !== "done") {
        item.append(action("Complete task", async () => {
          await jsonCall(carePath(patient, "tasks") + "/" + row.id + "/complete", "POST");
          await Promise.all([loadClinic(), loadMetrics()]);
        }));
      }
      if (!patientPage && kind === "appointments" && row.data.state === "scheduled") {
        item.append(action("Reschedule", async () => clinicEditor.replaceChildren(recordEditor(patient, kind, row))));
        for (const [label, state] of [["Cancel", "cancelled"], ["Mark complete", "completed"]]) {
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
