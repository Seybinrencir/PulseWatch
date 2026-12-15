"""Maintenance windows (AGENTS.md 5.13): when they are in effect and what they change.

The schedule functions take the time as an argument. Elsewhere windows are placed around the
real current time, so no test needs time_machine. The API is in test_api.py, status pages
are in test_status_pages.py and metrics in test_metrics.py.
"""

import re
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone, translation

from pulsewatch.accounts import services as account_services
from pulsewatch.checks.dispatcher import dispatch_due
from pulsewatch.checks.models import CheckResult
from pulsewatch.incidents.models import Incident
from pulsewatch.incidents.services import STATE_FIELDS, evaluate
from pulsewatch.monitors import maintenance
from pulsewatch.monitors.models import WEEKDAYS, MaintenanceWindow, Monitor

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
LIST = reverse("monitors:maintenance_list")
CREATE = reverse("monitors:maintenance_create")
# English times end with "a.m." or "p.m.", so a sentence must not end right after one.
DOUBLE_PERIOD = re.compile(r"[ap]\.m\.\.")


def at(text):
    """A time in Berlin. 2026-12-14 is a Monday."""
    return datetime.fromisoformat(text).replace(tzinfo=BERLIN)


def once(start, end, **kwargs):
    return MaintenanceWindow(title="Upgrade", repeat="once", starts_at=start, ends_at=end, **kwargs)


def weekly(days, start, end, **kwargs):
    fields = {"start_time": time.fromisoformat(start), "end_time": time.fromisoformat(end)}
    return MaintenanceWindow(title="Backups", repeat="weekly", weekdays=days, **fields, **kwargs)


def add_window(owner, *monitors, start=-1, end=1, **kwargs):
    """A window that happens once, from `start` until `end` hours from now."""
    now = timezone.now()
    fields = {
        "title": "Upgrade",
        "repeat": "once",
        "starts_at": now + timedelta(hours=start),
        "ends_at": now + timedelta(hours=end),
        **kwargs,
    }
    window = MaintenanceWindow.objects.create(owner=owner, **fields)
    window.monitors.set(monitors)
    return window


@pytest.fixture
def berlin(settings):
    settings.TIME_ZONE = "Europe/Berlin"


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(owner=user, name="Shop", url="https://shop.example.com/")


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


def is_active(window, moment):
    return maintenance.current_period(window, moment) is not None


# --- When a window is in effect ----------------------------------------------------------


def test_a_window_that_happens_once():
    window = once(at("2026-12-20T02:00"), at("2026-12-20T04:00"))

    assert not is_active(window, at("2026-12-20T01:59"))
    assert is_active(window, at("2026-12-20T02:00"))
    assert is_active(window, at("2026-12-20T03:59"))
    assert not is_active(window, at("2026-12-20T04:00"))  # the end is not part of it


@pytest.mark.parametrize(
    ("moment", "active"),
    [
        ("2026-12-14T21:59", False),
        ("2026-12-14T22:00", True),
        ("2026-12-14T22:59", True),
        ("2026-12-14T23:00", False),
        ("2026-12-15T22:30", False),  # Tuesday
        ("2026-12-17T22:30", True),  # Thursday
    ],
)
def test_a_weekly_window(berlin, moment, active):
    assert is_active(weekly("mon,thu", "22:00", "23:00"), at(moment)) is active


@pytest.mark.parametrize(
    ("moment", "active"),
    [
        ("2026-12-13T23:30", True),  # Sunday
        ("2026-12-14T00:59", True),  # Monday morning, still from Sunday
        ("2026-12-14T01:00", False),
        ("2026-12-14T23:30", False),  # Monday is not one of its days
        ("2026-12-13T00:30", False),  # and Saturday neither
    ],
)
def test_a_weekly_window_over_midnight(berlin, moment, active):
    assert is_active(weekly("sun", "23:00", "01:00"), at(moment)) is active


