"""A declined club option is not his salary.

The salary figure stays on the year. It does not count as his salary.
He comes off the club roster unless a guaranteed year after that option
still binds him, or a guaranteed year for the league year is still open.
The buyout stored on the contract is debited from cash, once per contract.
This is not a non-tender. A player option is not declined here.
"""

from django.db import transaction
from django.db.models import Q

from npl import models
from npl.payroll import refresh_books
from npl.sheetload import GUARANTEED, OPTION_CLASSES
from npl.transactions.nontenders import _clear_from_club
from npl.transactions.rules import open_club_option_year
from npl.transactions.vesting import settle_known_vests


def guaranteed_year_binds(player, team, option_year):
    """True when a guaranteed year still keeps him on the club.

    A guaranteed year after the declined option binds him. So does a
    guaranteed year for the league year when the declined option is later.
    A year before the league year does not.
    """
    if player is None or team is None or option_year is None:
        return False
    league_year = models.LeagueSettings.year()
    return (
        models.ContractYear.objects.filter(
            contract__player=player,
            contract__team_id=team.id,
            salary_class=GUARANTEED,
            declined=False,
        )
        .exclude(pk=option_year.pk)
        .filter(Q(year__gt=option_year.year) | Q(year__gte=league_year))
        .exists()
    )


def decline_leaves_roster(player, team):
    """True when filing this decline takes him off the club."""
    settle_known_vests(team)
    year = open_club_option_year(player, team)
    if year is None:
        return False
    return not guaranteed_year_binds(player, team, year)


def cap_relief_for_decline(player, team):
    """League-year option dollars a decline stops counting."""
    settle_known_vests(team)
    year = open_club_option_year(player, team)
    if year is None or int(year.year) != int(models.LeagueSettings.year()):
        return 0
    return int(year.amount or 0)


def buyout_debit_for_decline(player, team):
    """Buyout a decline takes from cash. Zero when this contract was already charged."""
    settle_known_vests(team)
    year = open_club_option_year(player, team)
    if year is None:
        return 0
    return _buyout_due(year)


def apply_decline(proposal):
    """Mark the open club option declined and settle roster, cap, and cash.

    A second call finds no open year, so the cap is not credited twice and
    the buyout is not debited twice. A player already off this club is not
    assigned to one.
    """
    if proposal.kind != "decline_option" or not proposal.originating_team_id:
        return []
    team = proposal.originating_team
    settle_known_vests(team)
    applied = []
    for asset in proposal.assets.select_related("player").all():
        player = asset.player
        if player is None or asset.asset_type != "player":
            continue
        player.refresh_from_db()
        year = open_club_option_year(player, team)
        if year is None:
            continue
        year.declined = True
        year.save(update_fields=["declined", "last_modified"])
        result = _settle(player, team, year, proposal)
        if result:
            applied.append((result[0], result[1]))
    return applied


def heal_posted_declines():
    """Settle declines that already posted, without filing them again.

    The year is already declined. Take him off the roster, stop counting
    that salary when nothing later is guaranteed, and debit the buyout once.
    Does not read a sheet, does not set player.team to a club, and does not
    create a player.
    """
    applied = []
    proposals = models.TransactionProposal.objects.filter(
        kind="decline_option",
        status=models.TransactionProposal.EXECUTED,
    ).select_related("originating_team")
    for proposal in proposals:
        team = proposal.originating_team
        if team is None:
            continue
        for asset in proposal.assets.select_related("player").all():
            player = asset.player
            if player is None or asset.asset_type != "player":
                continue
            player.refresh_from_db()
            if player.team_id != team.id:
                continue
            year = (
                models.ContractYear.objects.filter(
                    contract__player=player,
                    contract__team_id=team.id,
                    year__gte=models.LeagueSettings.year(),
                    salary_class__in=OPTION_CLASSES,
                    declined=True,
                    decline_settled=False,
                )
                .order_by("year")
                .first()
            )
            if year is None:
                continue
            result = _settle(player, team, year, proposal)
            if result:
                applied.append(result)
    return applied


def result_sentence(proposal):
    """What the club sees after a decline posts."""
    asset = proposal.assets.filter(player__isnull=False).select_related("player").first()
    player = asset.player if asset else None
    if player is not None:
        player.refresh_from_db()
    stays = (
        player is not None
        and proposal.originating_team_id
        and player.team_id == proposal.originating_team_id
    )
    returned = False
    buyout = 0
    if player is not None and proposal.originating_team_id:
        year = (
            models.ContractYear.objects.filter(
                contract__player=player,
                contract__team_id=proposal.originating_team_id,
                year=models.LeagueSettings.year(),
                salary_class__in=OPTION_CLASSES,
                declined=True,
                decline_settled=True,
            )
            .select_related("contract")
            .first()
        )
        if year is not None and int(year.amount or 0) > 0:
            returned = True
        if year is not None:
            charged = int(year.contract.buyout_amount or 0)
            already = models.ContractYear.objects.filter(
                contract_id=year.contract_id,
                decline_settled=True,
            ).exclude(pk=year.pk).exists()
            if charged and not already:
                buyout = charged
    parts = ["The option year is marked declined."]
    if stays:
        parts.append("He stays on the roster because a later guaranteed year still binds him.")
    else:
        parts.append("He is off the roster.")
    if returned:
        parts.append("That option salary returned to cap space.")
    if buyout:
        parts.append(f"The ${buyout:,} buyout is debited from cash.")
    return " ".join(parts)


def _settle(player, team, year, proposal=None):
    """Apply roster, cap, and the buyout for this declined year. Once.

    Does not set player.team to a club. A player already off this club is
    marked settled so a later pass does not credit the cap or assign him.
    The buyout is still debited when this contract has not been charged.
    """
    if year.decline_settled:
        return None
    on_club = player.team_id == team.id
    stays = guaranteed_year_binds(player, team, year) if on_club else False
    salary = 0
    if on_club and int(year.year) == int(models.LeagueSettings.year()):
        salary = int(year.amount or 0)
    buyout = _buyout_due(year)
    with transaction.atomic():
        if on_club and not stays:
            _clear_from_club(player)
            # Carried salary on a declined option is removed entirely (8.7.5.2.3).
            if proposal is not None:
                from npl.transactions.league_moves import note_carried_wipe

                note_carried_wipe(proposal, player, year.year)
        if salary or buyout:
            _apply_books(team, salary, buyout)
        year.decline_settled = True
        year.save(update_fields=["decline_settled", "last_modified"])
    if not on_club:
        return None
    return (player, salary, stays, buyout)


def _buyout_due(year):
    """The contract buyout, unless an earlier declined year on it was already settled."""
    amount = int(year.contract.buyout_amount or 0)
    if amount <= 0:
        return 0
    already = models.ContractYear.objects.filter(
        contract_id=year.contract_id,
        decline_settled=True,
    ).exclude(pk=year.pk).exists()
    if already:
        return 0
    return amount


def _apply_books(team, salary, buyout):
    """Debit the buyout from cash, then recalculate payroll and cap space.

    The declined year no longer counts, so the recalculation returns that
    option salary to the cap. Cutting payroll does not refund luxury tax
    already paid. A blank cash balance becomes the buyout debit when there
    is one to charge.
    """
    buyout = int(buyout or 0)
    if buyout:
        team.cash = (team.cash or 0) - buyout
        team.save()
        season = models.Season.objects.filter(year=models.LeagueSettings.year()).first()
        row = models.TeamSeason.objects.filter(team=team, season=season).first() if season else None
        if row is not None:
            row.cash = team.cash
            row.save()
    refresh_books(team)
