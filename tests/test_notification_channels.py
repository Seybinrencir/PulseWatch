"""What each channel sends and how it reports failures. No network, no SMTP server."""

import hashlib
import hmac
import json
import smtplib
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from django.core import mail
from django.utils import translation

from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.models import Monitor
from pulsewatch.notifications.channels import SENDERS, SendError
from pulsewatch.notifications.messages import delivery_message, format_duration
from pulsewatch.notifications.models import NotificationDelivery
from pulsewatch.notifications.outbox import send_test
from tests.conftest import BOT_TOKEN
from tests.engine.conftest import PUBLIC_IP, respond

pytestmark = pytest.mark.django_db

STARTED = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(
        owner=user, name="Shop <main> & API", url="https://bob:hunter2@shop.example.com/?a=1&b=2"
    )


@pytest.fixture
def send(monitor):
    """Render and send one event to a channel, the way the outbox does."""

    def _send(channel, event="down", cause="status", cause_detail="expected status 200, got 503"):
        incident = Incident.objects.create(
            monitor=monitor,
            started_at=STARTED,
            detected_at=STARTED,
            last_failure_at=STARTED,
            resolved_at=STARTED + timedelta(minutes=12) if event == "up" else None,
            cause=cause,
            cause_detail=cause_detail,
        )
        delivery = NotificationDelivery.objects.create(
            channel=channel, incident=incident, event=event
        )
        with translation.override(channel.language):
            SENDERS[channel.kind](channel, delivery_message(delivery))
        return delivery

    return _send


# --- Telegram ----------------------------------------------------------------------


def telegram_payload(route):
    return json.loads(route.calls.last.request.content)


def test_telegram_down_message(make_channel, telegram_api, send):
    send(make_channel())

    request = telegram_api.calls.last.request
    assert request.headers["host"] == "api.telegram.org"
    payload = telegram_payload(telegram_api)
    assert payload["chat_id"] == "-100123"
    assert payload["parse_mode"] == "HTML"
    assert payload["link_preview_options"] == {"is_disabled": True}
    assert payload["text"].splitlines() == [
        "🔴 <b>DOWN: Shop &lt;main&gt; &amp; API</b>",
        "https://shop.example.com/?a=1&amp;b=2",
        "Cause: Unexpected status code (expected status 200, got 503)",
        "Down since: 12/12/2026 10 a.m. (UTC)",
    ]


def test_telegram_up_message_has_the_outage_duration(make_channel, telegram_api, send):
    send(make_channel(), event="up")

    text = telegram_payload(telegram_api)["text"]
    assert text.startswith("🟢 <b>UP: Shop")
    assert "Downtime: 12 minutes" in text
    assert "Recovered: 12/12/2026 10:12 a.m. (UTC)" in text


def test_telegram_message_in_turkish(make_channel, telegram_api, send):
    send(make_channel(language="tr"))
    down = telegram_payload(telegram_api)["text"]
    send(make_channel(language="tr"), event="up")
    up = telegram_payload(telegram_api)["text"]

    assert "ÇÖKTÜ: Shop" in down
    assert "Neden: Beklenmeyen durum kodu" in down
    assert "DÜZELDİ: Shop" in up
    assert "Kesinti süresi: 12 dakika" in up


@pytest.mark.parametrize(
    ("language", "cause"),
    [
        ("en", "Cause: Certificate expires soon (expires in 13 days, on 2026-12-25)"),
        ("tr", "Neden: Sertifikanın süresi dolmak üzere (expires in 13 days, on 2026-12-25)"),
    ],
)
def test_message_for_an_expiring_certificate(
    make_channel, telegram_api, send, monitor, language, cause
):
    Monitor.objects.filter(pk=monitor.pk).update(type="ssl", host="example.com", port=443)
    monitor.refresh_from_db()

    send(
        make_channel(language=language),
        cause="cert_expiring",
        cause_detail="expires in 13 days, on 2026-12-25",
    )

    lines = telegram_payload(telegram_api)["text"].splitlines()
    assert lines[1:3] == ["example.com:443", cause]


def test_telegram_429_honours_retry_after(make_channel, telegram_api, send):
    body = {
        "ok": False,
        "error_code": 429,
        "description": "Too Many Requests: retry after 400",
        "parameters": {"retry_after": 400},
    }
    telegram_api.mock(side_effect=respond(429, json.dumps(body)))

    with pytest.raises(SendError) as error:
        send(make_channel())

    assert error.value.permanent is False
    assert error.value.retry_after == 400


