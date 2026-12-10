"""Shared fixtures.

Translations are compiled from `locale/**/django.po` with polib before the test session,
so tests do not need GNU gettext installed. CI and the Docker image still compile with
Django's `compilemessages` to catch broken .po files.
"""

from pathlib import Path

import polib
import pytest

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"


def pytest_sessionstart(session: pytest.Session) -> None:
    for po_path in LOCALE_DIR.glob("*/LC_MESSAGES/django.po"):
        polib.pofile(str(po_path)).save_as_mofile(str(po_path.with_suffix(".mo")))


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user(username="alice", password="s3cret-pass")