def test_weekly_windows_are_in_the_time_zone_of_the_installation(settings):
    window = weekly("mon", "22:00", "23:00")
    moment = datetime(2026, 12, 14, 21, 30, tzinfo=UTC)  # 22:30 in Berlin

    settings.TIME_ZONE = "UTC"
    assert not is_active(window, moment)
    settings.TIME_ZONE = "Europe/Berlin"
    assert is_active(window, moment)


def test_weekly_windows_keep_their_local_time_when_the_clocks_change(berlin):
    window = weekly("sun", "03:00", "04:00")

    # Berlin moves its clocks from 02:00 to 03:00 on 2027-03-28.
    before = maintenance.next_period(window, at("2027-03-21T00:00"))
    after = maintenance.next_period(window, at("2027-03-28T00:00"))

    assert before.starts_at == datetime(2027, 3, 21, 2, tzinfo=UTC)
    assert after.starts_at == datetime(2027, 3, 28, 1, tzinfo=UTC)
    assert after.ends_at - after.starts_at == timedelta(hours=1)


def test_the_next_period(berlin):
    window = weekly("mon", "22:00", "23:00")

    coming = maintenance.next_period(window, at("2026-12-15T12:00"))  # a Tuesday
    running = maintenance.next_period(window, at("2026-12-14T22:30"))

    assert (coming.starts_at, coming.ends_at) == (at("2026-12-21T22:00"), at("2026-12-21T23:00"))
    assert running.starts_at == at("2026-12-14T22:00")
    assert running.is_active(at("2026-12-14T22:30"))
    assert not coming.is_active(at("2026-12-15T12:00"))


def test_the_next_period_of_a_window_that_happens_once():
    window = once(at("2026-12-20T02:00"), at("2026-12-20T04:00"))

    assert maintenance.next_period(window, at("2026-12-01T00:00")).starts_at == window.starts_at
    assert maintenance.next_period(window, at("2026-12-20T03:00")).starts_at == window.starts_at
    assert maintenance.next_period(window, at("2026-12-20T04:00")) is None


@pytest.mark.parametrize(
    "window",
    [
        once(None, at("2026-12-20T04:00")),
        weekly("", "22:00", "23:00"),
        MaintenanceWindow(title="Backups", repeat="weekly", weekdays="mon"),
    ],
    ids=["once without a start", "weekly without days", "weekly without times"],
)
def test_incomplete_windows_are_never_in_effect(berlin, window):
    assert maintenance.periods(window, at("2026-12-01T00:00"), at("2027-01-01T00:00")) == []
    assert maintenance.next_period(window, at("2026-12-14T22:30")) is None


@pytest.mark.parametrize(
    ("make", "text"),
    [
        (lambda: weekly("thu,mon", "22:00", "23:30"), "Every Mon, Thu, 10 p.m.–11:30 p.m."),
        (lambda: weekly(",".join(WEEKDAYS), "03:00", "04:00"), "Every day, 3 a.m.–4 a.m."),
        (
            lambda: once(at("2026-12-20T02:00"), at("2026-12-20T04:00")),
            "12/20/2026 2 a.m.–4 a.m.",
        ),
        (
            lambda: once(at("2026-12-20T22:00"), at("2026-12-21T02:00")),
            "12/20/2026 10 p.m. – 12/21/2026 2 a.m.",
        ),
    ],
)
def test_schedule_in_english(berlin, make, text):
    assert make().schedule == text


def test_schedule_in_turkish(berlin):
    with translation.override("tr"):
        assert weekly("mon,thu", "22:00", "23:30").schedule == "Her Pzt, Prş, 22:00–23:30"
        assert weekly(",".join(WEEKDAYS), "03:00", "04:00").schedule == "Her gün, 03:00–04:00"


def test_times_are_whole_minutes(user):
    window = weekly("mon", "22:00:30", "23:00:59.5", owner=user)

    window.full_clean()

    assert (window.start_time, window.end_time) == (time(22, 0), time(23, 0))


