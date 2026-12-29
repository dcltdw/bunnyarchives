// Holds back a form that is sent by mistake: a second send of one just sent, as from a double
// click or Enter pressed twice, and a warning's button pressed before the warning can have
// been read.
//
// Every form works without this: all it does is stop those sends. Nothing is disabled or
// altered, so a send goes just as the browser would send it, with the name and value of the
// button that was pressed.
//
// It also takes what is shown only once, a temporary password, off its page as the page is
// left, so that the Back button can't bring it back.
"use strict";

{
  // In milliseconds. A form marked data-read-first is not sent this soon after its page is
  // shown: the second click of a double click can land on a button of the page that the
  // first one loaded.
  const TIME_TO_READ = 1000;
  // And a form is taken to have been sent only for this long, as the send may be stopped
  // part way, which the page isn't told of.
  const TIME_TO_ARRIVE = 5000;

  let sentAt = new WeakMap();
  let shownAt = performance.now();

  document.addEventListener("submit", (event) => {
    const form = event.target;
    const now = performance.now();
    const unread = form.hasAttribute("data-read-first") && now - shownAt < TIME_TO_READ;
    const repeat = sentAt.has(form) && now - sentAt.get(form) < TIME_TO_ARRIVE;
    if (unread || repeat) {
      event.preventDefault();
    } else {
      sentAt.set(form, now);
    }
  });

  window.addEventListener("pagehide", () => {
    for (const secret of document.querySelectorAll("[data-shown-once]")) {
      secret.textContent = "No longer shown.";
    }
  });

  // Fires when the page has loaded, and again if the Back button brings it back as it was
  // left, whose forms may then be sent again.
  window.addEventListener("pageshow", (event) => {
    shownAt = performance.now();
    if (event.persisted) {
      sentAt = new WeakMap();
    }
  });
}
