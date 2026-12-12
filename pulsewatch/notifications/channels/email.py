"""Email channel. The SMTP server comes from `.env`, the recipients from the channel."""

import smtplib
import socket
import ssl

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

from ..messages import Message
from ..models import NotificationChannel
from .base import SendError


def send(channel: NotificationChannel, message: Message) -> None:
    recipients = channel.config.get("recipients")
    if not recipients:
        raise SendError("the channel has no recipients", permanent=True)
    if not settings.EMAIL_HOST:
        raise SendError("no mail server configured: set EMAIL_HOST in .env", permanent=True)

    mail = EmailMultiAlternatives(
        subject=message.title,
        body=message.text() + "\n",
        to=recipients,
        # Keeps out-of-office replies away.
        headers={"Auto-Submitted": "auto-generated"},
    )
    html = render_to_string("notifications/email/message.html", {"message": message})
    mail.attach_alternative(html, "text/html")
    try:
        mail.send()
    except OSError as exc:  # smtplib's exceptions are OSErrors too
        raise SendError(_describe(exc)) from None


def _describe(exc: OSError) -> str:
    """Fixed English wording: server replies can quote addresses or credentials."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return (
            f"mail server login failed ({exc.smtp_code}): "
            "check EMAIL_HOST_USER and EMAIL_HOST_PASSWORD"
        )
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "the mail server refused all recipients"
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return f"the mail server refused the sender address ({exc.smtp_code}): check EMAIL_FROM"
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "the mail server does not support STARTTLS or login: check EMAIL_SECURITY"
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"the mail server answered with error {exc.smtp_code}"
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return "the mail server closed the connection: check EMAIL_PORT and EMAIL_SECURITY"
    if isinstance(exc, ssl.SSLError):
        return "TLS error with the mail server: check EMAIL_PORT and EMAIL_SECURITY"
    if isinstance(exc, socket.gaierror):
        return "the mail server's name could not be resolved: check EMAIL_HOST"
    if isinstance(exc, TimeoutError):
        return f"no answer from the mail server within {settings.EMAIL_TIMEOUT}s"
    return f"could not talk to the mail server ({type(exc).__name__})"
