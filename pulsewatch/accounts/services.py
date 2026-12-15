"""What administrators do with the accounts of others, see users.py for the screens."""

from django.contrib.auth import SESSION_KEY
from django.contrib.sessions.models import Session
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import get_random_string

from pulsewatch.monitors.models import MaintenanceWindow, Monitor
from pulsewatch.notifications.models import NotificationChannel
from pulsewatch.statuspages.models import StatusPage

from .models import User

# Without characters that look alike (0/o, 1/i/l): passwords get read out and retyped.
_EASY_TO_READ = "abcdefghjkmnpqrstuvwxyz23456789"

# Every model with an `owner`. They are shared, so they outlive the user who created them.
OWNED_MODELS = (Monitor, NotificationChannel, StatusPage, MaintenanceWindow)


def set_temporary_password(user: User) -> str:
    """Save `user` with a new password and return it; only its hash is stored.

    It works until the user has logged in and chosen another one. Sessions that were opened
    with the old password end at once.
    """
    password = "-".join(get_random_string(4, _EASY_TO_READ) for _ in range(4))
    user.set_password(password)
    user.must_change_password = True
    user.save()
    return password


def end_sessions(user: User) -> None:
    """Log the user out everywhere and delete the user's API tokens.

    Django ignores the sessions of a locked user, but would accept them again as soon as the
    user is unlocked. Tokens of a locked user do not work either; deleting them means that
    unlocking the account does not bring them back.
    """
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        if session.get_decoded().get(SESSION_KEY) == str(user.pk):
            session.delete()
    user.api_tokens.all().delete()  # type: ignore[attr-defined]


@transaction.atomic
def delete_user(user: User, *, new_owner: User) -> None:
    """Delete the account and keep everything that the user created."""
    for model in OWNED_MODELS:
        model.objects.filter(owner=user).update(owner=new_owner)
    user.delete()
