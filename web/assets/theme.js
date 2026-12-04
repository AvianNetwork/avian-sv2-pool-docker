/* Applies a stored theme choice, served from this container at
 * /assets/theme.js.
 *
 * This is a separate file from app.js, and loaded from <head> rather than the
 * end of <body>, for one reason: it has to run before the first paint. A
 * viewer who asked for the light theme on a machine set to dark would
 * otherwise watch the page load dark and then flip, on every single load.
 * app.js, which only wires the button up, has no such constraint and stays
 * where it is.
 *
 * Nothing here styles anything. It sets one attribute; app.css decides what
 * that means. If this file never runs - no JavaScript, or a browser that
 * refuses it - the attribute is absent and the page follows the system
 * preference, which is the behaviour it had before the toggle existed.
 */
(function () {
  "use strict";
  try {
    var choice = window.localStorage.getItem("theme");
    if (choice === "light" || choice === "dark") {
      document.documentElement.dataset.theme = choice;
    }
  } catch (err) {
    /* A private window, blocked site data, or storage disabled by policy all
       throw on access rather than returning null. Following the system
       preference is the right answer in every one of those cases, so there is
       nothing to do and nothing to report. */
  }
})();
