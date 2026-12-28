"""An approved non-tender releases the player (did not tender a contract).

The impact is like a release: he leaves the 40-man and 85-man, and his
league-year salary returns to cap space. Posting applies that effect
immediately. ``manifest_executed_non_tenders`` walks executed proposals
to fix any that still show the old roster or cap; run it via
``reapply_executed_moves`` when sheets are no longer reloaded hourly.
"""

from django.db import transaction

from npl import models
from npl.payroll import refresh_books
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
    """Release each player. The club still owes what his contract guarantees.

    Guaranteed salary and player options stay on the payroll, and a club
    or vesting option's buyout is debited from cash (NPL Rules 8.4.1.1).
    A minor-league contract costs nothing (8.4.1.2). Arbitration and
    pre-arbitration salary returns to cap space, as before; termination
    pay is not charged yet. A player already off this club is left alone.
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
        relief = salary
        if kind == "release":
            # A release does not free a guaranteed salary (8.4.1.1). What he
            # is still owed is stored on the proposal and written as ledger
            # lines once he is off the club.
            from npl.transactions.league_moves import league_year_release_charge, record_release

            relief = max(0, salary - league_year_release_charge(player, team))
            record_release(proposal, player, team)
        with transaction.atomic():
            _clear_from_club(player)
            if relief:
                _release_cap(team, relief)
        if kind == "non_tender":
            # Carried salary on a non-tendered player is wiped out (8.7.5.2.2-3).
            from npl.transactions.league_moves import note_carried_wipe

            note_carried_wipe(proposal, player, models.LeagueSettings.year())
        if salary:
            team.refresh_from_db()
        applied.append((player, salary))
    if kind == "release":
        from npl.transactions.league_moves import write_release_books

        write_release_books(proposal)
        team.refresh_from_db()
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
    """Settle cash for this salary leaving, then recalculate payroll and cap space.

    The player is already off the club, so the recalculation drops his salary.
    """
    salary = int(salary)
    settled = settle_books(team.cap_space, team.cash, cap_delta=salary)
    team.cash = settled["cash_after"]
    team.save()

    season = models.Season.objects.filter(year=models.LeagueSettings.year()).first()
    row = models.TeamSeason.objects.filter(team=team, season=season).first() if season else None
    if row is not None:
        row.cash = team.cash
        row.save()
    refresh_books(team)
