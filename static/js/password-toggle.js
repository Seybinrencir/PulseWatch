// Show/hide toggle for password fields.
// Markup: <button type="button" hidden data-password-toggle="<input id>" data-label-show=...
// data-label-hide=... data-aria-show=... data-aria-hide=...>. The button stays hidden
// without JavaScript, so the form still works as a plain password field.
// Kept in a static file (no inline script) so it works under a strict CSP.
(function () {
  "use strict";

  document.querySelectorAll("[data-password-toggle]").forEach(function (button) {
    var input = document.getElementById(button.dataset.passwordToggle);
    if (!input) {
      return;
    }

    function render(visible) {
      input.type = visible ? "text" : "password";
      button.textContent = visible ? button.dataset.labelHide : button.dataset.labelShow;
      button.setAttribute("aria-label", visible ? button.dataset.ariaHide : button.dataset.ariaShow);
      button.setAttribute("aria-pressed", visible ? "true" : "false");
    }

    button.addEventListener("click", function () {
      render(input.type === "password");
      input.focus();
    });

    // Never submit the password field as type="text" (browsers may then offer to save it
    // as a plain text value); switch it back before the form is sent.
    if (input.form) {
      input.form.addEventListener("submit", function () {
        render(false);
      });
    }

    button.hidden = false;
  });
})();