@pytest.mark.parametrize(
    ("status", "description"),
    [
        (400, "Bad Request: chat not found"),
        (401, "Unauthorized"),
        (403, "Forbidden: bot was blocked by the user"),
    ],
)
def test_telegram_client_errors_are_permanent(
    make_channel, telegram_api, send, status, description
):
    body = json.dumps({"ok": False, "error_code": status, "description": description})
    telegram_api.mock(side_effect=respond(status, body))

    with pytest.raises(SendError) as error:
        send(make_channel())

    assert error.value.permanent is True
    assert error.value.detail == f"Telegram answered with {status}: {description}"


@pytest.mark.parametrize("body", ["", "<html>Bad Gateway</html>", "[]", '{"parameters": 1}'])
def test_telegram_server_errors_are_retried(make_channel, telegram_api, send, body):
    telegram_api.mock(side_effect=respond(502, body))

    with pytest.raises(SendError) as error:
        send(make_channel())

    assert error.value.permanent is False


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError(f"failed for https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"),
        httpx.ReadTimeout(f"timeout for /bot{BOT_TOKEN}/sendMessage"),
        respond(404, json.dumps({"ok": False, "description": f"no such bot{BOT_TOKEN}"})),
        respond(302, headers={"location": f"https://evil.example/bot{BOT_TOKEN}"}),
        RuntimeError(f"bug while calling /bot{BOT_TOKEN}/"),
    ],
)
def test_bot_token_never_reaches_errors_or_logs(make_channel, telegram_api, caplog, failure):
    caplog.set_level("DEBUG")
    telegram_api.mock(side_effect=failure)

    with pytest.raises(SendError) as error:
        send_test(make_channel())

    secret = BOT_TOKEN.partition(":")[2]
    assert secret not in error.value.detail
    assert secret not in caplog.text


# --- Webhook -----------------------------------------------------------------------


@pytest.fixture
def hook(notification_network):
    return notification_network.post(f"https://{PUBLIC_IP}/in").mock(side_effect=respond(204))


def test_webhook_payload(make_channel, hook, send, monitor):
    delivery = send(make_channel("webhook"), event="up")

    request = hook.calls.last.request
    assert request.headers["content-type"] == "application/json"
    assert request.headers["user-agent"].startswith("PulseWatch/")
    assert "X-PulseWatch-Signature" not in request.headers
    payload = json.loads(request.content)
    assert datetime.fromisoformat(payload.pop("sent_at"))
    assert payload.pop("title") == "UP: Shop <main> & API"
    assert "Downtime: 12 minutes" in payload.pop("message")
    assert payload == {
        "event": "up",
        "delivery_id": delivery.pk,
        "monitor": {
            "id": monitor.pk,
            "name": "Shop <main> & API",
            "type": "http",
            "url": "https://shop.example.com/?a=1&b=2",
            "host": None,
            "port": None,
        },
        "incident": {
            "id": delivery.incident_id,
            "started_at": "2026-12-12T10:00:00+00:00",
            "resolved_at": "2026-12-12T10:12:00+00:00",
            "duration_s": 720,
            "cause": "status",
            "cause_detail": "expected status 200, got 503",
        },
    }


def test_webhook_payload_of_a_monitor_without_url(make_channel, hook, send, monitor):
    # The URL is left over from when it was an HTTP monitor.
    Monitor.objects.filter(pk=monitor.pk).update(type="tcp", host="db.example.com", port=5432)
    monitor.refresh_from_db()

    send(make_channel("webhook"))

    payload = json.loads(hook.calls.last.request.content)
    assert payload["monitor"] == {
        "id": monitor.pk,
        "name": "Shop <main> & API",
        "type": "tcp",
        "url": None,
        "host": "db.example.com",
        "port": 5432,
    }
    assert "\ndb.example.com:5432\n" in payload["message"]
    assert "shop.example.com" not in hook.calls.last.request.content.decode()


def test_webhook_is_signed_over_the_raw_body(make_channel, hook, send):
    config = {"url": "https://hooks.example.com/in", "secret": "s3cret"}
    send(make_channel("webhook", config=config))

    request = hook.calls.last.request
    digest = hmac.new(b"s3cret", request.content, hashlib.sha256).hexdigest()
    assert request.headers["X-PulseWatch-Signature"] == f"sha256={digest}"


def test_webhook_text_is_translated_but_codes_are_not(make_channel, hook, send):
    send(make_channel("webhook", language="tr"))

    payload = json.loads(hook.calls.last.request.content)
    assert payload["title"].startswith("ÇÖKTÜ: ")
    assert payload["event"] == "down"
    assert payload["incident"]["cause"] == "status"
    assert payload["incident"]["resolved_at"] is None


def test_webhook_errors(make_channel, hook, send):
    hook.mock(side_effect=respond(503, headers={"retry-after": "120"}))
    with pytest.raises(SendError) as error:
        send(make_channel("webhook"))
    assert error.value.detail == "the webhook answered with status 503"
    assert error.value.retry_after == 120
    assert error.value.permanent is False


