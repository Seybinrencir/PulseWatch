// Light/dark theme switch. Markup: <button type="button" hidden data-theme-toggle
// data-label-light=... data-label-dark=...>. The choice goes into the "theme" cookie, which
// the server reads to render data-theme on <html> (no flash, no inline script). Without a
// cookie, CSS follows the system setting; without JavaScript the button stays hidden.
(function () {
  "use strict";

  var root = document.documentElement;
  var media = window.matchMedia("(prefers-color-scheme: dark)");

  function current() {
    return root.dataset.theme || (media.matches ? "dark" : "light");
  }

  document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
    function render() {
      var dark = current() === "dark";
      var label = dark ? button.dataset.labelLight : button.dataset.labelDark;
      button.setAttribute("aria-label", label);
      button.title = label;
    }

    button.addEventListener("click", function () {
      var next = current() === "dark" ? "light" : "dark";
      root.dataset.theme = next;
      document.cookie = "theme=" + next + "; path=/; max-age=31536000; samesite=lax";
      render();
    });

    media.addEventListener("change", render);
    render();
    button.hidden = false;
  });
})();
