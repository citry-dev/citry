// htmx shows nothing when a request fails (a 4xx or 5xx it has no target
// for, or no network), so the person would click and see no change. Show a
// message instead. While DEBUG is on, django-htmx shows Django's error page
// for 400, 403, 404 and 500 before this runs.
function showRequestError(message) {
  // An open modal dialog makes the page behind it inert, which would hide
  // the message, so close it first.
  for (const dialog of document.querySelectorAll("dialog[open]")) {
    dialog.close();
  }
  const banner = document.getElementById("request-error");
  if (banner) {
    banner.textContent = message;
    banner.hidden = false;
  }
}

document.addEventListener("htmx:responseError", (event) => {
  const status = event.detail.xhr.status;
  showRequestError(`The change was not saved (error ${status}). Reload the page and try again.`);
});

document.addEventListener("htmx:sendError", () => {
  showRequestError("The server could not be reached. Check your connection and try again.");
});

// Hide an old message once a later request succeeds.
document.addEventListener("htmx:afterRequest", (event) => {
  if (event.detail.successful) {
    const banner = document.getElementById("request-error");
    if (banner) {
      banner.hidden = true;
    }
  }
});
