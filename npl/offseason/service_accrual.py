"""Turn a season of roster days into the next MLS figure.

This is the arithmetic in Lukas's ``PlayerObj.out_str``. A service year is
172 days. Days live in the thousandths of the MLS figure: 85 days is 0.085.
An option shorter than 21 days counts as major-league service and does not
spend an option. Five years of service sets options to 99, which is how the
site marks a player who can no longer be optioned.

``accrue_service_time`` writes that figure once the league phase is the
offseason. It reads the start-of-season service and the MLB and option day
counts already stored on the player. ``mlb_days`` is time on the active roster.

The season window is the one in his 2026 script. A transaction that is not
opening day moves to the following Monday.
"""

import math
from datetime import date, timedelta
from decimal import Decimal

from npl.service_time import mark_five_plus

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


def _mls_text(service):
    return f"{service:.3f}"


def plan_service_accrual(player):
    """The MLS figure for one stored season of roster days.

    ``sos_service_years`` and ``sos_service_days`` are the service at the
    start of the season. ``sos_service_days`` is a day count: 85 is 0.085.
    ``mlb_days`` and ``option_days`` are this season. Returns None when those
    day counts are blank. A player flagged on the 30-man roster today has no
    season of days until those counts are stored.

    When ``option_used`` is already set and the option lasted at least 21
    days, the options count already includes that spent option.
    """
    if player.mlb_days is None and player.option_days is None:
        return None
    if player.sos_service_years is None and player.sos_service_days is None:
        if player.service_time is not None:
            return {"action": "skip", "reason": "no-start"}
        start_years, start_days = 0, 0.0
    else:
        start_years = player.sos_service_years or 0
        start_days = (player.sos_service_days or 0) / 1000.0

    mlb_days = player.mlb_days or 0
    option_days = player.option_days or 0
    spent = bool(player.option_used) and option_days >= OPTION_COUNTS_AFTER
    times_optioned = 0 if spent else int(option_days >= OPTION_COUNTS_AFTER)
    result = ending_service(
        start_years,
        start_days,
        mlb_days,
        option_days,
        times_optioned,
        player.options,
    )
    service = Decimal(f"{result['service']:.3f}")
    if service >= 100:
        return {"action": "skip", "reason": "overflow"}
    return {
        "action": "apply",
        "service": service,
        "mls_time": _mls_text(service),
        "options": result["options"],
        "option_used": True if spent else bool(result["option_used"]),
    }


def accrual_matches(player, plan):
    """True when the stored MLS, options, and five-year flag already match."""
    if plan is None or plan.get("action") != "apply":
        return False
    if player.service_time is None or Decimal(player.service_time) != plan["service"]:
        return False
    if player.options != plan["options"]:
        return False
    if bool(player.option_used) != plan["option_used"]:
        return False
    if (player.mls_time or "") != plan["mls_time"]:
        return False
    flagged = bool(player.five_plus_service)
    should_flag = flagged or plan["service"] >= Decimal("5.000")
    return flagged == should_flag


def write_service_accrual(player, plan):
    """Store one planned accrual. The day counts stay as they were."""
    if plan is None or plan.get("action") != "apply":
        return False
    player.service_time = plan["service"]
    player.mls_time = plan["mls_time"]
    player.options = plan["options"]
    player.option_used = plan["option_used"]
    mark_five_plus(player)
    player.save(
        update_fields=[
            "service_time",
            "mls_time",
            "options",
            "option_used",
            "five_plus_service",
        ]
    )
    return True
