// Ignores a second send of the same form, as from a double click, or Enter pressed twice.
// Every form works without this: all it does is stop the repeat.
//
// Nothing is disabled or altered, so the first send goes just as the browser would send it,
// with the name and value of the button that was pressed.
"use strict";

{
  let sent = new WeakSet();

  document.addEventListener("submit", (event) => {
    if (sent.has(event.target)) {
      event.preventDefault();
    } else {
      sent.add(event.target);
    }
  });

  // The Back button can bring a page back as it was left. Its forms may be sent again.
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      sent = new WeakSet();
    }
  });
}
