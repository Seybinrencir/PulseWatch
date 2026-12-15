// Maintenance window form: show only the fields of the chosen repeat
// (data-show-when-repeat). Without JavaScript every field stays visible and the form still
// works.
(function () {
  "use strict";

  var form = document.querySelector("[data-maintenance-form]");
  if (!form) {
    return;
  }

  function sync() {
    var chosen = form.querySelector("[name=repeat]:checked");
    form.querySelectorAll("[data-show-when-repeat]").forEach(function (el) {
      el.hidden = chosen !== null && el.dataset.showWhenRepeat !== chosen.value;
    });
  }

  form.querySelectorAll("[name=repeat]").forEach(function (input) {
    input.addEventListener("change", sync);
  });
  sync();
})();
