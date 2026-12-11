"""Fernet helpers and EncryptedJSONField (AGENTS.md 5.6)."""

import json

import pytest
from cryptography.fernet import Fernet
from django.core import serializers
from django.core.exceptions import ImproperlyConfigured
from django.db import connection

from pulsewatch.core.checks import fernet_key_check
from pulsewatch.core.encryption import DecryptionError, decrypt, encrypt
from pulsewatch.monitors.models import Monitor

OTHER_KEY = Fernet.generate_key().decode()


def test_round_trip():
    token = encrypt("şifre: gizli")

    assert token != "şifre: gizli"
    assert decrypt(token) == "şifre: gizli"


def test_wrong_key_raises_without_leaking(settings):
    token = encrypt("top secret")
    settings.FERNET_KEY = OTHER_KEY

    with pytest.raises(DecryptionError) as info:
        decrypt(token)

    assert "top secret" not in str(info.value)
    assert token not in str(info.value)


def test_key_rotation(settings):
    old_key = settings.FERNET_KEY
    token = encrypt("rotate me")

    settings.FERNET_KEY = f"{OTHER_KEY},{old_key}"

    assert decrypt(token) == "rotate me"  # old key still decrypts
    new_token = encrypt("rotate me")
    settings.FERNET_KEY = OTHER_KEY
    assert decrypt(new_token) == "rotate me"  # new key encrypts


@pytest.mark.parametrize("value", ["", "  ", "not-a-key"])
def test_missing_or_invalid_key(settings, value):
    settings.FERNET_KEY = value

    with pytest.raises(ImproperlyConfigured):
        encrypt("x")
    errors = fernet_key_check()
    assert [e.id for e in errors] == ["pulsewatch.E001"]


def test_system_check_passes_with_a_valid_key():
    assert fernet_key_check() == []


@pytest.mark.django_db
def test_monitor_headers_are_stored_encrypted(user):
    monitor = Monitor.objects.create(
        owner=user,
        name="API",
        url="https://example.com/",
        headers={"Authorization": "Bearer very-secret-token"},
    )

    with connection.cursor() as cursor:
        cursor.execute("SELECT headers FROM monitors_monitor WHERE id = %s", [monitor.pk])
        (stored,) = cursor.fetchone()

    assert "very-secret-token" not in stored
    assert "Authorization" not in stored
    assert json.loads(decrypt(stored)) == {"Authorization": "Bearer very-secret-token"}

    monitor.refresh_from_db()
    assert monitor.headers == {"Authorization": "Bearer very-secret-token"}


@pytest.mark.django_db
def test_headers_default_to_empty_dict(user):
    monitor = Monitor.objects.create(owner=user, name="Plain", url="https://example.com/")

    monitor.refresh_from_db()
    assert monitor.headers == {}
    assert monitor.header_names == []


@pytest.mark.django_db
def test_dumpdata_writes_ciphertext_and_loads_back(user):
    monitor = Monitor.objects.create(
        owner=user, name="API", url="https://example.com/", headers={"X-Key": "s3cr3t"}
    )

    dumped = serializers.serialize("json", Monitor.objects.filter(pk=monitor.pk))

    assert "s3cr3t" not in dumped
    (loaded,) = serializers.deserialize("json", dumped)
    assert loaded.object.headers == {"X-Key": "s3cr3t"}
