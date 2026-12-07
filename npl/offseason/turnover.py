"""Move the league forward one season inside the database.

Pre-arbitration raises are ``project_raises``. Arbitration prices are the
one-time salary file, and only for the year that file was built for.
A contract year that is already stored is left alone. Running the
turnover twice does not raise anyone a second time and does not replace
a salary a posted transaction already wrote.

A long-term contract keeps the dollars on the calendar year they were
signed for. Advancing it is the season change: the new year becomes
current, and the salary stored on that year is the one in force.
"""

from django.db import transaction

from npl import models
from npl.offseason.raises import project_raises, write_raises
from npl.offseason.salary_file import SALARY_FILE_YEAR, apply_salaries, read_salaries

# Guaranteed money and the three option kinds. Pre-arb and arbitration
# are new one-year deals, not the rest of a contract already signed.
LONG_TERM = ("guaranteed", "club_option", "vesting_option", "player_option")


def year_action(from_year, to_year):
    """How the current season moves, if it moves.

    ``increment`` opens ``to_year``. ``already`` means that season is
    current. ``leave`` means the current season is some other year, and
    this run must not drag it forward or back.
    """
    current = models.Season.objects.filter(is_current=True).order_by("-year").first()
    if current is None:
        return "increment", None
    if current.year == to_year:
        return "already", current
    if current.year == from_year:
        return "increment", current
    return "leave", current


def plan_turnover(from_year, to_year, salary_rows=None):
    """The contracts this turnover would write. Nothing is saved."""
    action, current = year_action(from_year, to_year)
    projected = project_raises(from_year, to_year)
    pre_arb = [row for row in projected["rows"] if not row["arbitration"]]
    arbitration_candidates = [row for row in projected["rows"] if row["arbitration"]]
    file_year = to_year == SALARY_FILE_YEAR
    if file_year:
        if salary_rows is None:
            salary_rows = read_salaries()
        arbitration_rows, arbitration_counts = _arbitration_rows(salary_rows, to_year)
    else:
        arbitration_rows = []
        arbitration_counts = {
            "already": 0,
            "missing_player": 0,
            "missing_contract": 0,
        }
    pre_ids = {row["player"].mlb_id for row in pre_arb}
    arbitration_rows = [row for row in arbitration_rows if row["mlb_id"] not in pre_ids]
    priced = {row["mlb_id"] for row in arbitration_rows}
    already_priced = set()
    if file_year and salary_rows:
        already_priced = _players_with_year(
            [row["mlb_id"] for row in salary_rows if row["source"] == "arbitration"],
            to_year,
        )
    unpriced = [
        row
        for row in arbitration_candidates
        if row["player"].mlb_id not in priced and row["player"].mlb_id not in already_priced
    ]
    covered = pre_ids | priced
    gaps = [contract for contract in long_term_gaps(to_year) if contract.player_id not in covered]
    return {
        "from_year": from_year,
        "to_year": to_year,
        "year_action": action,
        "current": current,
        "super_two": projected["super_two"],
        "minimum": projected["minimum"],
        "pre_arb": pre_arb,
        "arbitration_rows": arbitration_rows,
        "arbitration_counts": arbitration_counts,
        "unpriced": unpriced,
        "file_year": file_year,
        "long_term": long_term_contracts(to_year),
        "gaps": gaps,
        "writable": action in {"increment", "already"},
    }


def apply_turnover(plan):
    """Write the plan. A season that is not the year being opened is not moved."""
    if not plan["writable"]:
        return {"year": plan["year_action"], "raises": 0, "arbitration": _empty_salaries()}
    with transaction.atomic():
        year = _open_year(plan["to_year"]) if plan["year_action"] == "increment" else "already"
        raises = write_raises({"rows": plan["pre_arb"]}, plan["to_year"]) if plan["pre_arb"] else 0
        arbitration = (
            apply_salaries(plan["arbitration_rows"], plan["to_year"], overwrite=False)
            if plan["arbitration_rows"]
            else _empty_salaries()
        )
    return {"year": year, "raises": raises, "arbitration": arbitration}


def long_term_contracts(to_year):
    """Deals that still have a year after ``to_year``, with that year's salary."""
    later_ids = set(
        models.ContractYear.objects.filter(year__gt=to_year).values_list("contract_id", flat=True)
    )
    if not later_ids:
        return []
    rows = (
        models.ContractYear.objects.filter(
            contract_id__in=later_ids,
            year=to_year,
            salary_class__in=LONG_TERM,
        )
        .select_related("contract__player")
        .order_by("contract__player__name", "id")
    )
    chosen = []
    seen = set()
    for row in rows:
        if row.contract_id in seen or row.contract is None or row.contract.player_id is None:
            continue
        seen.add(row.contract_id)
        chosen.append(row)
    return chosen


def long_term_gaps(to_year):
    """Multi-year deals with a later year stored and nothing for ``to_year``."""
    later_ids = set(
        models.ContractYear.objects.filter(year__gt=to_year).values_list("contract_id", flat=True)
    )
    if not later_ids:
        return []
    covered = set(
        models.ContractYear.objects.filter(contract_id__in=later_ids, year=to_year).values_list(
            "contract_id", flat=True
        )
    )
    missing_ids = later_ids - covered
    if not missing_ids:
        return []
    return list(
        models.Contract.objects.filter(pk__in=missing_ids)
        .select_related("player")
        .order_by("player__name", "id")
    )


def _open_year(to_year):
    season = models.Season.objects.filter(year=to_year).order_by("-id").first()
    if season is None:
        season = models.Season(year=to_year, phase=models.Season.OFFSEASON)
    season.is_current = True
    season.save()
    return "incremented"


def _arbitration_rows(salary_rows, year):
    """Arbitration prices for players who do not already have ``year`` stored."""
    candidates = [
        row
        for row in salary_rows
        if row["source"] == "arbitration" and row["projected_2027"] is not None
    ]
    ids = [row["mlb_id"] for row in candidates]
    have_year = _players_with_year(ids, year)
    players = {
        player.mlb_id: player
        for player in models.Player.objects.filter(mlb_id__in=ids).only("mlb_id", "name", "team_id")
    }
    contracted = set(
        models.Contract.objects.filter(player_id__in=list(players)).values_list("player_id", flat=True)
    )
    write = []
    already = 0
    missing_player = 0
    missing_contract = 0
    for row in candidates:
        player = players.get(row["mlb_id"])
        if player is None:
            missing_player += 1
            continue
        if row["mlb_id"] in have_year:
            already += 1
            continue
        if player.mlb_id not in contracted:
            missing_contract += 1
            continue
        write.append(row)
    return write, {
        "already": already,
        "missing_player": missing_player,
        "missing_contract": missing_contract,
    }


def _players_with_year(mlb_ids, year):
    if not mlb_ids:
        return set()
    return set(
        models.ContractYear.objects.filter(
            year=year,
            contract__player__mlb_id__in=mlb_ids,
        ).values_list("contract__player__mlb_id", flat=True)
    )


def _empty_salaries():
    return {
        "written": 0,
        "missing_player": 0,
        "missing_contract": 0,
        "skipped": 0,
        "left": 0,
    }
