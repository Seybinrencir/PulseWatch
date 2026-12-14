from typing import Any

from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _

from .models import User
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


class AdministratorForm(UserCreationForm):  # type: ignore[type-arg]
    """The account of the first-run wizard."""

    class Meta:
        model = User
        fields = ["username"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["username"].help_text = ""
        # One sentence instead of Django's bullet list. The rules are in settings.
        self.fields["password1"].help_text = _(
            "At least 8 characters, not only numbers and not a common password."
        )
        self.fields["password2"].help_text = ""

    def save(self, commit: bool = True) -> User:
        user: User = super().save(commit=False)
        user.is_staff = user.is_superuser = True
        user.language = get_language() or settings.LANGUAGE_CODE  # the one of the wizard
        if commit:
            user.save()
        return user
