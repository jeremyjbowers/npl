"""An approved non-tender releases the player (did not tender a contract).

The impact is like a release: he leaves the 40-man and 85-man, and his
league-year salary returns to cap space. Posting applies that effect
immediately. ``manifest_executed_non_tenders`` walks executed proposals
to fix any that still show the old roster or cap; run it via
``reapply_executed_moves`` when sheets are no longer reloaded hourly.
"""

from django.conf import settings
from django.db import transaction

from npl import models
from npl.sheetload import settle_books
from npl.transactions.pending import _current_salary


def _clear_from_club(player):
    """Take a player off the organization the way a departure does on the sheet."""
    for field in models.Player._meta.fields:
        if field.name.startswith("roster_"):
            setattr(player, field.name, False)
    player.team = None
    player.roster_status = ""
    player.save()


def apply_non_tender(proposal):
    """Release each non-tendered player from the club and restore his cap hit.

    A player already off this club is left alone so a second run does not add
    cap space twice.
    """
    return _apply_departure(proposal, "non_tender")


def apply_release(proposal):
    """Release each player and return his league-year salary to cap space.

    Same books as a non-tender. A player already off this club is left alone.
    """
    return _apply_departure(proposal, "release")


def _apply_departure(proposal, kind):
    if proposal.kind != kind or not proposal.originating_team_id:
        return []
    team = models.Team.objects.get(pk=proposal.originating_team_id)
    applied = []
    for asset in proposal.assets.select_related("player").all():
        player = asset.player
        if player is None or asset.asset_type != "player":
            continue
        player.refresh_from_db()
        if player.team_id != team.id:
            continue
        salary = _current_salary(player, team)
        with transaction.atomic():
            _clear_from_club(player)
            if salary:
                _release_cap(team, salary)
        if salary:
            team.refresh_from_db()
        applied.append((player, salary))
    return applied


def manifest_executed_non_tenders():
    """Reapply every approved non-tender that is still on the originating club."""
    return _manifest_departures("non_tender", apply_non_tender)


def manifest_executed_releases():
    """Reapply every posted release that is still on the originating club."""
    return _manifest_departures("release", apply_release)


def _manifest_departures(kind, apply):
    proposals = models.TransactionProposal.objects.filter(
        kind=kind,
        status=models.TransactionProposal.EXECUTED,
    ).select_related("originating_team")
    applied = []
    for proposal in proposals:
        applied.extend(apply(proposal))
    return applied


def _release_cap(team, salary):
    """Raise cap space by this salary and lower payroll by the same amount."""
    salary = int(salary)
    settled = settle_books(team.cap_space, team.cash, cap_delta=salary)
    team.cap_space = settled["cap_after"]
    team.cash = settled["cash_after"]
    team.mlb_payroll = max(0, (team.mlb_payroll or 0) - salary)
    team.contract_salary = max(0, (team.contract_salary or 0) - salary)
    team.save()

    season = models.Season.objects.filter(year=int(settings.LEAGUE_YEAR)).first()
    if season is None:
        return
    row = models.TeamSeason.objects.filter(team=team, season=season).first()
    if row is None:
        return
    row.cap_space = team.cap_space
    row.cash = team.cash
    row.mlb_payroll = team.mlb_payroll
    row.contract_salary = team.contract_salary
    row.save()