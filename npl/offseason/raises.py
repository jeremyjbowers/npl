"""Pre-arbitration raises from Lukas's 2026 arbitration script.

Under one year of service the salary rises 5 percent. From one year up to
two, 10 percent. From two up to the Super Two line, 15 percent. Each result
is at least the new league minimum. A player assigned outright, or on the
non-roster list, does not get that raise while he is still under Super Two.
He is raised only to the new minimum when his current salary is below it.

Super Two is the 78th percentile of MLS figures that are at least 2 and
under 3. Arbitration salaries are the neural net in ``scripts/lukas/npl_arb.py``.
That net is trained once a year by ``scripts/lukas/generate_salaries.py``.
The site reads the CSV it writes and does not import PyTorch.
"""

import math
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings

from npl import models
from npl.sheetload import league_minimum

SUPER_TWO_PERCENTILE = 78


def percentile(values, pct):
    """Same index he uses: ``floor(n * percentile / 100)`` into the sorted list."""
    ordered = sorted(values)
    if not ordered:
        return None
    index = math.floor(len(ordered) * pct / 100)
    return ordered[min(index, len(ordered) - 1)]


def super_two_line(service_figures):
    band = [figure for figure in service_figures if figure is not None and 2 <= figure < 3]
    return percentile(band, SUPER_TWO_PERCENTILE)


def _dollars(amount):
    return int((Decimal(str(amount))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def pre_arb_salary(prior_salary, service, *, outright=False, non_roster=False, super_two=None, new_minimum=None):
    """The next salary, or None when the player is arbitration-eligible.

    ``prior_salary`` of None is a player with no salary for the year that
    just ended. His script sets those players to the new minimum. That case
    is the service-time award, and the caller decides who qualifies.
    """
    if new_minimum is None:
        new_minimum = league_minimum(settings.LEAGUE_YEAR) or 0
    if prior_salary is None:
        return new_minimum
    if super_two is not None and service < super_two and (outright or non_roster):
        return max(prior_salary, new_minimum)
    if service < 1:
        return max(_dollars(Decimal(prior_salary) * Decimal("1.05")), new_minimum)
    if service < 2:
        return max(_dollars(Decimal(prior_salary) * Decimal("1.10")), new_minimum)
    if super_two is not None and service < super_two:
        return max(_dollars(Decimal(prior_salary) * Decimal("1.15")), new_minimum)
    return None


def salary_class_for(service):
    if service < 1:
        return "pre_arb_0"
    if service < 2:
        return "pre_arb_1"
    return "pre_arb_2"


def _service(player):
    if player.service_time is None:
        return None
    return float(player.service_time)


def project_raises(from_year, to_year):
    """Pair each pre-arb player with the salary his script would write.

    A year that already exists is left alone. Arbitration-eligible players
    are listed with a null salary so the net can fill them later.
    """
    figures = [
        _service(player)
        for player in models.Player.objects.exclude(service_time=None).only("service_time")
    ]
    cutoff = super_two_line(figures)
    minimum = league_minimum(to_year) or 0
    rows = []
    seen = set()
    years = (
        models.ContractYear.objects.filter(year=from_year, contract__player__isnull=False)
        .select_related("contract__player")
        .order_by("contract__player_id", "-amount")
    )
    for contract_year in years:
        player = contract_year.contract.player
        if player.pk in seen:
            continue
        seen.add(player.pk)
        service = _service(player)
        if service is None:
            continue
        already = models.ContractYear.objects.filter(contract__player=player, year=to_year).exists()
        if already:
            continue
        amount = pre_arb_salary(
            contract_year.amount,
            service,
            outright=player.roster_outrighted,
            non_roster=player.roster_nonroster,
            super_two=cutoff,
            new_minimum=minimum,
        )
        rows.append(
            {
                "player": player,
                "contract": contract_year.contract,
                "service": service,
                "prior": contract_year.amount,
                "salary": amount,
                "salary_class": None if amount is None else salary_class_for(service),
                "arbitration": amount is None,
            }
        )
    return {"super_two": cutoff, "minimum": minimum, "rows": rows}


def write_raises(projected, to_year):
    written = 0
    for row in projected["rows"]:
        if row["salary"] is None:
            continue
        models.ContractYear.objects.create(
            contract=row["contract"],
            year=to_year,
            amount=row["salary"],
            salary_class=row["salary_class"],
        )
        written += 1
    return written
