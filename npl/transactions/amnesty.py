"""Contract amnesty: a new owner drops a player and his contract is voided.

The league office posts it. The player leaves the club and becomes a free
agent. Every year of his contract with the club is deleted, so no salary
counts for this year or any later year, and there is no termination pay,
buyout, or cash charge. Carried salary another club owes on him is left as
it is; the league office settles that by hand.

A sheet reload rebuilds contracts from the club tabs, so
``manifest_executed_moves`` replays a posted amnesty: a player back on the
club leaves again, and a rebuilt contract is voided again.
"""

from django.db import transaction

from npl import models
from npl.payroll import refresh_books
from npl.transactions.nontenders import _clear_from_club
from npl.transactions.pending import _current_salary


def contract_lines(player, team):
    """The contract years being voided, as "2027 $19,300,900" strings, oldest first."""
    rows = (
        models.ContractYear.objects.filter(contract__player=player, contract__team=team)
        .order_by("year")
        .values_list("year", "amount", "declined")
    )
    return [
        f"{year} ${amount:,}" + (" (declined)" if declined else "")
        for year, amount, declined in rows
    ]


def apply_amnesty(proposal):
    """Take each player off the club and delete his contract with it.

    Returns (player, league-year salary) for each player this run changed.
    A player already gone with no contract left is skipped, so a second run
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
        contracts = models.Contract.objects.filter(player=player, team=team)
        on_club = player.team_id == team.id
        if not on_club and not contracts.exists():
            continue
        salary = _current_salary(player, team)
        with transaction.atomic():
            if on_club:
                _clear_from_club(player)
            models.ContractYear.objects.filter(contract__in=contracts).delete()
            contracts.delete()
        applied.append((player, salary))
    if applied:
        refresh_books(team)
    return applied
