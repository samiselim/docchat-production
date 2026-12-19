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
})();
