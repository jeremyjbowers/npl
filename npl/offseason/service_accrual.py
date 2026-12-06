"""Turn a season of roster days into the next MLS figure.

This is the arithmetic in Lukas's ``PlayerObj.out_str``. A service year is
172 days. Days live in the thousandths of the MLS figure: 85 days is 0.085.
An option shorter than 21 days counts as major-league service and does not
spend an option. Five years of service sets options to 99, which is how the
site marks a player who can no longer be optioned.

The season window is the one in his 2026 script. A transaction that is not
opening day moves to the following Monday.
"""

import math
from datetime import date, timedelta

SERVICE_YEAR_DAYS = 172
OPTION_COUNTS_AFTER = 21
SEASON_START = date(2026, 3, 23)
SEASON_END = date(2026, 9, 27)

# Sheet labels his script counts. "Restricted List: Place" and
# "Rule 5 Return Accepted" are separate labels. In the file he sent, the
# comma between them was missing and Python joined them into one string.
COUNTED_TRANSACTIONS = (
    "Contract Purchased",
    "In Season FA",
    "Option to Minors",
    "Recall Option",
    "Release",
    "Restricted List: Activate",
    "Restricted List: Place",
    "Rule 5 Return Accepted",
    "Trade",
    "Outright Waivers: Claimed",
    "Outright Waivers: Cleared",
    "Waiver Request: Outright",
    "Waiver Request: Rule 5",
    "Foreign List",
    "Foreign List: Reinstated",
)


def season_length(start=SEASON_START, end=SEASON_END):
    return (end - start).days


def following_monday(on_date, start=SEASON_START):
    """Opening day stays put. Any other date moves to the next Monday."""
    if on_date == start or on_date.weekday() == 0:
        return on_date
    return on_date + timedelta(days=7 - on_date.weekday())


def ending_service(service_years, service_days, mlb_days, option_days, times_optioned, options_left):
    """Return the MLS figure, options left, and whether an option was used.

    ``service_days`` is the fractional part already on the player, such as
    0.085. ``mlb_days`` and ``option_days`` are this season's counts.
    """
    if option_days < OPTION_COUNTS_AFTER:
        major_league_days = mlb_days + option_days
        reported_option_days = 0
    else:
        major_league_days = mlb_days
        reported_option_days = option_days

    counted = min(SERVICE_YEAR_DAYS, major_league_days)
    end_days = (service_days or 0) + float(counted) / 1000
    year_fraction = SERVICE_YEAR_DAYS / 1000
    end_years = (service_years or 0) + math.floor(end_days / year_fraction)
    end_service = round(end_years + (end_days % year_fraction), 3)

    if isinstance(options_left, str) or options_left is None or _missing(options_left):
        option_used = False
        end_options = 0
    else:
        option_used = times_optioned > 0 and option_days >= OPTION_COUNTS_AFTER
        end_options = options_left - 1 if option_used else options_left

    if end_service >= 5:
        end_options = 99
    if end_service > 1000:
        end_options = None
    elif end_options is not None:
        end_options = max(end_options, 0)

    return {
        "service": end_service,
        "options": end_options,
        "option_used": option_used,
        "mlb_days": major_league_days,
        "option_days": reported_option_days,
    }


def _missing(value):
    try:
        return math.isnan(value)
    except TypeError:
        return False
