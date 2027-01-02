from django import template
from decimal import Decimal

from npl.sheetload import buyout_cell_class as buyout_marker
from npl.sheetload import salary_cell_class as salary_marker
from npl.sheetload import salary_cell_tag as salary_tag
from npl.sheetload import non_guaranteed_cell as non_guaranteed_marker

register = template.Library()


@register.filter(name="salary_cell_class")
def salary_cell_class(value):
    return salary_marker(value)


@register.filter(name="salary_cell_tag")
def salary_cell_tag(value):
    return salary_tag(value)


@register.filter(name="non_guaranteed")
def non_guaranteed(year, marked_year):
    return non_guaranteed_marker(year, marked_year)


_STATIC_VERSIONS = {}


@register.simple_tag
def static_version(path):
    """Short hash of a static file's contents.

    The stylesheet URL carries it so a CDN or browser copy of an older
    npl.css is never reused after a deploy changes the file.
    """
    if path not in _STATIC_VERSIONS:
        import hashlib

        from django.contrib.staticfiles import finders

        found = finders.find(path)
        digest = ""
        if found:
            with open(found, "rb") as handle:
                digest = hashlib.md5(handle.read()).hexdigest()[:10]
        _STATIC_VERSIONS[path] = digest
    return _STATIC_VERSIONS[path]


@register.filter(name="buyout_cell_class")
def buyout_cell_class(contract):
    return buyout_marker(contract)


@register.filter(name="kill_leading_zero")
def kill_leading_zero(value):
    if isinstance(value, Decimal):
        return str(value).replace("0.", ".")

    if isinstance(value, float):
        return str(value).replace("0.", ".")

    if isinstance(value, str):
        return value.replace("0.", ".")

    return value


@register.filter(name="commafy")
def commafy(n):
    r = []
    for i, c in enumerate(reversed(str(n))):
        if i and (not (i % 3)):
            r.insert(0, ",")
        r.insert(0, c)
    return "".join(r)


@register.filter()
def smooth_timedelta(timedeltaobj):
    """Convert a datetime.timedelta object into Days, Hours, Minutes, Seconds."""
    secs = timedeltaobj.total_seconds()
    timetot = ""
    if secs > 86400: # 60sec * 60min * 24hrs
        days = secs // 86400
        timetot += "{} days".format(int(days))
        secs = secs - days*86400

    if secs > 3600:
        hrs = secs // 3600
        timetot += " {} hours".format(int(hrs))
        secs = secs - hrs*3600

    if secs > 60:
        mins = secs // 60
        timetot += " {} minutes".format(int(mins))
        secs = secs - mins*60

    if secs > 0:
        timetot += " and {} seconds".format(int(secs))
    return timetot


@register.simple_tag(takes_context=True)
def can_file(context):
    """Whether this account may open the filing form.

    Pages that build their own context already know the club. The sign-in
    page does not, so the nav asks here instead of assuming every login
    owns a club.
    """
    user = context.get("user")
    if getattr(user, "is_staff", False):
        return True
    if "owner_team" in context:
        return context["owner_team"] is not None
    from npl.transactions.service import teams_for_user

    return teams_for_user(user).exists()



@register.filter(name="dollars")
def dollars(value):
    """Whole dollars with commas and a real minus sign: -1500 -> −$1,500. None -> —."""
    if value is None or value == "":
        return "—"
    try:
        amount = int(value)
    except (TypeError, ValueError):
        return value
    text = f"${abs(amount):,}"
    return f"−{text}" if amount < 0 else text


def _stat_number(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@register.filter(name="whole")
def whole(value):
    """A counting stat as a whole number. Projections store decimals; the site never shows them."""
    number = _stat_number(value)
    if number is None:
        return "—"
    return f"{round(number):,}"


@register.filter(name="innings")
def innings(value):
    """Innings pitched with at most one decimal place."""
    number = _stat_number(value)
    if number is None:
        return "—"
    return f"{number:.1f}"
