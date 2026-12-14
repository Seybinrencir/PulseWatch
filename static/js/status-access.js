// Opens a private status page with the token from its link, .../status/<page>/#<token>.
// Browsers never send the part after "#" to a server, so the token stays out of access
// logs; it is posted to the page instead. Without JavaScript the form asks for the link.
(function () {
  "use strict";

  var form = document.querySelector("[data-access-form]");
  if (!form) {
    return;
  }

  function useLink() {
    var token = window.location.hash.slice(1);
    if (token) {
      // Out of the address bar and the history first: a wrong token must not be tried again.
      window.history.replaceState(null, "", window.location.pathname);
      form.elements.token.value = token;
      form.submit();
    }
  }

  window.addEventListener("hashchange", useLink);
  useLink();
})();