@pytest.mark.parametrize(
    ("fields", "invalid"),
    [
        ({"repeat": "once"}, {"starts_at", "ends_at"}),
        (
            {
                "repeat": "once",
                "starts_at": at("2026-12-20T02:00"),
                "ends_at": at("2026-12-20T02:00"),
            },
            {"ends_at"},
        ),
        ({"repeat": "weekly"}, {"weekdays", "start_time", "end_time"}),
        (
            {"repeat": "weekly", "weekdays": "someday", "start_time": "03:00", "end_time": "03:00"},
            {"weekdays", "end_time"},
        ),
    ],
)
def test_invalid_windows(user, fields, invalid):
    window = MaintenanceWindow(owner=user, title="Upgrade", **fields)

    with pytest.raises(ValidationError) as error:
        window.full_clean()

    assert set(error.value.message_dict) == invalid


def test_which_monitors_are_in_maintenance(user, monitor):
    later = Monitor.objects.create(owner=user, name="Blog", url="https://blog.example.com/")
    earlier = Monitor.objects.create(owner=user, name="Mail", url="https://mail.example.com/")
    add_window(user, monitor)
    add_window(user, later, start=1, end=2)
    add_window(user, earlier, start=-2, end=-1)

    assert maintenance.monitors_in_maintenance() == {monitor.pk}
    assert maintenance.in_maintenance(monitor.pk)
    assert not maintenance.in_maintenance(later.pk)
    assert not maintenance.in_maintenance(earlier.pk)


def test_a_weekly_window_in_the_database(user, monitor):
    now = timezone.localtime()
    window = MaintenanceWindow.objects.create(
        owner=user,
        title="Backups",
        repeat="weekly",
        weekdays=",".join(WEEKDAYS),
        start_time=(now - timedelta(hours=1)).time(),
        end_time=(now + timedelta(hours=1)).time(),
    )
    window.monitors.add(monitor)

    assert maintenance.monitors_in_maintenance() == {monitor.pk}


def test_maintenance_lasts_until_the_last_window_ends(user, monitor):
    add_window(user, monitor, end=1)
    last = add_window(user, monitor, end=3)

    assert maintenance.maintenance_end(monitor.pk) == last.ends_at
    assert maintenance.maintenance_end(monitor.pk, last.ends_at) is None


# --- What it changes -----------------------------------------------------------------------


def test_the_dispatcher_leaves_out_monitors_in_maintenance(
    user, monitor, django_capture_on_commit_callbacks
):
    other = Monitor.objects.create(owner=user, name="Mail", url="https://mail.example.com/")
    due = timezone.now() - timedelta(seconds=1)
    Monitor.objects.update(next_check_at=due)
    add_window(user, monitor)
    enqueued = []

    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due(lambda monitor_id, dispatched_at: enqueued.append(monitor_id))

    assert enqueued == [other.pk]
    monitor.refresh_from_db()
    assert monitor.next_check_at == due  # checked as soon as the window is over


def record(monitor, ok, at=None):
    """Store one result and evaluate it the way run_check does."""
    with transaction.atomic():
        locked = Monitor.objects.select_for_update().only(*STATE_FIELDS).get(pk=monitor.pk)
        result = CheckResult.objects.create(
            monitor=monitor,
            checked_at=at or timezone.now(),
            ok=ok,
            error_type="" if ok else "status",
            error_detail="" if ok else "expected status 200, got 503",
        )
        transition = evaluate(locked, result)
    monitor.refresh_from_db()
    return transition


def test_results_in_maintenance_are_kept_but_change_nothing(user, monitor):
    add_window(user, monitor)

    transitions = [record(monitor, ok=False) for _ in range(5)]

    assert transitions == [None] * 5
    assert monitor.state == Monitor.State.UNKNOWN
    assert monitor.consecutive_failures == 0
    assert not Incident.objects.exists()
    assert CheckResult.objects.filter(monitor=monitor).count() == 5


def test_the_time_of_the_check_decides(user, monitor):
    window = add_window(user, monitor)

    record(monitor, ok=True, at=window.starts_at - timedelta(seconds=1))
    record(monitor, ok=False, at=window.starts_at)
    record(monitor, ok=False, at=window.ends_at)

    assert monitor.state == Monitor.State.UP
    assert monitor.consecutive_failures == 1


