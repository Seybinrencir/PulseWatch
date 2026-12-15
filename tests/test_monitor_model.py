from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.utils import timezone

from pulsewatch.engine.dns import RECORD_TYPES
from pulsewatch.monitors.models import EXPECTED_ANSWER_HINTS, Monitor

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
        ({"type": Monitor.Type.DNS, "host": ""}, "host"),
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
        ({"type": "dns", "host": "example.com", "record_type": "A"}, "example.com A"),
        (
            {"type": "dns", "host": "example.com", "record_type": "MX", "dns_server": "9.9.9.9"},
            "example.com MX @9.9.9.9",
        ),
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


# --- DNS -------------------------------------------------------------------------------------


def dns_monitor(owner, **kwargs):
    return Monitor(owner=owner, name="DNS", type=Monitor.Type.DNS, host="example.com", **kwargs)


def test_record_types_are_those_of_the_engine():
    assert tuple(Monitor.RecordType.values) == RECORD_TYPES
    assert set(EXPECTED_ANSWER_HINTS) == set(RECORD_TYPES)


def test_dns_monitors_look_up_names_not_addresses(user):
    monitor = Monitor(owner=user, name="DNS", type=Monitor.Type.DNS, host="93.184.216.34")

    with pytest.raises(ValidationError) as excinfo:
        monitor.full_clean()

    assert list(excinfo.value.message_dict) == ["host"]


def test_the_dns_server_is_an_address_in_its_short_form(user):
    monitor = dns_monitor(user, dns_server="2606:4700:4700:0:0:0:0:1111")

    monitor.full_clean()

    assert monitor.dns_server == "2606:4700:4700::1111"


@pytest.mark.parametrize("server", ["dns.example.com", "9.9.9.9:53", "https://dns.example/q"])
def test_the_dns_server_must_be_an_address(user, server):
    with pytest.raises(ValidationError) as excinfo:
        dns_monitor(user, dns_server=server).full_clean()

    assert excinfo.value.message_dict == {"dns_server": ["Enter an IP address, e.g. 9.9.9.9."]}


@pytest.mark.parametrize(
    ("record_type", "expected_answer"),
    [
        ("A", "93.184.216.34"),
        ("AAAA", "2001:db8::1"),
        ("CNAME", "www.example.com."),
        ("MX", "mail.example.com"),
        ("MX", "10 mail.example.com"),
        ("NS", "ns1.example.com"),
        ("TXT", "v=spf1 -all"),
    ],
)
def test_expected_answers_that_fit_the_record_type(user, record_type, expected_answer):
    dns_monitor(user, record_type=record_type, expected_answer=expected_answer).full_clean()


@pytest.mark.parametrize(
    ("record_type", "expected_answer"),
    [
        ("A", "2001:db8::1"),
        ("AAAA", "93.184.216.34"),
        ("CNAME", "93.184.216.34"),
        ("MX", "10 20 mail.example.com"),
        ("NS", "not a name"),
        ("TXT", '""'),
    ],
)
def test_expected_answers_that_do_not(user, record_type, expected_answer):
    monitor = dns_monitor(user, record_type=record_type, expected_answer=expected_answer)

    with pytest.raises(ValidationError) as excinfo:
        monitor.full_clean()

    assert excinfo.value.message_dict == {
        "expected_answer": [str(EXPECTED_ANSWER_HINTS[record_type])]
    }


def test_dns_settings_are_only_checked_for_dns_monitors(user):
    monitor = Monitor(
        owner=user, name="Web", url="https://example.com/", record_type="A", expected_answer="x"
    )

    monitor.full_clean()
