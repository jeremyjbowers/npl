"""The money and roster table at the top of every team page.

Owners are used to the old club books sheet, which put payroll, cap space,
cash, and the roster counts in one small grid for this year and next. This
builds that grid from the site's own figures (``npl.payroll``), never from a
stored sheet number.

Cash and the IFA pool are balances the club holds now, so they appear on the
league-year row only. A year with no ``SalaryCap`` row shows no cap and no cap
space rather than a guess.
"""

from npl import models, payroll
from npl.transactions.impact import (
    FORTY_LIMIT,
    RESERVE_LIMIT,
    counts_on_forty,
    counts_on_reserve,
)

YEARS_SHOWN = 2


def _money_years(team):
    league_year = models.LeagueSettings.year()
    rows = []
    for year in range(league_year, league_year + YEARS_SHOWN):
        books = payroll.club_books(team, year)
        current = year == league_year
        row = {
            "year": year,
            "current": current,
            "payroll": books["mlb_payroll"],
            "carried": books["carried_salary"],
            "cap": books["salary_cap"],
            "cap_space": books["cap_space"],
            "cash": team.cash if current else None,
            "ifa": team.ifa if current else None,
            "room": None,
            "pending_cap": None,
            "pending_cash": None,
            "pending_ifa": None,
            "pending_room": None,
        }
        # A club can pass the cap only by what it holds in cash: payroll
        # over the cap is luxury tax, paid 1:1 from cash reserves.
        if current and books["cap_space"] is not None:
            row["room"] = books["cap_space"] + (team.cash or 0)
            row["pending_cap"] = getattr(team, "pending_cap_after", None)
            row["pending_cash"] = getattr(team, "pending_cash_after", None)
            row["pending_ifa"] = getattr(team, "pending_ifa_after", None)
            if row["pending_cap"] is not None or row["pending_cash"] is not None:
                cap_after = row["pending_cap"] if row["pending_cap"] is not None else books["cap_space"]
                cash_after = row["pending_cash"] if row["pending_cash"] is not None else (team.cash or 0)
                row["pending_room"] = cap_after + cash_after
        row["has_pending"] = any(
            row[name] is not None for name in ("pending_cap", "pending_cash", "pending_ifa", "pending_room")
        )
        rows.append(row)
    return rows


def _roster_counts(team):
    players = list(
        models.Player.objects.filter(team=team).only(
            "mlb_id",
            "team_id",
            "roster_40man",
            "roster_30man",
            "roster_eosIL",
            "roster_foreign",
            "roster_retired",
        )
    )
    forty = sum(1 for player in players if counts_on_forty(player))
    reserve = sum(1 for player in players if counts_on_reserve(player))
    return [
        {"label": "85-man", "count": reserve, "limit": RESERVE_LIMIT, "over": reserve > RESERVE_LIMIT},
        {"label": "40-man", "count": forty, "limit": FORTY_LIMIT, "over": forty > FORTY_LIMIT},
        {"label": "30-man", "count": sum(1 for player in players if player.roster_30man), "limit": None, "over": False},
    ]


def club_summary(team):
    """Rows for the team page's summary grid. Call after ``refresh_books``."""
    years = _money_years(team)
    return {
        "years": years,
        "has_pending": any(row["has_pending"] for row in years),
        "rosters": _roster_counts(team),
        "borrowed": team.cash_borrowing or 0,
    }