def test_an_open_incident_stays_open(user, monitor):
    start = timezone.now() - timedelta(hours=2)
    for minute in range(3):
        record(monitor, ok=False, at=start + timedelta(minutes=minute))
    add_window(user, monitor)

    record(monitor, ok=True)

    assert monitor.state == Monitor.State.DOWN
    assert Incident.objects.get().resolved_at is None


def test_deleting_a_user_hands_over_their_windows(user, make_user, monitor):
    window = add_window(make_user("bob", "editor"), monitor)

    account_services.delete_user(window.owner, new_owner=user)

    window.refresh_from_db()
    assert window.owner == user


# --- Pages ---------------------------------------------------------------------------------


def form_data(monitor, **changes):
    data = {
        "title": "Database upgrade",
        "repeat": "once",
        "starts_at": "2030-01-05T02:00",
        "ends_at": "2030-01-05T04:00",
        "start_time": "",
        "end_time": "",
        "monitors": [monitor.pk],
    }
    return {key: value for key, value in {**data, **changes}.items() if value is not None}


def test_add_a_window_that_happens_once(logged_in, user, monitor):
    response = logged_in.post(CREATE, form_data(monitor))

    assert response.status_code == 302
    assert response.url == LIST
    window = MaintenanceWindow.objects.get()
    assert window.owner == user
    assert window.title == "Database upgrade"
    assert window.starts_at == timezone.make_aware(datetime(2030, 1, 5, 2))
    assert window.ends_at == timezone.make_aware(datetime(2030, 1, 5, 4))
    assert list(window.monitors.all()) == [monitor]
    assert "Maintenance window “Database upgrade” added." in logged_in.get(LIST).content.decode()


def test_add_a_weekly_window(logged_in, monitor):
    data = form_data(
        monitor,
        repeat="weekly",
        weekdays=["thu", "mon"],
        start_time="23:00",
        end_time="01:00",
        starts_at="not a time",  # belongs to the other kind: ignored
    )

    response = logged_in.post(CREATE, data)

    assert response.status_code == 302
    window = MaintenanceWindow.objects.get()
    assert window.repeat == "weekly"
    assert window.weekdays == "mon,thu"
    assert (window.start_time, window.end_time) == (time(23), time(1))
    assert window.starts_at is None


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"title": ""}, "title", "This field is required."),
        ({"ends_at": ""}, "ends_at", "This field is required."),
        ({"ends_at": "2030-01-05T01:00"}, "ends_at", "The end must be after the start."),
        ({"monitors": None}, "monitors", "Choose at least one monitor."),
        (
            {"repeat": "daily"},
            "repeat",
            "Select a valid choice. daily is not one of the available choices.",
        ),
        ({"repeat": "weekly", "start_time": "03:00"}, "weekdays", "Choose at least one day."),
        ({"repeat": "weekly", "weekdays": ["mon"]}, "start_time", "This field is required."),
        (
            {"repeat": "weekly", "weekdays": ["sometimes"]},
            "weekdays",
            "Select a valid choice. sometimes is not one of the available choices.",
        ),
        (
            {"repeat": "weekly", "weekdays": ["mon"], "start_time": "03:00", "end_time": "03:00"},
            "end_time",
            "The end must differ from the start.",
        ),
    ],
)
def test_invalid_windows_are_refused(logged_in, monitor, changes, field, message):
    response = logged_in.post(CREATE, form_data(monitor, **changes))

    assert response.status_code == 200
    assert message in response.context["form"].errors[field]
    assert not MaintenanceWindow.objects.exists()


