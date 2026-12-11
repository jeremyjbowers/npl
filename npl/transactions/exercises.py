"""Exercising a club option locks that year as salary.

The amount does not change. He stays on the roster. Cash, cap, and the
buyout are left alone. A vesting year marked as missed is a club option
by the time this runs. A player option is not exercised here.
"""

from npl import models
from npl.sheetload import GUARANTEED
from npl.transactions.rules import open_club_option_year
from npl.transactions.vesting import settle_known_vests


def apply_exercise(proposal):
    """Lock the open club-option year. A second call finds nothing to lock."""
    if proposal.kind != "exercise_option" or not proposal.originating_team_id:
        return []
    team = proposal.originating_team
    settle_known_vests(team)
    applied = []
    for asset in proposal.assets.select_related("player").all():
        player = asset.player
        if player is None or asset.asset_type != "player":
            continue
        player.refresh_from_db()
        if player.team_id != team.id:
            continue
        year = open_club_option_year(player, team)
        if year is None:
            continue
        year.salary_class = GUARANTEED
        year.save(update_fields=["salary_class", "last_modified"])
        applied.append((player, int(year.amount or 0)))
    return applied


def result_sentence(proposal):
    """What the club sees after an exercise posts."""
    del proposal
    return "The option year is locked as his salary. He stays on the roster."
