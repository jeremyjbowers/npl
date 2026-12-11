"""A declined option year is not exercised.

The salary figure stays on the year. It does not count as his salary.
He comes off the club roster unless a guaranteed year after that option
still binds him, or a guaranteed year for the league year is still open.
The buyout stored on the contract is not charged. This is not a non-tender.
"""

from django.db import transaction
from django.db.models import Q

from npl import models
from npl.sheetload import GUARANTEED, OPTION_CLASSES
from npl.transactions.nontenders import _clear_from_club
from npl.transactions.rules import open_option_year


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
    year = open_option_year(player, team)
    if year is None:
        return False
    return not guaranteed_year_binds(player, team, year)


def cap_relief_for_decline(player, team):
    """League-year option dollars a decline stops counting.

    The buyout on the contract is not part of this. Nothing in the decline
    path charges it.
    """
    year = open_option_year(player, team)
    if year is None or int(year.year) != int(models.LeagueSettings.year()):
        return 0
    return int(year.amount or 0)


def apply_decline(proposal):
    """Mark the open option declined and settle roster and cap.

    A second call finds no open year, so the cap is not credited twice.
    A player already off this club is not assigned to one.
    """
    if proposal.kind != "decline_option" or not proposal.originating_team_id:
        return []
    team = proposal.originating_team
    applied = []
    for asset in proposal.assets.select_related("player").all():
        player = asset.player
        if player is None or asset.asset_type != "player":
            continue
        player.refresh_from_db()
        year = open_option_year(player, team)
        if year is None:
            continue
        year.declined = True
        year.save(update_fields=["declined", "last_modified"])
        result = _settle(player, team, year)
        if result:
            applied.append((result[0], result[1]))
    return applied


def heal_posted_declines():
    """Settle declines that already posted, without filing them again.

    The year is already declined. Take him off the roster and stop counting
    that salary when nothing later is guaranteed. Does not read a sheet,
    does not set player.team to a club, and does not create a player.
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
            result = _settle(player, team, year)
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
    if player is not None and proposal.originating_team_id:
        returned = models.ContractYear.objects.filter(
            contract__player=player,
            contract__team_id=proposal.originating_team_id,
            year=models.LeagueSettings.year(),
            salary_class__in=OPTION_CLASSES,
            declined=True,
            decline_settled=True,
            amount__gt=0,
        ).exists()
    parts = ["The option year is marked declined."]
    if stays:
        parts.append("He stays on the roster because a later guaranteed year still binds him.")
    else:
        parts.append("He is off the roster.")
    if returned:
        parts.append("That option salary returned to cap space.")
    return " ".join(parts)


def _settle(player, team, year):
    """Apply roster and cap for this declined year. Once.

    Does not set player.team to a club. A player already off this club is
    marked settled so a later pass does not credit the cap or assign him.
    """
    if year.decline_settled:
        return None
    on_club = player.team_id == team.id
    stays = guaranteed_year_binds(player, team, year) if on_club else False
    salary = 0
    if on_club and int(year.year) == int(models.LeagueSettings.year()):
        salary = int(year.amount or 0)
    with transaction.atomic():
        if on_club and not stays:
            _clear_from_club(player)
        if salary:
            _return_salary(team, salary)
        year.decline_settled = True
        year.save(update_fields=["decline_settled", "last_modified"])
    if not on_club:
        return None
    return (player, salary, stays)


def _return_salary(team, salary):
    """Put this option amount back into cap space and take it off payroll.

    Cash is left alone. A decline does not charge the buyout, and cutting
    payroll does not refund luxury tax already paid. A blank cash balance
    stays blank.
    """
    salary = int(salary)
    team.cap_space = (team.cap_space or 0) + salary
    team.mlb_payroll = max(0, (team.mlb_payroll or 0) - salary)
    team.contract_salary = max(0, (team.contract_salary or 0) - salary)
    team.save()

    season = models.Season.objects.filter(year=models.LeagueSettings.year()).first()
    if season is None:
        return
    row = models.TeamSeason.objects.filter(team=team, season=season).first()
    if row is None:
        return
    row.cap_space = team.cap_space
    row.mlb_payroll = team.mlb_payroll
    row.contract_salary = team.contract_salary
    row.save()
