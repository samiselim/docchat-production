// Small CSP-friendly glue for HTMX (no inline handlers, no eval).
(function () {
  "use strict";
  let toastTimer;
  function toast(message) {
    const el = document.getElementById("toast");
    if (!el) return;
    el.textContent = message;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 6000);
  }

  // Reset forms marked data-reset-on-success after a successful HTMX request.
  document.addEventListener("htmx:afterRequest", (e) => {
    const form = e.detail.elt;
    if (form instanceof HTMLFormElement && form.hasAttribute("data-reset-on-success") && e.detail.successful) {
      form.reset();
    }
  });

  // Surface non-2xx responses (rate limits, auth, server errors) as a toast.
  document.addEventListener("htmx:responseError", (e) => {
    const xhr = e.detail.xhr;
    let message = `Request failed (HTTP ${xhr.status}).`;
    try {
      const body = JSON.parse(xhr.responseText);
      if (body && typeof body.detail === "string") message = body.detail;
    } catch (_) { /* non-JSON body */ }
    toast(message);
  });

  document.addEventListener("htmx:sendError", () => toast("Network error: is the server reachable?"));

  // Guest session countdown (server-rendered seconds; the server enforces expiry regardless).
  let deadline = null;
  function syncCountdown() {
    const el = document.querySelector("[data-expires-in]");
    if (!el) return;
    deadline = Date.now() + Number(el.dataset.expiresIn) * 1000;
    renderCountdown();
  }
  function renderCountdown() {
    const el = document.querySelector("[data-expires-in]");
    if (!el || deadline === null) return;
    const left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
    const strong = el.querySelector("strong");
    if (left === 0) {
      strong.textContent = "now";
      window.location.assign("/login?expired=1");
      return;
    }
    strong.textContent = left >= 120 ? `${Math.ceil(left / 60)} minutes` : `${left} seconds`;
    el.classList.toggle("ending", left < 120);
  }
  document.addEventListener("DOMContentLoaded", syncCountdown);
  document.addEventListener("htmx:afterSettle", syncCountdown); // after OOB status refresh
  setInterval(renderCountdown, 1000);
})();
