from django import template
from django.template.defaultfilters import floatformat
from django.utils.translation import gettext as _

register = template.Library()


@register.filter
def percent(value: float | None) -> str:
    """99.95 becomes "99.95%" in English and "%99,95" in Turkish, None a dash."""
    if value is None:
        return "—"
    # Translators: a percentage. Some languages put the sign first.
    return _("%(number)s%%") % {"number": floatformat(value, -2)}
