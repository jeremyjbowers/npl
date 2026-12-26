"""An approved purchase puts the player on the club roster and onto the cap.

Posting applies that effect immediately. ``manifest_executed_purchases``
walks executed proposals to fix roster or cap drift; run it via
``reapply_executed_moves`` when sheets are no longer reloaded hourly.
"""

from django.db import transaction

from npl import models
from npl.payroll import refresh_books
from npl.sheetload import settle_books
from npl.transactions.pending import _current_salary

# Section flags that keep a 40-man player out of the MLB roster on the club page.
MINOR_ASSIGNMENT = (
    "roster_tripleA",
    "roster_tripleA_option",
    "roster_doubleA",
    "roster_singleA",
    "roster_nonroster",
    "roster_outrighted",
    "roster_foreign",
)


def apply_purchase(proposal):
    """Move each purchased player onto the 40-man and charge his salary.

    A player already on the 40-man is left alone. That is how a later sheet
    load that already lists him is not charged a second time.
    """
    if proposal.kind != "purchase_contract" or not proposal.originating_team_id:
        return []
    team = models.Team.objects.get(pk=proposal.originating_team_id)
    applied = []
    for asset in proposal.assets.select_related("player").all():
        player = asset.player
        if player is None or asset.asset_type != "player":
            continue
        player.refresh_from_db()
        if player.roster_40man:
            continue
        # A later move put him on another club. Leave that roster alone.
        if player.team_id not in (None, team.id):
            continue
        salary = _current_salary(player, team)
        if player.team_id is None:
            player.team = team
        player.roster_40man = True
        player.roster_status = "MLB"
        for flag in MINOR_ASSIGNMENT:
            setattr(player, flag, False)
        with transaction.atomic():
            player.save()
            if salary:
                _charge(team, salary)
        if salary:
            team.refresh_from_db()
        applied.append((player, salary))
    return applied


def manifest_executed_purchases():
    """Apply every approved purchase that is not already on the 40-man."""
    proposals = models.TransactionProposal.objects.filter(
        kind="purchase_contract",
        status=models.TransactionProposal.EXECUTED,
    ).select_related("originating_team")
    applied = []
    for proposal in proposals:
        applied.extend(apply_purchase(proposal))
    return applied


def _charge(team, salary):
    """Charge the new luxury tax to cash, then recalculate payroll and cap space.

    Passing the cap charges the new luxury tax to cash, the same way a
    filing is checked before it is stored. Payroll and cap space come from
    the contracts and the ledger, which already include this player.
    """
    salary = int(salary)
    settled = settle_books(team.cap_space, team.cash, cap_delta=-salary)
    team.cash = settled["cash_after"]
    if settled["luxury_tax"]:
        team.cash_borrowing = (team.cash_borrowing or 0) + settled["luxury_tax"]
    team.save()

    season = models.Season.objects.filter(year=models.LeagueSettings.year()).first()
    row = models.TeamSeason.objects.filter(team=team, season=season).first() if season else None
    if row is not None:
        row.cash = team.cash
        if settled["luxury_tax"]:
            row.cash_borrowing = (row.cash_borrowing or 0) + settled["luxury_tax"]
        row.save()
    refresh_books(team)
