"""Times as pages show them."""

from django import template
from django.utils import formats, timezone

register = template.Library()


@register.filter(expects_localtime=True)
def with_zone(time, form):
    """`time` in the campaign's time zone, laid out as `form` says, with the zone after it.

    Django's own "T" prints nothing in the hour that comes round twice as the clocks go back,
    which is just when it is needed to tell the two apart.
    """
    if not time:
        return ""
    return f"{formats.date_format(time, form)} {time.strftime('%Z')}"


@register.filter(expects_localtime=True)
def on_one_day(start, end):
    """Whether two times are on one day, with one name for the zone, so each is said once."""
    end = timezone.localtime(end)
    return (start.date(), start.strftime("%Z")) == (end.date(), end.strftime("%Z"))
