const get = (id) => document.getElementById(id);

async function request(path, options = {}) {
  const response = await fetch("/pilot/verification" + path, { cache: "no-store", ...options });
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Check the information and try again.");
  return result;
}

async function verify() {
  const token = new URLSearchParams(location.hash.slice(1)).get("token");
  history.replaceState(null, "", location.pathname);
  if (!token) {
    get("email-feedback").textContent = "Open the verification link sent to your email.";
    return;
  }
  try {
    const { role } = await request("/email/confirm", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }),
    });
    const link = get("verified-sign-in");
    link.href = role === "physician" ? "/physician?mode=pending" : "/patient";
    link.hidden = false;
    link.textContent = role === "physician" ? "View pending review status" : "Continue to sign in";
    get("email-feedback").textContent = role === "physician"
      ? "Email verified. Your physician account requires medical board approval before sign-in."
      : "Email verified. You can now sign in to the patient portal.";
  } catch (error) {
    get("email-feedback").textContent = error.message;
  }
}

async function loadReviews(reviewer) {
  const headers = { Authorization: "Bearer " + reviewer };
  const { reviews } = await request("/board", { headers });
  get("pending-reviews").replaceChildren(...reviews.map((row) => {
    const item = document.createElement("li");
    const name = document.createElement("strong");
    name.textContent = row.name + " · " + row.email;
    const board = document.createElement("p");
    board.textContent = row.board + " · " + row.license;
    item.append(name, board);
    const state = document.createElement("p");
    state.textContent = {
      "awaiting-review": "Awaiting medical board review",
      sent: "Approved · confirmation email sent",
      failed: "Approved · confirmation email could not be sent",
      pending: "Approved · email pending",
      sending: "Approved · email delivery started",
      approved: "Approved",
    }[row.state] || row.state;
    item.append(state);
    if (row.state !== "awaiting-review") {
      if (["failed", "pending", "sending"].includes(row.state)) {
        const retry = document.createElement("button");
        retry.type = "button";
        retry.textContent = "Retry approval email";
        retry.addEventListener("click", async () => {
          retry.disabled = true;
          try {
            await request("/board/" + encodeURIComponent(row.id) + "/email", { method: "POST", headers });
            await loadReviews(reviewer);
          } catch (error) {
            get("review-feedback").textContent = error.message;
          } finally {
            retry.disabled = false;
          }
        });
        item.append(retry);
      }
      return item;
    }
    const form = document.createElement("form");
    const label = document.createElement("label");
    label.textContent = "Review reference";
    const input = document.createElement("input");
    input.required = true;
    input.placeholder = row.board === "SYNTHETIC BOARD" ? "e.g. Synthetic onboarding test" : "Board profile URL or review record ID";
    input.minLength = 5;
    input.maxLength = 250;
    label.append(input);
    const button = document.createElement("button");
    button.textContent = "Confirm medical registration";
    form.append(label, button);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      button.disabled = true;
      try {
        await request("/board/" + encodeURIComponent(row.id), {
          method: "POST", headers: { ...headers, "Content-Type": "application/json" },
          body: JSON.stringify({ reference: input.value }),
        });
        await loadReviews(reviewer);
      } catch (error) {
        get("review-feedback").textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
    item.append(form);
    return item;
  }));
  get("review-feedback").textContent = reviews.length ? "" : "No email-verified physicians awaiting board review.";
}

if (location.pathname === "/review-board") {
  get("verification-title").textContent = "Medical board review";
  get("verify-email").hidden = true;
  get("board-review").hidden = false;
  fetch("/pilot/demo", { cache: "no-store" }).then(async (response) => {
    if (!response.ok) return;
    const demo = await response.json();
    const button = get("example-reviewer");
    const fill = () => { get("load-reviews").elements.namedItem("reviewer").value = demo.reviewer.token; };
    button.hidden = false;
    button.addEventListener("click", fill);
    if (new URLSearchParams(location.search).get("demo") === "1") fill();
  }).catch(() => {});
  get("load-reviews").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await loadReviews(new FormData(event.currentTarget).get("reviewer"));
    } catch (error) {
      get("pending-reviews").replaceChildren();
      get("review-feedback").textContent = error.message;
    }
  });
} else {
  verify();
}
