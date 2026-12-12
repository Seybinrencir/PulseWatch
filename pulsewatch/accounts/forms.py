from typing import Any

from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from .ratelimit import is_blocked


class LoginForm(AuthenticationForm):
    """Says so when a login is refused by the rate limit instead of blaming the password."""

    def clean(self) -> dict[str, Any]:
        username = self.cleaned_data.get("username")
        if self.request is not None and username and is_blocked(self.request, username):
            raise ValidationError(
                _("Too many failed login attempts. Try again in a few minutes."),
                code="rate_limited",
            )
        return super().clean()
