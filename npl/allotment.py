"""Opening cash and international-pool money from last year's record.

Lukas: use last year's scoresheet standings, which are the internal site's
simulated season. Rank the 24 clubs by straight winning percentage, not by
division, wild card, or any other playoff result. Three tiers of eight.
The worst eight get $5,750,000, the middle eight $5,250,000, and the best
eight $4,750,000. Cash reserves and the IFA pool are that same amount.

Run this once when the year opens. A later run replaces both numbers, so it
would wipe cash that moved in trades.
"""

from npl import models
from npl.sheetload import IFA_ALLOTMENT

TIER_SIZE = 8
CLUB_COUNT = TIER_SIZE * 3
TIER_AMOUNTS = (
    IFA_ALLOTMENT["bottom"],
    IFA_ALLOTMENT["middle"],
    IFA_ALLOTMENT["top"],
)


class AllotmentError(Exception):
    pass


def _percentage(wins, losses):
    from fractions import Fraction

    played = (wins or 0) + (losses or 0)
    if played <= 0:
        return Fraction(0)
    return Fraction(wins or 0, played)


def rank_by_record(records):
    """Worst straight winning percentage first. Abbreviation breaks a tie."""
    return sorted(
        records,
        key=lambda record: (
            _percentage(record.wins, record.losses),
            record.team.abbreviation or "",
            record.team_id,
        ),
    )


def assign_opening_money(funded_year, records):
    """Write cash and IFA for ``funded_year`` from the prior season's records."""
    clubs = [record for record in records if record.team_id and record.team.active]
    if len(clubs) != CLUB_COUNT:
        raise AllotmentError(
            f"Cash and IFA need {CLUB_COUNT} clubs with a record from the year before. "
            f"Found {len(clubs)}."
        )
    season = models.Season.objects.filter(year=funded_year).order_by("-is_current", "id").first()
    if season is None:
        season = models.Season.objects.create(year=funded_year)

    assigned = []
    for index, record in enumerate(rank_by_record(clubs)):
        amount = TIER_AMOUNTS[index // TIER_SIZE]
        team = record.team
        team.cash = amount
        team.ifa = amount
        team.save(update_fields=["cash", "ifa", "last_modified"])
        team_season = models.TeamSeason.objects.filter(team=team, season=season).first()
        if team_season is None:
            team_season = models.TeamSeason(team=team, season=season)
        team_season.cash = amount
        team_season.ifa = amount
        team_season.save()
        assigned.append({"team": team, "amount": amount, "wins": record.wins, "losses": record.losses})
    return assigned
