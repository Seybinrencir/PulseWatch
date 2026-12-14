from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.utils import timezone

from pulsewatch.monitors.models import Monitor

pytestmark = pytest.mark.django_db


def make_monitor(owner, **kwargs):
    defaults = {"name": "Example", "type": Monitor.Type.HTTP, "url": "https://example.com"}
    defaults.update(kwargs)
    return Monitor.objects.create(owner=owner, **defaults)


def test_defaults(user):
    monitor = make_monitor(user)

    assert monitor.state == Monitor.State.UNKNOWN
    assert monitor.interval_s == 60
    assert monitor.fail_threshold == 3
    assert monitor.recover_threshold == 1
    assert monitor.is_active


def test_first_check_is_spread_within_the_interval(user):
    before = timezone.now()
    monitor = make_monitor(user, interval_s=120)

    assert before <= monitor.next_check_at <= before + timedelta(seconds=120)


def test_existing_next_check_at_is_kept(user):
    when = timezone.now() + timedelta(hours=1)
    monitor = make_monitor(user, next_check_at=when)

    assert monitor.next_check_at == when


def test_interval_below_30_seconds_is_rejected_by_the_database(user):
    with pytest.raises(IntegrityError):
        make_monitor(user, interval_s=10)


def test_interval_below_30_seconds_fails_validation(user):
    monitor = Monitor(owner=user, name="Fast", url="https://example.com", interval_s=10)

    with pytest.raises(ValidationError) as excinfo:
        monitor.full_clean()

    assert "interval_s" in excinfo.value.message_dict


@pytest.mark.parametrize(
    ("fields", "error_field"),
    [
        ({"type": Monitor.Type.HTTP, "url": ""}, "url"),
        ({"type": Monitor.Type.KEYWORD, "url": "https://example.com", "keyword": ""}, "keyword"),
        ({"type": Monitor.Type.TCP, "host": "", "port": 22}, "host"),
        ({"type": Monitor.Type.TCP, "host": "example.com", "port": None}, "port"),
        ({"type": Monitor.Type.SSL, "host": ""}, "host"),
    ],
)
def test_type_specific_fields_are_required(user, fields, error_field):
    monitor = Monitor(owner=user, name="Check", **fields)

    with pytest.raises(ValidationError) as excinfo:
        monitor.full_clean()

    assert error_field in excinfo.value.message_dict


@pytest.mark.parametrize("host", ["https://example.com", "example.com:22", "a b", "1.2.3.999"])
def test_host_must_be_a_plain_name_or_address(user, host):
    monitor = Monitor(owner=user, name="Check", type=Monitor.Type.TCP, host=host, port=22)

    with pytest.raises(ValidationError) as excinfo:
        monitor.full_clean()

    assert list(excinfo.value.message_dict) == ["host"]


def test_ssl_monitors_use_port_443_by_default(user):
    monitor = Monitor(owner=user, name="Check", type=Monitor.Type.SSL, host="example.com")

    monitor.full_clean()

    assert monitor.port == 443


@pytest.mark.parametrize(
    ("fields", "target"),
    [
        ({"type": "http", "url": "https://example.com/a"}, "https://example.com/a"),
        ({"type": "keyword", "url": "https://example.com/a"}, "https://example.com/a"),
        ({"type": "tcp", "host": "example.com", "port": 22}, "example.com:22"),
        ({"type": "ssl", "host": "2606:4700::1111", "port": 443}, "[2606:4700::1111]:443"),
    ],
)
def test_target(fields, target):
    assert Monitor(**fields).target == target


@pytest.mark.parametrize(
    ("left", "days"),
    [
        (timedelta(days=45, hours=1), 45),
        (timedelta(hours=5), 0),
        (timedelta(hours=-5), -1),
    ],
)
def test_cert_days_left(left, days):
    assert Monitor(cert_expires_at=timezone.now() + left).cert_days_left == days
    assert Monitor().cert_days_left is None
