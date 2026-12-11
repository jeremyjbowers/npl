"""Offseason rule for players already assigned outright.

Service is the stored MLS figure. A service year is 172 days, and those
days sit in the thousandths: 2.171 is two years and 171 days, and 3.000 is
three years and zero days. Column A on the roster sheet is not read.

Under 3.000 he stays on the club and on the 85-man, and he is not on the
40-man. The outright flag stays, so he is not moved to the active list.
At 3.000 or more he leaves the club, unless a purchase in this league
year's transaction log still stands. That purchase is what puts him on
the 40-man. This module does not file one.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Q

from npl import models
from npl.service_time import service_amount
from npl.transactions.commit_check import LEFT_THE_CLUB, log_bounds, row_code

THREE_YEARS = Decimal("3.000")
# 172 days, written as the thousandths of an MLS figure.
MLS_YEAR = Decimal("0.172")


def normalize_mls(amount):
    """Roll full 172-day years out of the day field.

    A stored 2.172 is three years and zero days. A stored 2.171 stays
    under three years.
    """
    amount = Decimal(amount).quantize(Decimal("0.001"))
    whole = int(amount)
    days = amount - Decimal(whole)
    extra = int(days / MLS_YEAR)
    remainder = (days - (MLS_YEAR * extra)).quantize(Decimal("0.001"))
    return (Decimal(whole + extra) + remainder).quantize(Decimal("0.001"))


def mls_service(player):
    """Normalized MLS, or None when neither service field is stored."""
    amount = service_amount(player)
    if amount is None:
        return None
    return normalize_mls(amount)


def reached_three_years(player):
    service = mls_service(player)
    return service is not None and service >= THREE_YEARS


def standing_purchase(player, year=None):
    """True when a purchase in this league year's log is still his latest move.

    A later release, non-tender, trade, or outright waiver replaces it.
    An older purchase, from before this log, does not keep him on the 40.
    """
    year = models.LeagueSettings.year() if year is None else int(year)
    start, end = log_bounds(year)
    rows = list(
        models.Transaction.objects.filter(
            Q(player=player) | Q(mlb_id=str(player.mlb_id)),
            date__gte=start,
            date__lte=end,
        )
        .select_related("transaction_type")
        .order_by("date", "id")
    )
    seen = {row.proposal_id for row in rows if row.proposal_id}
    events = [(row.date, row.id, row_code(row)) for row in rows if row.date]
    assets = models.TransactionAsset.objects.filter(
        player=player,
        proposal__status=models.TransactionProposal.EXECUTED,
        proposal__kind="purchase_contract",
    ).select_related("proposal")
    for asset in assets:
        if asset.proposal_id in seen or asset.proposal.executed_at is None:
            continue
        on = asset.proposal.executed_at.date()
        if start <= on <= end:
            events.append((on, asset.proposal_id, "purchase_contract"))
    events.sort(key=lambda item: (item[0], item[1]))
    standing = False
    for _when, _ident, code in events:
        if code == "purchase_contract":
            standing = True
        elif code in LEFT_THE_CLUB:
            standing = False
    return standing


@dataclass
class Decision:
    player: object
    action: str
    service: Decimal | None


def classify(player):
    """What this outrighted player should become. He must already be on a club."""
    service = mls_service(player)
    if service is None:
        return Decision(player, "no_service", None)
    if standing_purchase(player):
        return Decision(player, "purchased", service)
    if service >= THREE_YEARS:
        return Decision(player, "free_agent", service)
    return Decision(player, "drop_forty", service)


def outrighted_on_a_club():
    return (
        models.Player.objects.filter(roster_outrighted=True)
        .exclude(team=None)
        .select_related("team")
        .order_by("team__abbreviation", "name", "mlb_id")
    )


def plan_outrights():
    return [classify(player) for player in outrighted_on_a_club()]


def describe(decision):
    player = decision.player
    club = player.team.abbreviation if player.team_id else "no club"
    if decision.service is None:
        service = "no stored service"
    else:
        service = f"{decision.service}"
    if decision.action == "drop_forty" and not player.roster_40man:
        action = "stays outrighted, already off the 40-man"
    else:
        action = {
            "drop_forty": "stays outrighted, off the 40-man",
            "free_agent": "leaves the club",
            "purchased": "already purchased, stays on the club and on the 40-man",
            "no_service": "left as he is",
        }[decision.action]
    return f"{player.name} ({player.mlb_id}) — {club} — {service} — {action}"


def _level(player):
    return player.set_player_level()


def apply_decision(decision):
    """Write one decision. A player who has left the club is left off it.

    Returns the action that was written, or None when nothing changed.
    """
    player = models.Player.objects.select_related("team").get(pk=decision.player.pk)
    if player.team_id is None or not player.roster_outrighted:
        return None
    decision = classify(player)
    if decision.action == "no_service":
        return None
    if decision.action == "purchased":
        if not player.roster_40man:
            player.roster_40man = True
            written = models.Player.objects.filter(
                pk=player.pk, team_id=player.team_id, roster_outrighted=True
            ).update(roster_40man=True, player_level=_level(player))
            if not written:
                return None
        return "purchased"
    if decision.action == "drop_forty":
        if not player.roster_40man:
            return None
        player.roster_40man = False
        written = models.Player.objects.filter(
            pk=player.pk, team_id=player.team_id, roster_outrighted=True
        ).update(roster_40man=False, player_level=_level(player))
        if not written:
            return None
        return "drop_forty"
    team_id = player.team_id
    updates = {}
    for field in player._meta.fields:
        if field.get_internal_type() == "BooleanField" and field.name.startswith("roster_"):
            setattr(player, field.name, False)
            updates[field.name] = False
    player.roster_status = ""
    player.team = None
    player.is_owned = False
    updates["roster_status"] = ""
    updates["team"] = None
    updates["is_owned"] = False
    updates["player_level"] = _level(player)
    written = models.Player.objects.filter(
        pk=player.pk,
        team_id=team_id,
        roster_outrighted=True,
    ).update(**updates)
    if not written:
        return None
    return "free_agent"
