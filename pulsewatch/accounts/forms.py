from typing import Any

from django import forms
from django.conf import settings
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordChangeForm,
    UserCreationForm,
    UsernameField,
)
from django.core.exceptions import ValidationError
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _

from .models import ApiToken, User
from .ratelimit import is_blocked

# One sentence instead of Django's bullet list. The rules are in settings.
PASSWORD_RULES = _("At least 8 characters, not only numbers and not a common password.")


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
        self.fields["password1"].help_text = PASSWORD_RULES
        self.fields["password2"].help_text = ""

    def save(self, commit: bool = True) -> User:
        user: User = super().save(commit=False)
        user.role = User.Role.ADMIN
        user.language = get_language() or settings.LANGUAGE_CODE  # the one of the wizard
        if commit:
            user.save()
        return user


class UserForm(forms.ModelForm):  # type: ignore[type-arg]
    """An administrator adds or changes a user. The password is not part of it: users choose
    their own, see services.set_temporary_password."""

    class Meta:
        model = User
        fields = ["username", "role", "is_active"]
        field_classes = {"username": UsernameField}
        labels = {"is_active": _("Can log in")}
        help_texts = {
            "username": "",
            "is_active": _(
                "Turn this off to lock the user out without deleting the account. "
                "Open sessions end and API tokens are deleted at once."
            ),
        }

    def __init__(self, *args: Any, administrator: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # It is somebody else's name: browsers must not fill in the administrator's own.
        self.fields["username"].widget.attrs.update(autocomplete="off", autofocus=True)
        if self.instance.pk is None or self.instance.pk == administrator.pk:
            del self.fields["is_active"]
        if self.instance.pk == administrator.pk:
            self.fields["role"].disabled = True
            self.fields["role"].help_text = _(
                "You cannot change your own role. Another administrator can."
            )

    def clean_username(self) -> str:
        """As in Django's own form: no two usernames that differ only in case."""
        username: str = self.cleaned_data["username"]
        others = User.objects.exclude(pk=self.instance.pk)
        if others.filter(username__iexact=username).exists():
            raise self.instance.unique_error_message(User, ("username",))
        return username


class OwnPasswordForm(PasswordChangeForm):  # type: ignore[type-arg]
    """Users change their own password. This is also what replaces a temporary one."""

    user: User

    def __init__(self, user: User, *args: Any, **kwargs: Any) -> None:
        super().__init__(user, *args, **kwargs)
        if user.must_change_password:
            del self.fields["old_password"]  # typed a moment ago, to log in
            self.fields["new_password1"].widget.attrs["autofocus"] = True
        else:
            # Only after an error. Phones would otherwise open the page at this field.
            self.fields["old_password"].widget.attrs["autofocus"] = self.is_bound
        self.fields["new_password1"].help_text = PASSWORD_RULES
        self.fields["new_password2"].help_text = ""

    def clean_new_password1(self) -> str:
        password: str = self.cleaned_data["new_password1"]
        if self.user.must_change_password and self.user.check_password(password):
            raise ValidationError(_("Choose a password other than the temporary one."))
        return password

    def save(self, commit: bool = True) -> User:
        user: User = super().save(commit=False)
        user.must_change_password = False
        if commit:
            # Only these: an administrator may have changed the role since `user` was loaded.
            user.save(update_fields=["password", "must_change_password"])
        return user


class ApiTokenForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = ApiToken
        fields = ["name"]
        widgets = {"name": forms.TextInput(attrs={"autocomplete": "off"})}
