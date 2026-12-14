// Copy buttons: <button type="button" hidden data-copy="<input id>" data-label-copied=...>.
// navigator.clipboard needs HTTPS, which a server in a home network often lacks, so this
// selects the text and uses the older command. The button stays hidden without JavaScript.
(function () {
  "use strict";

  document.querySelectorAll("[data-copy]").forEach(function (button) {
    var input = document.getElementById(button.dataset.copy);
    if (!input) {
      return;
    }
    button.addEventListener("click", function () {
      input.select();
      if (document.execCommand("copy")) {
        button.textContent = button.dataset.labelCopied;
      }
    });
    button.hidden = false;
  });
})();
