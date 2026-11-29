"""Parse a five-field cron rule and find the next time it matches.

Minute, hour, day, month, and weekday, in the timezone of the datetime passed in.
"""

from datetime import timedelta


_FIELDS = (
    ("Minute", 0, 59),
    ("Hour", 0, 23),
    ("Day", 1, 31),
    ("Month", 1, 12),
    ("Weekday", 0, 7),
)
_NEEDS_FIVE = "A cron rule needs 5 fields: minute hour day month weekday."


class Cron:
    def __init__(self, minute, hour, day, month, weekday, day_restricted, weekday_restricted):
        self.minute = minute
        self.hour = hour
        self.day = day
        self.month = month
        self.weekday = weekday
        self.day_restricted = day_restricted
        self.weekday_restricted = weekday_restricted


def parse_cron(expression):
    parts = (expression or "").split()
    if len(parts) != 5:
        raise ValueError(_NEEDS_FIVE)
    parsed = []
    restricted = []
    for part, (label, low, high) in zip(parts, _FIELDS):
        values, starred = _field(part, label, low, high)
        if label == "Weekday":
            values = _sunday(values)
        parsed.append(values)
        restricted.append(not starred)
    return Cron(*parsed, day_restricted=restricted[2], weekday_restricted=restricted[4])


def matches(expression, moment):
    cron = expression if isinstance(expression, Cron) else parse_cron(expression)
    if moment.minute not in cron.minute or moment.hour not in cron.hour or moment.month not in cron.month:
        return False
    day_ok = moment.day in cron.day
    # Cron numbers Sunday as 0. Python numbers Monday as 0.
    weekday_ok = (moment.weekday() + 1) % 7 in cron.weekday
    # A star on either field leaves that field open. When both are set, either match counts.
    if cron.day_restricted and cron.weekday_restricted:
        return day_ok or weekday_ok
    if cron.day_restricted:
        return day_ok
    if cron.weekday_restricted:
        return weekday_ok
    return True


def next_after(expression, after):
    """The next match strictly after `after`. `after` must carry a timezone."""
    if after.tzinfo is None:
        raise ValueError("The time needs a timezone.")
    cron = parse_cron(expression)
    cursor = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = cursor + timedelta(days=366)
    while cursor < limit:
        if matches(cron, cursor):
            return cursor
        cursor += timedelta(minutes=1)
    raise ValueError("This cron rule does not match any time in the next year.")


def _field(part, label, low, high):
    if any(character.isalpha() for character in part):
        raise ValueError(f"{label} must be a number. Example: 0 * * * 1")
    values = set()
    for piece in part.split(","):
        if piece == "":
            raise ValueError(f"{label} has an empty item.")
        step = 1
        base = piece
        if "/" in piece:
            base, step_text = piece.split("/", 1)
            if not step_text.isdigit() or int(step_text) < 1:
                raise ValueError(f"{label} step must be a positive number.")
            step = int(step_text)
            base = base or "*"
        if base == "*":
            start, end = low, high
        elif "-" in base:
            left, right = base.split("-", 1)
            if not left.isdigit() or not right.isdigit():
                raise ValueError(f"{label} must be a number. Example: 0 * * * 1")
            start, end = int(left), int(right)
        else:
            if not base.isdigit():
                raise ValueError(f"{label} must be a number. Example: 0 * * * 1")
            start = end = int(base)
        if start < low or end > high:
            raise ValueError(f"{label} must be between {low} and {high}.")
        if start > end:
            raise ValueError(f"{label} range must go from low to high.")
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError(f"{label} does not include a value.")
    return values, part == "*"


def _sunday(values):
    """Weekday 7 is Sunday, the same day as 0."""
    if 7 not in values:
        return values
    values = set(values)
    values.discard(7)
    values.add(0)
    return values