def test_webhook_redirects_are_not_followed(make_channel, hook, notification_network, send):
    other = notification_network.route(path="/elsewhere").mock(side_effect=respond(200))
    hook.mock(side_effect=respond(301, headers={"location": "/elsewhere"}))

    with pytest.raises(SendError, match="redirect 301"):
        send(make_channel("webhook"))

    assert not other.called


@pytest.mark.parametrize(
    "url", ["http://nas.lan/hook", "http://127.0.0.1/hook", "http://169.254.169.254/hook"]
)
def test_webhook_goes_through_netguard(make_channel, notification_network, send, url):
    anything = notification_network.route().mock(side_effect=respond(200))

    with pytest.raises(SendError, match="not an allowed target") as error:
        send(make_channel("webhook", config={"url": url}))

    assert error.value.permanent is True
    assert not anything.called


# --- Email -------------------------------------------------------------------------


@pytest.fixture
def smtp(settings):
    settings.EMAIL_HOST = "smtp.example.com"
    settings.DEFAULT_FROM_EMAIL = "pulsewatch@example.com"


def test_email_has_text_and_html(make_channel, smtp, send):
    recipients = ["ops@example.com", "dev@example.com"]
    send(make_channel("email", config={"recipients": recipients}))

    (message,) = mail.outbox
    assert message.to == recipients
    assert message.from_email == "pulsewatch@example.com"
    assert message.subject == "DOWN: Shop <main> & API"
    assert "Cause: Unexpected status code (expected status 200, got 503)" in message.body
    ((html, mimetype),) = message.alternatives
    assert mimetype == "text/html"
    assert "DOWN: Shop &lt;main&gt; &amp; API" in html
    assert "<main>" not in html
    assert "hunter2" not in message.body + html


def test_email_in_turkish(make_channel, smtp, send):
    send(make_channel("email", language="tr"), event="up")

    (message,) = mail.outbox
    assert message.subject.startswith("DÜZELDİ: ")
    assert "Kesinti süresi: 12 dakika" in message.body
    assert '<html lang="tr">' in message.alternatives[0][0]


def test_line_breaks_in_a_monitor_name_cannot_add_headers(make_channel, smtp, send, monitor):
    Monitor.objects.filter(pk=monitor.pk).update(name="x\r\nBcc: victim@example.com")
    monitor.refresh_from_db()

    send(make_channel("email"))

    assert mail.outbox[0].subject == "DOWN: x Bcc: victim@example.com"


def test_email_without_a_mail_server(make_channel, settings, send):
    settings.EMAIL_HOST = ""

    with pytest.raises(SendError, match="set EMAIL_HOST") as error:
        send(make_channel("email"))

    assert error.value.permanent is True
    assert mail.outbox == []


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (smtplib.SMTPAuthenticationError(535, b"bad pw hunter2"), "login failed (535)"),
        (smtplib.SMTPRecipientsRefused({}), "refused all recipients"),
        (smtplib.SMTPServerDisconnected("hunter2"), "closed the connection"),
        (TimeoutError("hunter2"), "no answer from the mail server"),
        (ConnectionRefusedError("hunter2"), "ConnectionRefusedError"),
    ],
)
def test_email_errors_are_described_without_server_text(
    make_channel, smtp, send, monkeypatch, failure, expected
):
    def fail(self, fail_silently=False):
        raise failure

    monkeypatch.setattr("django.core.mail.EmailMultiAlternatives.send", fail)

    with pytest.raises(SendError) as error:
        send(make_channel("email"))

    assert expected in error.value.detail
    assert "hunter2" not in error.value.detail
    assert error.value.permanent is False


# --- Shared ------------------------------------------------------------------------


def test_test_message_uses_the_channel_language(make_channel, telegram_api):
    send_test(make_channel(name="Ops", language="en"))
    assert "PulseWatch test notification" in telegram_payload(telegram_api)["text"]

    send_test(make_channel(name="Ops", language="tr"))
    assert "PulseWatch test bildirimi" in telegram_payload(telegram_api)["text"]


def test_telegram_message_fits_the_limit(make_channel, telegram_api, send, monitor):
    Monitor.objects.filter(pk=monitor.pk).update(
        name="&" * 120, url="https://shop.example.com/?" + "&" * 2000
    )
    monitor.refresh_from_db()

    send(make_channel())

    assert len(telegram_payload(telegram_api)["text"]) < 4096


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "0 seconds"), (1, "1 second"), (59, "59 seconds"), (3 * 3600 + 120, "3 hours, 2 minutes")],
)
def test_format_duration(seconds, expected):
    assert format_duration(timedelta(seconds=seconds)) == expected
