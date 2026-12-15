from typing import Any, ClassVar

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as DjangoUserManager
from django.db import models
from django.utils.translation import gettext_lazy as _


class UserManager(DjangoUserManager["User"]):
    use_in_migrations = False

    def create_superuser(
        self,
        username: str,
        email: str | None = None,
        password: str | None = None,
        **extra_fields: Any,
    ) -> "User":
        """Used by `manage.py createsuperuser`: a superuser is an administrator."""
        extra_fields["role"] = User.Role.ADMIN
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    """All users share the monitors, channels and status pages. The role decides who may
    change them, see permissions.py."""

    class Role(models.TextChoices):
        ADMIN = "admin", _("Administrator")
        EDITOR = "editor", _("Editor")
        VIEWER = "viewer", _("Viewer")

    role = models.CharField(
        _("role"),
        max_length=16,
        choices=Role.choices,
        default=Role.VIEWER,
        help_text=_(
            "Administrators can do everything, including managing users. Editors can add, "
            "change and delete monitors, channels and status pages. Viewers see the same "
            "pages, but cannot change anything."
        ),
    )
    # The password came from an administrator: the first login replaces it.
    must_change_password = models.BooleanField(
        _("has a temporary password"), default=False, editable=False
    )
    language = models.CharField(
        _("language"),
        max_length=8,
        choices=settings.LANGUAGES,
        default=settings.LANGUAGE_CODE,
        help_text=_("Language of the interface and of notifications sent to you."),
    )

    objects: ClassVar[UserManager] = UserManager()

    class Meta:
        verbose_name = _("user")
        verbose_name_plural = _("users")

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Django's own flags follow the role. They open the Django admin.
        self.is_staff = self.is_superuser = self.role == self.Role.ADMIN
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "role" in update_fields:
            kwargs["update_fields"] = {*update_fields, "is_staff", "is_superuser"}
        super().save(*args, **kwargs)

    @property
    def can_edit(self) -> bool:
        """May add, change and delete monitors, channels and status pages."""
        return self.role in {self.Role.ADMIN, self.Role.EDITOR}

    @property
    def can_manage_users(self) -> bool:
        return self.role == self.Role.ADMIN


class ApiToken(models.Model):
    """A key for the REST API and /metrics, see tokens.py. It acts with its user's role.

    Only the SHA-256 of the token is stored; the token itself is shown once. It belongs to
    its user alone, so it goes when the user is deleted or locked out.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="api_tokens",
        verbose_name=_("user"),
    )
    name = models.CharField(
        _("name"),
        max_length=80,
        help_text=_("Where you use it, for example Grafana or a script."),
    )
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)
    last_used_at = models.DateTimeField(_("last used at"), null=True, blank=True, editable=False)

    class Meta:
        verbose_name = _("API token")
        verbose_name_plural = _("API tokens")
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return self.name
