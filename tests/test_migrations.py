"""Upgrades of an existing installation."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.fixture
def migrate():
    """Move the test database to a state in the past, and back to the present afterwards."""

    def _migrate(*targets):
        executor = MigrationExecutor(connection)
        return executor.migrate(list(targets)).apps

    yield _migrate
    _migrate(*MigrationExecutor(connection).loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
def test_users_of_v02_keep_what_they_could_do(migrate):
    old = migrate(("accounts", "0001_initial")).get_model("accounts", "User")
    old.objects.create(username="admin", is_superuser=True, is_staff=True, language="tr")
    old.objects.create(username="odd", is_superuser=True, is_staff=False)
    old.objects.create(username="staff", is_staff=True)
    old.objects.create(username="plain", is_active=False)

    new = migrate(("accounts", "0002_roles")).get_model("accounts", "User")

    fields = ("username", "role", "is_staff", "is_superuser", "is_active", "must_change_password")
    assert list(new.objects.order_by("pk").values_list(*fields)) == [
        ("admin", "admin", True, True, True, False),
        ("odd", "admin", True, True, True, False),
        ("staff", "editor", False, False, True, False),
        ("plain", "editor", False, False, False, False),
    ]
    assert new.objects.get(username="admin").language == "tr"
