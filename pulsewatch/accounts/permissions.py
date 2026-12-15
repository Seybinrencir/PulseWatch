"""Who may do what (AGENTS.md 5.11).

Every user sees the same monitors, channels and status pages. A view that changes something
has one of the decorators below; one that only shows something has Django's `login_required`.
tests/test_roles.py knows every address and who may open it.
"""

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

View = Callable[..., HttpResponse]


def _allowed_if(permission: str) -> Callable[[View], View]:
    """Ask for a login first, then answer 403 unless the user has the `permission`."""

    def decorator(view: View) -> View:
        @wraps(view)
        def checked(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if not getattr(request.user, permission):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return login_required(checked)

    return decorator


editor_required = _allowed_if("can_edit")
admin_required = _allowed_if("can_manage_users")
