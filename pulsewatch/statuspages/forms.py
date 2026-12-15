from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _

from pulsewatch.accounts.models import User
from pulsewatch.monitors.models import Monitor

from .access import renew_token
from .models import StatusPage, publishable


class MonitorChoiceField(forms.ModelMultipleChoiceField):  # type: ignore[type-arg]
    def label_from_instance(self, obj: Monitor) -> str:
        return f"{obj.name} · {obj.get_type_display()}"


class StatusPageForm(forms.ModelForm):  # type: ignore[type-arg]
    monitors = MonitorChoiceField(
        label=_("Monitors on this page"),
        queryset=Monitor.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_(
            "Visitors see their names, states, uptime and incidents, but never their addresses. "
            "SSL certificate monitors cannot be added: they go down before the certificate "
            "expires, while the service still works."
        ),
    )

    class Meta:
        model = StatusPage
        fields = ["title", "slug", "is_public"]
        labels = {"is_public": _("Everyone can see this page")}
        help_texts = {
            "slug": _("The last part of its link: lowercase letters, numbers and hyphens."),
            "is_public": _("When this is off, visitors need a private link."),
        }
        widgets = {
            "slug": forms.TextInput(
                attrs={"placeholder": "my-services", "spellcheck": "false", "autocomplete": "off"}
            ),
        }

    def __init__(self, *args: Any, user: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["title"].widget.attrs["autofocus"] = True
        self.fields["monitors"].queryset = publishable(  # type: ignore[attr-defined]
            Monitor.objects.all()
        )
        if self.instance.pk is None:
            self.instance.owner = user
        else:
            self.initial["monitors"] = self.instance.shown_monitors()
        # Set by save() when the page got a private link, which can be shown only now.
        self.new_token: str | None = None

    def clean_slug(self) -> str:
        slug: str = self.cleaned_data["slug"]
        return slug.lower()

    def save(self, commit: bool = True) -> StatusPage:
        page: StatusPage = super().save(commit=False)
        if page.is_public:
            page.access_token_hash = ""  # nosec B105
        elif not page.access_token_hash:
            self.new_token = renew_token(page)
        if commit:
            page.save()
            page.monitors.set(self.cleaned_data["monitors"])
        return page
