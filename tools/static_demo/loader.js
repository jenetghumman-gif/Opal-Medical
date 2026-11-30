// Chooses a view from the URL hash, injects the real Opal markup, styles and
// scripts for it, and adds a small demo bar for switching roles.
(() => {
  const role = location.hash.slice(1);
  const view = role === "patient" || role === "physician" ? "portal" : role === "reviewer" ? "review" : "landing";
  const VIEWS = {
    landing: { title: "Opal · Coordinated care", html: "landing", css: ["landing"], js: ["demo-links"] },
    portal: { title: "Opal · " + (role === "patient" ? "Patient portal" : "Physician portal"), html: "pilot", css: ["dashboard"],
      js: ["pilot", "clinic", "patient-portal"], bodyClass: "portal-page" },
    review: { title: "Opal · Medical board review", html: "verification", css: ["dashboard"], js: ["verification"] },
  };
  const spec = VIEWS[view];
  window.OPAL_ROLE = role;
  document.title = spec.title;
  const source = (name) => document.getElementById("src-" + name).textContent;

  for (const name of ["theme", ...spec.css]) {
    const style = document.createElement("style");
    style.textContent = source(name);
    document.head.append(style);
  }
  document.body.className = spec.bodyClass || "";
  document.body.prepend(document.getElementById("tpl-" + spec.html).content.cloneNode(true));
  for (const name of spec.js) {
    const script = document.createElement("script");
    script.textContent = source(name);
    document.body.append(script);
  }

  // Demo bar: role switching, reset and a toast for things the hosted frame cannot do.
  const bar = document.createElement("nav");
  bar.className = "demo-bar";
  bar.setAttribute("aria-label", "Demo controls");
  const links = [["", "Home"], ["patient", "Patient"], ["physician", "Physician"], ["reviewer", "Reviewer"]];
  bar.innerHTML = '<span class="demo-bar-label">Online demo</span>' + links.map(([hash, label]) =>
    `<a href="#${hash}"${hash === role || (!hash && view === "landing") ? ' aria-current="page"' : ""}>${label}</a>`).join("")
    + '<button type="button" class="demo-reset" title="Restore the original demo data">Reset</button>';
  document.body.append(bar);
  bar.querySelector(".demo-reset").addEventListener("click", () => {
    window.OPAL_DEMO_RESET();
    location.reload();
  });
  const toast = document.createElement("p");
  toast.className = "demo-toast";
  toast.setAttribute("role", "status");
  document.body.append(toast);
  let toastTimer;
  window.addEventListener("opal-demo-toast", ({ detail }) => {
    toast.textContent = detail;
    toast.classList.add("demo-toast-on");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("demo-toast-on"), 4500);
  });
  window.addEventListener("hashchange", () => location.reload());

  // Sign in to the example account once the real portal has filled it in.
  if (view === "portal" || view === "review") {
    let tries = 0;
    const timer = setInterval(() => {
      tries += 1;
      const form = document.getElementById(view === "portal" ? "signin" : "load-reviews");
      const field = form?.querySelector(view === "portal" ? "input[name=email]" : "input[name=reviewer]");
      if (field?.value) {
        clearInterval(timer);
        form.requestSubmit(form.querySelector("button:not([type=button])"));
      } else if (tries > 60) {
        clearInterval(timer);
      }
    }, 100);
  }
})();
