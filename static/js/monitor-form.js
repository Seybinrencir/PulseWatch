// Monitor form: show only the fields that the chosen type uses (data-show-when-type lists
// the types) and the request body only for POST. Without JavaScript every field stays
// visible and the form still works.
(function () {
  "use strict";

  var form = document.querySelector("[data-monitor-form]");
  if (!form) {
    return;
  }
  var type = form.querySelector("[name=type]");
  var method = form.querySelector("[name=method]");

  function sync() {
    form.querySelectorAll("[data-show-when-type]").forEach(function (el) {
      el.hidden = type && el.dataset.showWhenType.split(" ").indexOf(type.value) === -1;
    });
    form.querySelectorAll("[data-show-when-method]").forEach(function (el) {
      el.hidden = method && method.value !== el.dataset.showWhenMethod;
    });
  }

  if (type) {
    type.addEventListener("change", sync);
  }
  if (method) {
    method.addEventListener("change", sync);
  }
  sync();
})();