def test_the_form_shows_the_saved_values(logged_in, user, monitor):
    window = MaintenanceWindow.objects.create(
        owner=user,
        title="Backups",
        repeat="weekly",
        weekdays="mon,thu",
        start_time=time(23),
        end_time=time(1),
        starts_at=timezone.make_aware(datetime(2030, 1, 5, 2)),
    )
    window.monitors.add(monitor)

    content = logged_in.get(reverse("monitors:maintenance_edit", args=[window.pk])).content
    content = content.decode()

    assert 'value="2030-01-05T02:00"' in content
    assert 'value="23:00"' in content
    assert 'type="checkbox" name="weekdays" value="mon" id="id_weekdays_0" checked' in content
    assert 'name="weekdays" value="tue" id="id_weekdays_1">' in content
    assert 'type="radio" name="repeat" value="weekly"' in content
    assert "data-show-when-repeat" in content


def test_edit_a_window(logged_in, make_user, monitor):
    window = add_window(make_user("bob", "editor"), monitor)

    response = logged_in.post(
        reverse("monitors:maintenance_edit", args=[window.pk]), form_data(monitor, title="Moved")
    )

    assert response.status_code == 302
    window.refresh_from_db()
    assert window.title == "Moved"
    assert window.owner.username == "bob"  # an edit keeps the owner


def test_delete_a_window(logged_in, user, monitor):
    window = add_window(user, monitor, title="Database upgrade")
    url = reverse("monitors:maintenance_delete", args=[window.pk])

    assert "Delete “Database upgrade”?" in logged_in.get(url).content.decode()
    response = logged_in.post(url)

    assert response.url == LIST
    assert not MaintenanceWindow.objects.exists()
    assert Monitor.objects.filter(pk=monitor.pk).exists()


def test_the_list_shows_running_windows_first(logged_in, user, monitor):
    add_window(user, monitor, title="Over", start=-3, end=-2)
    add_window(user, monitor, title="Later", start=5, end=6)
    add_window(user, monitor, title="Soon", start=1, end=2)
    add_window(user, monitor, title="Now")

    response = logged_in.get(LIST)

    assert [window.title for window, _period in response.context["rows"]] == [
        "Now",
        "Soon",
        "Later",
        "Over",
    ]
    content = response.content.decode()
    assert '<span class="badge badge-maintenance">Ongoing</span>' in content
    assert content.count('<span class="badge">Planned</span>') == 2
    assert '<span class="badge">Over</span>' in content


def test_an_empty_list(logged_in):
    assert "No maintenance windows yet." in logged_in.get(LIST).content.decode()


def test_the_dashboard_shows_maintenance(logged_in, user, monitor):
    add_window(user, monitor, title="Database upgrade")

    content = logged_in.get("/").content.decode()

    assert "Maintenance now" in content
    assert "“Database upgrade” runs until" in content
    assert '<span class="badge badge-maintenance">Maintenance</span>' in content
    assert not DOUBLE_PERIOD.search(content)


def test_the_dashboard_without_maintenance(logged_in, user, monitor):
    add_window(user, monitor, start=1, end=2)

    content = logged_in.get("/").content.decode()

    assert "Maintenance now" not in content
    assert "badge-maintenance" not in content


def test_the_monitor_page_shows_maintenance(logged_in, user, monitor):
    add_window(user, monitor, title="Database upgrade")
    add_window(user, monitor, title="Over", start=-3, end=-2)

    content = logged_in.get(reverse("monitors:detail", args=[monitor.pk])).content.decode()

    assert "In maintenance until" in content
    assert "results of “Check now” do not change the state" in content
    assert not DOUBLE_PERIOD.search(content)
    assert "Database upgrade <span" in content
    assert "Over <span" not in content


def test_viewers_read_that_the_monitor_is_not_checked(client, make_user, user, monitor):
    add_window(user, monitor)
    client.force_login(make_user("bob", "viewer"))

    content = client.get(reverse("monitors:detail", args=[monitor.pk])).content.decode()

    assert "and not checked." in content
    assert "Check now" not in content


def test_the_pages_in_turkish(client, make_user, user, monitor):
    add_window(user, monitor, title="Veritabanı")
    client.force_login(make_user("bob", "editor", language="tr"))

    listing = client.get(LIST).content.decode()
    dashboard = client.get("/").content.decode()

    assert "Bakım pencereleri" in listing
    assert "Sürüyor" in listing
    assert "Şu an bakımda" in dashboard
