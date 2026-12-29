"""Every club's cap and roster counts in one table, for the homepage.

This is the old league sheet's first page: clubs by division with the
85-, 40- and 30-man counts, cap space, cash reserves and the IFA pool. The
money comes from ``npl.payroll.club_books`` for the league year, the same
figures as each team page's summary grid, never a stored sheet number.

A count is flagged only when it breaks a rule that applies today. The
85-man and 40-man limits hold all year. The 30-man active roster must be
exactly 30 from Opening Day through August 31 and 30 to 40 in September
(rule 3.1.2); in the offseason and postseason it has no limit, so it is
shown but never flagged.
"""

import datetime

from django.db.models import Count, Q
from django.utils import timezone

from npl import models, payroll
from npl.transactions.impact import FORTY_LIMIT, RESERVE_LIMIT
from npl.utils import division_label

ACTIVE_ROSTER = 30
SEPTEMBER_ROSTER_MAX = 40


def thirty_man_rule(season, today):
    """(low, high) the active roster must sit inside today, or None."""
    if season is None or season.phase != models.Season.REGULAR:
        return None
    if season.opening_day and today < season.opening_day:
        return None
    if season.end_of_season and today > season.end_of_season:
        return None
    if today >= datetime.date(today.year, 9, 1):
        return (ACTIVE_ROSTER, SEPTEMBER_ROSTER_MAX)
    return (ACTIVE_ROSTER, ACTIVE_ROSTER)


def _roster_counts(team_ids):
    """85-, 40- and 30-man counts per club in one grouped query.

    Same rules as the team page: the 85-man leaves out the end-of-season
    IL, the foreign list and retired players; the 40-man leaves out the
    end-of-season IL and the foreign list.
    """
    off_reserve = Q(roster_eosIL=True) | Q(roster_foreign=True) | Q(roster_retired=True)
    rows = (
        models.Player.objects.filter(team_id__in=team_ids)
        .values("team_id")
        .annotate(
            reserve=Count("pk", filter=~off_reserve),
            forty=Count(
                "pk",
                filter=Q(roster_40man=True) & ~Q(roster_eosIL=True) & ~Q(roster_foreign=True),
            ),
            thirty=Count("pk", filter=Q(roster_30man=True)),
        )
    )
    counts = {team_id: {"reserve": 0, "forty": 0, "thirty": 0} for team_id in team_ids}
    for row in rows:
        counts[row["team_id"]] = {
            "reserve": row["reserve"],
            "forty": row["forty"],
            "thirty": row["thirty"],
        }
    return counts


def _count(value, low, high, limit_label):
    over = high is not None and value > high
    under = low is not None and value < low
    title = ""
    if over:
        title = f"Over the {limit_label} by {value - high}"
    elif under:
        title = f"Under the {limit_label} by {low - value}"
    return {"value": value, "flag": over or under, "title": title}


def league_table(today=None):
    """Division groups of club rows for the league year, sheet order."""
    today = today or timezone.localdate()
    year = models.LeagueSettings.year()
    season = models.Season.current()
    thirty_rule = thirty_man_rule(season, today)

    teams = list(
        models.Team.objects.filter(active=True)
        .select_related("league", "division")
        .order_by("division_id", "id")
    )
    counts = _roster_counts([team.id for team in teams])

    groups = []
    by_label = {}
    for team in teams:
        label = division_label(team)
        group = by_label.get(label)
        if group is None:
            group = {"label": label, "teams": []}
            by_label[label] = group
            groups.append(group)
        books = payroll.club_books(team, year)
        tally = counts[team.id]
        if thirty_rule is None:
            thirty = {"value": tally["thirty"], "flag": False, "title": ""}
        else:
            low, high = thirty_rule
            thirty = _count(tally["thirty"], low, high, "active roster limit")
        group["teams"].append(
            {
                "team": team,
                "reserve": _count(tally["reserve"], None, RESERVE_LIMIT, f"{RESERVE_LIMIT}-man limit"),
                "forty": _count(tally["forty"], None, FORTY_LIMIT, f"{FORTY_LIMIT}-man limit"),
                "thirty": thirty,
                "cap_space": books["cap_space"],
                "cash": team.cash,
                "ifa": team.ifa,
            }
        )

    # National League first, as on the old sheet; divisions keep load order.
    groups.sort(key=lambda group: 0 if group["label"].startswith("NL") else 1)
    return {
        "year": year,
        "groups": groups,
        "thirty_rule": thirty_rule,
    }
