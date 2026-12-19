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

  // ---- Uploads: check the size in the browser before sending anything.
  function uploadLimitMb(elt) {
    const form = elt && elt.closest ? elt.closest("form[data-max-mb]") : null;
    const mb = form ? Number(form.dataset.maxMb) : NaN;
    return Number.isFinite(mb) && mb > 0 ? mb : null;
  }
  function oversize(form) {
    const input = form.querySelector('input[type="file"]');
    const file = input && input.files && input.files[0];
    const limit = uploadLimitMb(form);
    if (!file || limit === null || file.size <= limit * 1024 * 1024) return null;
    const mb = (file.size / 1024 / 1024).toFixed(1);
    return `"${file.name}" is ${mb} MB; the upload limit is ${limit} MB. Choose a smaller PDF.`;
  }
  document.addEventListener("change", (e) => {
    const form = e.target.closest && e.target.closest("form[data-max-mb]");
    if (!form) return;
    const message = oversize(form);
    if (message) toast(message);
  });
  document.addEventListener("htmx:beforeRequest", (e) => {
    const form = e.detail.elt;
    if (!(form instanceof HTMLFormElement) || !form.hasAttribute("data-max-mb")) return;
    const message = oversize(form);
    if (message) {
      e.preventDefault(); // no request is sent
      toast(message);
    }
  });

  // ---- Errors. 4xx responses that carry an HTML fragment (e.g. the documents panel with a
  // friendly "This PDF has 131 pages; the limit is 20 pages.") are swapped in like successes.
  document.addEventListener("htmx:beforeSwap", (e) => {
    const xhr = e.detail.xhr;
    const type = xhr.getResponseHeader("Content-Type") || "";
    if (xhr.status >= 400 && xhr.status < 500 && type.startsWith("text/html")) {
      e.detail.shouldSwap = true;
      e.detail.isError = false; // suppresses htmx:responseError
    }
  });

  // Everything else non-2xx (JSON errors, proxy responses such as Traefik's plain-text 413,
  // server errors) becomes a readable toast. Never a bare status code.
  const FALLBACK = {
    400: "The request could not be processed. Please check your input and try again.",
    401: "Your session has ended. Please sign in again.",
    403: "This request was refused. Reload the page and try again.",
    404: "That item no longer exists. Reload the page.",
    408: "The request took too long. Please try again.",
    415: "Only PDF files (.pdf) can be uploaded.",
    422: "This request could not be processed.",
    429: "Too many requests. Please wait a moment and try again.",
    502: "The service is restarting. Please try again in a minute.",
    503: "The service is temporarily unavailable. Please try again in a minute.",
    504: "The server took too long to respond. Please try again.",
  };
  document.addEventListener("htmx:responseError", (e) => {
    const xhr = e.detail.xhr;
    let message = null;
    try {
      const body = JSON.parse(xhr.responseText);
      if (body && typeof body.detail === "string") message = body.detail;
    } catch (_) { /* non-JSON body, e.g. from the reverse proxy */ }
    if (!message && xhr.status === 413) {
      const limit = uploadLimitMb(e.detail.elt);
      message = limit
        ? `This file is larger than the ${limit} MB upload limit. Choose a smaller PDF.`
        : "This file is too large to upload.";
    }
    if (!message) message = FALLBACK[xhr.status] || null;
    if (!message) {
      const ref = xhr.getResponseHeader("X-Request-ID");
      message = "Something went wrong on our side. Please try again" +
        (ref ? ` (reference ${ref}).` : ".");
    }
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
