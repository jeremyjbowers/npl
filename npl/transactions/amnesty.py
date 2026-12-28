"""Contract amnesty: a new owner drops a player and his contract is voided.

The league office posts it. The player leaves the club and becomes a free
agent. His contract years from the league year on are deleted, so no salary
counts for this year or any later year, and there is no termination pay,
buyout, or cash charge. Seasons already played stay on the contract as a
record. The league year is ``LeagueSettings.year()``: in the offseason it is
the coming season, so a December 2026 amnesty keeps 2026 and voids 2027 on. Carried salary on him, on either club's books, is
removed from the league year on as well (league office ruling, Dec 2026).

A sheet reload rebuilds contracts from the club tabs, so
``manifest_executed_moves`` replays a posted amnesty: a player back on the
club leaves again, and a rebuilt contract is voided again.
"""

from django.db import transaction

from npl import models
from npl.payroll import refresh_books
from npl.transactions.nontenders import _clear_from_club
from npl.transactions.pending import _current_salary


def voided_years(player, team):
    """His contract years with the club from the league year on."""
    return models.ContractYear.objects.filter(
        contract__player=player,
        contract__team=team,
        year__gte=models.LeagueSettings.year(),
    )


def contract_lines(player, team):
    """The contract years being voided, as "2027 $19,300,900" strings, oldest first."""
    rows = (
        voided_years(player, team)
        .order_by("year")
        .values_list("year", "amount", "declined")
    )
    return [
        f"{year} ${amount:,}" + (" (declined)" if declined else "")
        for year, amount, declined in rows
    ]


def apply_amnesty(proposal):
    """Take each player off the club and delete his contract years from the league year on.

    Returns (player, league-year salary) for each player this run changed.
    A player already gone with no such year left is skipped, so a second run
    does nothing.
    """
    if proposal.kind != "contract_amnesty" or not proposal.originating_team_id:
        return []
    team = models.Team.objects.get(pk=proposal.originating_team_id)
    applied = []
    for asset in proposal.assets.select_related("player").all():
        player = asset.player
        if player is None or asset.asset_type != "player":
            continue
        player.refresh_from_db()
        years = voided_years(player, team)
        on_club = player.team_id == team.id
        if not on_club and not years.exists():
            continue
        salary = _current_salary(player, team)
        with transaction.atomic():
            if on_club:
                _clear_from_club(player)
            years.delete()
        # Salary another club carries on him goes with the contract.
        from npl.transactions.league_moves import note_carried_wipe

        note_carried_wipe(proposal, player, models.LeagueSettings.year())
        applied.append((player, salary))
    if applied:
        refresh_books(team)
    return applied
