"""Vesting follows the words stored on the contract.

The sheet sentence is the condition ("Vests with 50 IP"). It is not a
result. A year becomes a club option only when the terms say the vest was
missed, and it locks as salary only when the terms say the vest was met.
Nothing here reads stats.
"""

import re

from npl import models
from npl.sheetload import CLUB_OPTION, GUARANTEED, VESTING_OPTION

MISSED = "missed"
MET = "met"

# "has not vested" contains "vested", so a miss is tested first.
_MISSED = re.compile(
    r"\b("
    r"did not vest|didn't vest|didnt vest|"
    r"failed to vest|does not vest|has not vested|"
    r"not vested|vesting not met|vest not met"
    r")\b",
    re.IGNORECASE,
)
_MET = re.compile(r"\b(vested|vesting met|parameters met)\b", re.IGNORECASE)


def vest_result(terms):
    """``missed``, ``met``, or None when the terms do not say which."""
    text = terms or ""
    if _MISSED.search(text):
        return MISSED
    if _MET.search(text):
        return MET
    return None


def settle_known_vests(team=None):
    """Apply a marked vest. Unmarked terms, including a condition, stay vesting.

    Does not read a sheet, does not set player.team, and does not create a player.
    """
    years = models.ContractYear.objects.filter(
        salary_class=VESTING_OPTION,
        declined=False,
        year__gte=models.LeagueSettings.year(),
    ).select_related("contract")
    if team is not None:
        years = years.filter(contract__team=team)
    changed = []
    for year in years:
        result = vest_result(year.contract.notes)
        if result == MISSED:
            year.salary_class = CLUB_OPTION
        elif result == MET:
            year.salary_class = GUARANTEED
        else:
            continue
        year.save(update_fields=["salary_class", "last_modified"])
        changed.append((year, result))
    return changed


def club_option_player_ids(team):
    """Players whose open year is already a club option, after known vests settle."""
    settle_known_vests(team)
    return models.ContractYear.objects.filter(
        contract__team=team,
        contract__player__team=team,
        year__gte=models.LeagueSettings.year(),
        salary_class=CLUB_OPTION,
        declined=False,
    ).values_list("contract__player_id", flat=True)
