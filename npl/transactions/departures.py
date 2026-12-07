"""Club departures that free cap space when posted to the ledger.

Non-tender, release, and contract amnesty take the player off the
organization and return his league-year salary to cap space. Retirement
and death take him off the club without a salary credit in the impact
model. Posting applies these effects immediately.
"""

from django.conf import settings
from django.db import transaction

from npl import models
from npl.sheetload import settle_books
from npl.transactions.pending import _current_salary, money_moves

CAP_DEPARTURE_KINDS = frozenset({"non_tender", "release", "contract_amnesty"})
ROSTER_DEPARTURE_KINDS = frozenset({"retirement", "death"})
ALL_DEPARTURE_KINDS = CAP_DEPARTURE_KINDS | ROSTER_DEPARTURE_KINDS


def _clear_from_club(player):
    for field in models.Player._meta.fields:
        if field.name.startswith("roster_"):
            setattr(player, field.name, False)
    player.team = None
    player.roster_status = ""
    player.save()


def apply_club_departure(proposal):
    if proposal.kind not in ALL_DEPARTURE_KINDS or not proposal.originating_team_id:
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
        salary = 0
        if proposal.kind in CAP_DEPARTURE_KINDS:
            salary = _current_salary(player, team)
        with transaction.atomic():
            _clear_from_club(player)
            if salary:
                _release_cap(team, salary)
        if salary:
            team.refresh_from_db()
        applied.append((player, salary))

    _apply_extra_money(proposal, team)
    return applied


def manifest_executed_departures():
    proposals = models.TransactionProposal.objects.filter(
        kind__in=ALL_DEPARTURE_KINDS,
        status=models.TransactionProposal.EXECUTED,
    ).select_related("originating_team")
    applied = []
    for proposal in proposals:
        applied.extend(apply_club_departure(proposal))
    return applied


apply_non_tender = apply_club_departure


def manifest_executed_non_tenders():
    proposals = models.TransactionProposal.objects.filter(
        kind="non_tender",
        status=models.TransactionProposal.EXECUTED,
    ).select_related("originating_team")
    applied = []
    for proposal in proposals:
        applied.extend(apply_club_departure(proposal))
    return applied


def _release_cap(team, salary):
    salary = int(salary)
    settled = settle_books(team.cap_space, team.cash, cap_delta=salary)
    team.cap_space = settled["cap_after"]
    team.cash = settled["cash_after"]
    team.mlb_payroll = max(0, (team.mlb_payroll or 0) - salary)
    team.contract_salary = max(0, (team.contract_salary or 0) - salary)
    team.save()
    _sync_team_season(team)


def _apply_extra_money(proposal, team):
    """Cash or IFA lines on the filing, not the automatic salary-to-cap relief."""
    assets = [
        {
            "asset_type": asset.asset_type,
            "player": asset.player,
            "from_team": asset.from_team,
            "to_team": asset.to_team,
            "amount": asset.amount,
        }
        for asset in proposal.assets.all()
    ]
    totals = {}
    for team_id, field, delta in money_moves(proposal.kind, team, assets, proposal.contract_terms):
        if field == "cap":
            continue
        bucket = totals.setdefault(team_id, {"cash": 0, "ifa": 0})
        bucket[field] += delta
    for team_id, bucket in totals.items():
        club = team if team_id == team.id else models.Team.objects.filter(pk=team_id).first()
        if club is None or (not bucket["cash"] and not bucket["ifa"]):
            continue
        settled = settle_books(club.cap_space, club.cash, cash_delta=bucket["cash"])
        club.cap_space = settled["cap_after"]
        club.cash = settled["cash_after"]
        if bucket["ifa"]:
            club.ifa = (club.ifa or 0) + bucket["ifa"]
        club.save()
        _sync_team_season(club)


def _sync_team_season(team):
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