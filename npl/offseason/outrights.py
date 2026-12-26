"""Offseason rule for players already assigned outright.

Service is the stored MLS figure. A service year is 172 days, and those
days sit in the thousandths: 2.171 is two years and 171 days, and 3.000 is
three years and zero days. Column A on the roster sheet is not read.

Under 3.000 he stays on the club and on the 85-man, and he is not on the
40-man. At 3.000 or more he leaves the club, unless a purchase in this
league year's transaction log still stands. That purchase is what puts him
on the 40-man. This module does not file one.

A player who stays comes off the cap only when all three of these are true:
no guaranteed salary, under Super Two, and under twice the league minimum.
He moves to the non-roster. A guaranteed salary, or a salary at or over
twice the minimum, stays on the cap, and he stays outrighted. The same is
true when he is at or over the Super Two line. Outrighted players otherwise
keep the salary obligation.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.db.models import Q

from npl import models
from npl.offseason.raises import super_two_line
from npl.payroll import refresh_books
from npl.service_time import service_amount
from npl.sheetload import GUARANTEED, league_minimum
from npl.transactions.commit_check import LEFT_THE_CLUB, log_bounds, row_code
from npl.transactions.nontenders import _release_cap
from npl.transactions.pending import _current_salary

THREE_YEARS = Decimal("3.000")
TWO_YEARS = Decimal("2.000")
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


def minimum_salary(year=None):
    """The league minimum for this contract year, and where it came from.

    The season row wins when a director has stored one. Otherwise the CBA
    table in the roster code is used. 2027 in that table is $780,000.
    """
    year = models.LeagueSettings.year() if year is None else int(year)
    season = (
        models.Season.objects.filter(year=year)
        .exclude(league_min=None)
        .order_by("-is_current", "-id")
        .first()
    )
    if season is not None and season.league_min:
        return int(season.league_min), f"the {year} season's stored league minimum"
    table = league_minimum(year)
    if table is not None:
        return int(table), f"the {year} CBA minimum stored in the roster code"
    return None, f"no minimum is stored for {year}"


def super_two_cutoff():
    """78th percentile of stored MLS from 2.000 up to 3.000, or None.

    The site does not store a Super Two line. It is this percentile, the
    same cut the pre-arb raise uses. The line, when it exists, falls in
    that band.
    """
    figures = []
    for player in models.Player.objects.only("service_time", "mls_time").iterator():
        service = mls_service(player)
        if service is not None:
            figures.append(service)
    line = super_two_line(figures)
    if line is None:
        return None
    return Decimal(line).quantize(Decimal("0.001"))


def under_super_two(service, cutoff):
    """True when this service is under the Super Two line.

    Anyone under 2.000 is under that line, including when the percentile
    cannot be computed, because the line is defined to sit at 2.000 or
    above. At 2.000 or more, only a computed line can place him under it.
    """
    if service < TWO_YEARS:
        return True
    if cutoff is None:
        return False
    return service < cutoff


def has_guaranteed_salary(player):
    """True when a guaranteed year for this club covers the league year or later."""
    if not player.team_id:
        return False
    return models.ContractYear.objects.filter(
        contract__player=player,
        contract__team_id=player.team_id,
        year__gte=models.LeagueSettings.year(),
        declined=False,
        salary_class=GUARANTEED,
    ).exists()


def league_year_salary(player):
    """This club's league-year salary, or None when that year is not on file.

    A declined option year is not his salary. The figure is the one a
    purchase would charge.
    """
    if not player.team_id:
        return None
    on_file = models.ContractYear.objects.filter(
        contract__player=player,
        contract__team_id=player.team_id,
        year=models.LeagueSettings.year(),
        declined=False,
    ).exists()
    if not on_file:
        return None
    return int(_current_salary(player, player.team) or 0)


def salary_comes_off_the_cap(player, service, cutoff, minimum):
    """Jarrett's cut for a player who is staying.

    No guaranteed salary, under Super Two, and under twice the minimum.
    A missing minimum does not guess one. A missing salary is not treated
    as $0: without a figure, he stays outrighted and the cap is left alone.
    """
    if has_guaranteed_salary(player):
        return False
    if not under_super_two(service, cutoff):
        return False
    if minimum is None:
        return False
    salary = league_year_salary(player)
    # No league-year figure is not $0. The cut needs a salary to compare.
    if salary is None:
        return False
    return salary < (minimum * 2)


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
    salary: int | None = None


def classify(player, *, cutoff, minimum):
    """What this outrighted player should become. He must already be on a club."""
    service = mls_service(player)
    salary = league_year_salary(player)
    if service is None:
        return Decision(player, "no_service", None, salary)
    if standing_purchase(player):
        return Decision(player, "purchased", service, salary)
    if service >= THREE_YEARS:
        return Decision(player, "free_agent", service, salary)
    if salary_comes_off_the_cap(player, service, cutoff, minimum):
        return Decision(player, "non_roster", service, salary)
    return Decision(player, "drop_forty", service, salary)


def outrighted_on_a_club():
    return (
        models.Player.objects.filter(roster_outrighted=True)
        .exclude(team=None)
        .select_related("team")
        .order_by("team__abbreviation", "name", "mlb_id")
    )


def plan_outrights():
    cutoff = super_two_cutoff()
    minimum, _source = minimum_salary()
    return [classify(player, cutoff=cutoff, minimum=minimum) for player in outrighted_on_a_club()]


def threshold_line():
    """The minimum and Super Two line this run is using."""
    minimum, source = minimum_salary()
    cutoff = super_two_cutoff()
    if minimum is None:
        money = "No league minimum is stored, so the twice-minimum cut is not applied."
    else:
        money = f"Minimum ${minimum:,} ({source}). Twice that is ${minimum * 2:,}."
    if cutoff is None:
        line = (
            "Super Two line could not be computed from stored MLS. "
            "Players under 2.000 are still under Super Two."
        )
    else:
        line = (
            f"Super Two line {cutoff} "
            "(78th percentile of stored MLS from 2.000 up to 3.000)."
        )
    return f"{money} {line}"


def _money(salary):
    if salary is None:
        return "no salary on file"
    return f"${salary:,}"


def describe(decision):
    player = decision.player
    club = player.team.abbreviation if player.team_id else "no club"
    if decision.service is None:
        service = "no stored service"
    else:
        service = f"{decision.service}"
    if decision.action == "drop_forty" and not player.roster_40man:
        action = "stays outrighted, already off the 40-man, salary stays"
    else:
        action = {
            "drop_forty": "stays outrighted, off the 40-man, salary stays",
            "non_roster": "non-roster, salary does not count",
            "free_agent": "leaves the club",
            "purchased": "already purchased, stays on the club and on the 40-man",
            "no_service": "left as he is",
        }[decision.action]
    return f"{player.name} ({player.mlb_id}) — {club} — {service} — {_money(decision.salary)} — {action}"


def _level(player):
    return player.set_player_level()


def apply_decision(decision):
    """Write one decision. A player who has left the club is left off it.

    Returns the action that was written, or None when nothing changed.
    Moving him to the non-roster also returns his league-year salary to
    cap space. The contract year stays, so a later purchase can charge it.
    Leaving the club does not change the cap: his league-year salary
    becomes a carried-salary line on the club's ledger.
    """
    player = models.Player.objects.select_related("team").get(pk=decision.player.pk)
    if player.team_id is None or not player.roster_outrighted:
        return None
    cutoff = super_two_cutoff()
    minimum, _source = minimum_salary()
    decision = classify(player, cutoff=cutoff, minimum=minimum)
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
    if decision.action == "non_roster":
        player.roster_40man = False
        player.roster_outrighted = False
        player.roster_nonroster = True
        salary = decision.salary or 0
        with transaction.atomic():
            written = models.Player.objects.filter(
                pk=player.pk,
                team_id=player.team_id,
                roster_outrighted=True,
            ).update(
                roster_40man=False,
                roster_outrighted=False,
                roster_nonroster=True,
                player_level=_level(player),
            )
            if not written:
                return None
            if salary:
                _release_cap(player.team, salary)
        return "non_roster"
    team_id = player.team_id
    team = player.team
    # Leaving the club does not change the cap: the league-year salary stays
    # on its books as a carried-salary ledger line.
    carried = league_year_salary(player) or 0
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
    if carried:
        models.ClubLedgerEntry.objects.create(
            team=team,
            year=models.LeagueSettings.year(),
            book=models.ClubLedgerEntry.PAYROLL,
            label=player.name[:255],
            detail="Carried salary: outright, left the club",
            amount=carried,
        )
        refresh_books(team)
    return "free_agent"
