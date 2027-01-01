"""An approved purchase puts the player on the club roster and onto the cap.

Posting applies that effect immediately. ``manifest_executed_purchases``
walks executed proposals to fix roster or cap drift; run it via
``reapply_executed_moves`` when sheets are no longer reloaded hourly.
"""

from decimal import Decimal

from django.db import transaction

from npl import models
from npl.payroll import refresh_books
from npl.sheetload import settle_books
from npl.transactions.pending import _current_salary, has_league_year_salary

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
    load that already lists him is not charged a second time. A first
    purchase also starts his service at 0.000 with three options.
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
        if player.team_id is None:
            player.team = team
        player.roster_40man = True
        player.roster_status = "MLB"
        start_service_clock(player)
        for flag in MINOR_ASSIGNMENT:
            setattr(player, flag, False)
        with transaction.atomic():
            player.save()
            give_minimum_contract(player, team, proposal)
            salary = _current_salary(player, team)
            if salary:
                _charge(team, salary)
        if salary:
            team.refresh_from_db()
        applied.append((player, salary))
    return applied


FIRST_SERVICE = Decimal("0.000")
FIRST_OPTIONS = 3


def start_service_clock(player):
    """A first purchase starts him at 0.000 service and three option years.

    Rule 8.3.2: the club gets three option years the first time he is added.
    A minor leaguer who was never on a 40-man has no MLS figure (the sheet
    shows his arrival year instead) and no option count. A player who was on
    a 40-man before, was outrighted or released, and is purchased again
    keeps the service and options he already has. Returns True when it
    filled anything in.
    """
    changed = False
    if player.service_time is None and not (player.mls_time or "").strip():
        player.service_time = FIRST_SERVICE
        player.mls_time = "0.000"
        changed = True
    if player.options is None:
        player.options = FIRST_OPTIONS
        changed = True
    return changed


def give_minimum_contract(player, team, proposal=None):
    """Give him a league-minimum contract year when he has none for the league year.

    A purchased minor leaguer with no league-year salary on file is signed
    at the league minimum. Any league-year year he already has with the club,
    from the sheet or entered by hand, is left alone, so this never writes a
    second one. Returns the year written, or None.
    """
    if has_league_year_salary(player, team):
        return None
    from npl.offseason.outrights import minimum_salary
    from npl.offseason.raises import salary_class_for

    minimum, _source = minimum_salary()
    if not minimum:
        return None
    year = models.LeagueSettings.year()
    service = float(player.service_time) if player.service_time is not None else 0.0
    note = "League minimum on purchase"
    if proposal is not None and proposal.pk:
        note = f"{note} (proposal #{proposal.pk})"
    # Add the year to the contract he already has with the club, the one
    # the cap reads first, so he never ends up with two contracts.
    contract = models.Contract.objects.filter(player=player, team=team).first()
    if contract is None:
        contract = models.Contract.objects.create(
            player=player, team=team, total_years=1, total_amount=minimum, notes=note
        )
    else:
        contract.notes = f"{contract.notes}\n{note}" if contract.notes else note
        contract.save(update_fields=["notes"])
    return models.ContractYear.objects.create(
        contract=contract, year=year, amount=minimum, salary_class=salary_class_for(service)
    )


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
