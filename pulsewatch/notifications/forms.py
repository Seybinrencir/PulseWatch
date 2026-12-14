"""One form per channel kind. Saved secrets are never sent back to the browser."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext_lazy as _

from pulsewatch.accounts.models import User
from pulsewatch.monitors.models import Monitor

from .channels import discord, slack
from .models import NotificationChannel

MAX_RECIPIENTS = 20
_BOT_TOKEN = re.compile(r"\d{1,20}:[A-Za-z0-9_-]{20,200}")
_CHAT_ID = re.compile(r"-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,62}")


def _secret_input() -> forms.PasswordInput:
    # "new-password" keeps password managers from filling in the login password.
    return forms.PasswordInput(attrs={"autocomplete": "new-password", "spellcheck": "false"})


class ChannelForm(forms.ModelForm):  # type: ignore[type-arg]
    """Shared fields; subclasses add the ones stored in `config`."""

    kind: NotificationChannel.Kind
    config_field_names: tuple[str, ...] = ()

    monitors = forms.ModelMultipleChoiceField(
        label=_("Monitors"),
        queryset=Monitor.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("This channel is notified when one of these goes down or recovers."),
    )

    class Meta:
        model = NotificationChannel
        fields = ["name", "language", "is_active"]
        labels = {"is_active": _("Send notifications to this channel")}

    def __init__(self, *args: Any, owner: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.instance.owner = owner
        self.instance.kind = self.kind
        self.fields["name"].widget.attrs["autofocus"] = True
        monitors = Monitor.objects.filter(owner=owner).defer("headers").order_by("name")
        self.fields["monitors"].queryset = monitors  # type: ignore[attr-defined]
        if self.instance.pk is None:
            self.initial["language"] = owner.language
            self.initial["monitors"] = monitors  # a new channel covers everything
        else:
            self.initial["monitors"] = self.instance.monitors.defer("headers")

    @property
    def config_fields(self) -> list[forms.BoundField]:
        return [self[name] for name in self.config_field_names if name in self.fields]

    def build_config(self) -> dict[str, Any]:
        raise NotImplementedError

    def save(self, commit: bool = True) -> NotificationChannel:
        channel: NotificationChannel = super().save(commit=False)
        channel.config = self.build_config()
        if commit:
            channel.save()
            channel.monitors.set(self.cleaned_data["monitors"])
        return channel


class EmailChannelForm(ChannelForm):
    kind = NotificationChannel.Kind.EMAIL
    config_field_names = ("recipients",)

    recipients = forms.CharField(
        label=_("Recipients"),
        widget=forms.Textarea(attrs={"rows": 3, "spellcheck": "false"}),
        help_text=_("Email addresses, one per line or separated by commas."),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["recipients"] = "\n".join(self.instance.config.get("recipients", []))

    def clean_recipients(self) -> list[str]:
        entries = re.split(r"[\s,;]+", self.cleaned_data["recipients"])
        recipients = list(dict.fromkeys(entry for entry in entries if entry))
        errors = []
        for address in recipients:
            try:
                validate_email(address)
            except ValidationError:
                errors.append(
                    _("“%(address)s” is not a valid email address.") % {"address": address}
                )
        if not recipients:
            errors.append(str(_("Enter at least one email address.")))
        if len(recipients) > MAX_RECIPIENTS:
            errors.append(
                _("At most %(count)d recipients are allowed.") % {"count": MAX_RECIPIENTS}
            )
        if errors:
            raise ValidationError(errors)
        return recipients

    def build_config(self) -> dict[str, Any]:
        return {"recipients": self.cleaned_data["recipients"]}


class WebhookChannelForm(ChannelForm):
    kind = NotificationChannel.Kind.WEBHOOK
    config_field_names = ("url", "secret", "clear_secret")

    url = forms.URLField(
        label=_("URL"),
        max_length=2048,
        assume_scheme="https",
        widget=forms.URLInput(attrs={"placeholder": "https://example.com/hooks/pulsewatch"}),
        help_text=_("PulseWatch sends a JSON POST request to this address."),
    )
    secret = forms.CharField(
        label=_("Secret (optional)"),
        required=False,
        max_length=255,
        widget=_secret_input(),
        help_text=_("Signs every request: HMAC-SHA256 in the X-PulseWatch-Signature header."),
    )
    clear_secret = forms.BooleanField(label=_("Remove the secret"), required=False)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        config = self.instance.config if self.instance.pk else {}
        self.initial["url"] = config.get("url", "")
        if config.get("secret"):
            self.fields["secret"].help_text = _("A secret is saved. Leave empty to keep it.")
        else:
            del self.fields["clear_secret"]

    def clean_url(self) -> str:
        url: str = self.cleaned_data["url"]
        if urlsplit(url).scheme.lower() not in ("http", "https"):
            raise ValidationError(_("Only http:// and https:// URLs are supported."))
        return url

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        if cleaned.get("clear_secret") and cleaned.get("secret"):
            self.add_error("secret", _("Either remove the secret or enter a new one, not both."))
        return cleaned

    def build_config(self) -> dict[str, Any]:
        config = {"url": self.cleaned_data["url"]}
        secret = self.cleaned_data["secret"]
        if not secret and not self.cleaned_data.get("clear_secret"):
            secret = self.instance.config.get("secret")  # empty for a new channel
        if secret:
            config["secret"] = secret
        return config


class TelegramChannelForm(ChannelForm):
    kind = NotificationChannel.Kind.TELEGRAM
    config_field_names = ("bot_token", "chat_id")

    bot_token = forms.CharField(
        label=_("Bot token"),
        max_length=255,
        widget=_secret_input(),
        help_text=_("From @BotFather, e.g. 123456789:AAE…. Stored encrypted."),
    )
    chat_id = forms.CharField(
        label=_("Chat ID"),
        max_length=64,
        widget=forms.TextInput(attrs={"spellcheck": "false", "autocomplete": "off"}),
        help_text=_("A number (negative for groups) or the @name of a public channel."),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        config = self.instance.config if self.instance.pk else {}
        self.initial["chat_id"] = config.get("chat_id", "")
        if config.get("bot_token"):
            self.fields["bot_token"].required = False
            self.fields["bot_token"].help_text = _("A bot token is saved. Leave empty to keep it.")

    def clean_bot_token(self) -> str:
        token: str = self.cleaned_data["bot_token"]
        # The token becomes part of the request URL, so nothing else may get through.
        if token and not _BOT_TOKEN.fullmatch(token):
            raise ValidationError(_("This does not look like a bot token from @BotFather."))
        return token

    def clean_chat_id(self) -> str:
        chat_id: str = self.cleaned_data["chat_id"]
        if not _CHAT_ID.fullmatch(chat_id):
            raise ValidationError(_("Enter a numeric chat ID or an @channel name."))
        return chat_id

    def build_config(self) -> dict[str, Any]:
        token = self.cleaned_data["bot_token"] or self.instance.config["bot_token"]
        return {"bot_token": token, "chat_id": self.cleaned_data["chat_id"]}


class ChatWebhookForm(ChannelForm):
    """The webhook URL of a chat service. Whoever knows it can post, so it is a secret."""

    config_field_names = ("webhook_url",)
    url_pattern: re.Pattern[str]
    url_start: str

    webhook_url = forms.CharField(label=_("Webhook URL"), max_length=500, widget=_secret_input())

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields["webhook_url"]
        if self.instance.pk and self.instance.config.get("webhook_url"):
            field.required = False
            field.help_text = _("A webhook URL is saved. Leave empty to keep it.")
        else:
            field.help_text = _("Stored encrypted. It starts with %(start)s") % {
                "start": self.url_start
            }

    def clean_webhook_url(self) -> str:
        url: str = self.cleaned_data["webhook_url"]
        if url and not self.url_pattern.fullmatch(url):
            raise ValidationError(
                _("Enter the whole webhook URL. It starts with %(start)s"),
                params={"start": self.url_start},
            )
        return url

    def build_config(self) -> dict[str, Any]:
        url = self.cleaned_data["webhook_url"] or self.instance.config["webhook_url"]
        return {"webhook_url": url}


class DiscordChannelForm(ChatWebhookForm):
    kind = NotificationChannel.Kind.DISCORD
    url_pattern = discord.WEBHOOK_URL
    url_start = "https://discord.com/api/webhooks/"


class SlackChannelForm(ChatWebhookForm):
    kind = NotificationChannel.Kind.SLACK
    url_pattern = slack.WEBHOOK_URL
    url_start = "https://hooks.slack.com/services/"


CHANNEL_FORMS: dict[str, type[ChannelForm]] = {
    form.kind.value: form
    for form in (
        EmailChannelForm,
        WebhookChannelForm,
        TelegramChannelForm,
        DiscordChannelForm,
        SlackChannelForm,
    )
}
