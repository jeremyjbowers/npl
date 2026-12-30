"""Relabel one-year tender salaries that were stored as guaranteed.

The club books sheets marked almost every salary for the league year as
guaranteed, including arbitration and pre-arbitration renewals. Under NPL
Rules 5.1, 5.3, and 8.4.2 those are not guaranteed until the regular season
starts, and a club can non-tender them. Payroll and cap space do not read
the class, so relabeling changes no money. It changes the label clubs see,
and it makes the stored class match what the release and non-tender checks
already assume (``league_moves._tender_renewal``, ``rules._nontender_contract``).

A guaranteed league-year salary is a tender when:

- the player is on the club holding the contract,
- he has under six years of NPL service,
- nothing on the contract is written after the league year,
- the contract notes don't name an extension, posting, or qualifying offer
  (those are kept) or a free-agent signing other than last season's
  in-season deal (those are listed as unclear),
- the year before on the same contract was a tender class, or was the
  league minimum (also mislabeled guaranteed), or there was none and this
  salary is the league minimum.

Anything else that looks like a tender (no service figure, a prior-year
guaranteed salary above the minimum, a salary of $10M or more) is listed as
unclear and left alone.

The new class follows service: under 1 year pre_arb_0, under 2 pre_arb_1,
under 3 pre_arb_2 unless he is at or past the Super Two line (or the year
before was already arbitration), and arbitration from 3 years on.
"""

import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.db import transaction

from npl import models
from npl.offseason.raises import super_two_line
from npl.sheetload import league_minimum

GUARANTEED = "guaranteed"
ARBITRATION = "arbitration"
PRE_ARB = ("pre_arb_0", "pre_arb_1", "pre_arb_2")
TENDER_CLASSES = set(PRE_ARB) | {ARBITRATION}

RELABEL = "relabel"
UNCLEAR = "unclear"
KEEP = "keep"
CHECK = "check"

BIG_SALARY = 10_000_000
# A note that names a deal that runs through this year. Kept as guaranteed.
SIGNED_NOTE = re.compile(
    r"\b(extension\w*|extend\w*|posting|posted|qualifying|QO|elect free agency)\b",
    re.IGNORECASE,
)
# An in-season free-agent deal last year was a one-year guarantee for that
# season only; this year's salary is still his tender (NPL Rules 8.4.2).
IN_SEASON_FA = re.compile(r"in[\s-]*season\s+FA(\s*\(\d{4}\))?", re.IGNORECASE)
# Any other free-agent signing note: could be a two-year deal. Listed, not changed.
FA_NOTE = re.compile(r"\b(FA|free\s*agen\w*|signed|signing)\b", re.IGNORECASE)


def service_years(player):
    if player.service_time is not None:
        return Decimal(player.service_time)
    text = (player.mls_time or "").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def tender_class(service, super_two, prior_class=None):
    if service < 1:
        return "pre_arb_0"
    if service < 2:
        return "pre_arb_1"
    if service < 3:
        if prior_class == ARBITRATION or (super_two is not None and service >= super_two):
            return ARBITRATION
        return "pre_arb_2"
    return ARBITRATION


def _super_two():
    figures = [
        Decimal(value)
        for value in models.Player.objects.exclude(service_time=None).values_list("service_time", flat=True)
    ]
    return super_two_line(figures)


def plan(year=None, club=None):
    """Every league-year row that is or looks like a tender, with a verdict.

    Returns {"year", "super_two", "rows"}. Each row has group (relabel,
    unclear, check), reason, new_class, and the ContractYear.
    """
    year = int(year or models.LeagueSettings.year())
    super_two = _super_two()
    minimum = league_minimum(year)
    prior_minimum = league_minimum(year - 1)

    years = (
        models.ContractYear.objects.filter(year=year, contract__isnull=False, contract__player__isnull=False)
        .filter(salary_class__in=[GUARANTEED, *TENDER_CLASSES])
        .select_related("contract__team", "contract__player__team")
    )
    if club:
        years = years.filter(contract__team__abbreviation__iexact=club)
    years = list(years)
    contract_ids = {cy.contract_id for cy in years}
    by_contract = defaultdict(dict)
    for other in models.ContractYear.objects.filter(contract_id__in=contract_ids).exclude(year=year):
        by_contract[other.contract_id][other.year] = other

    rows = []
    for cy in years:
        contract = cy.contract
        player = contract.player
        if contract.team_id is None or player.team_id != contract.team_id:
            continue
        service = service_years(player)
        others = by_contract[contract.pk]
        later = any(y > year for y in others)
        prior = others.get(year - 1)
        notes = (contract.notes or "").strip()
        signed = bool(SIGNED_NOTE.search(notes))
        fa_note = bool(FA_NOTE.search(IN_SEASON_FA.sub("", notes)))

        if cy.salary_class in TENDER_CLASSES:
            # Already labeled a tender. Flag the ones that can't be.
            if service is not None and service >= 6:
                rows.append(_row(cy, service, CHECK, "labeled a tender, but 6+ years of service"))
            elif later:
                rows.append(_row(cy, service, CHECK, "labeled a tender, but the contract runs past this year"))
            elif signed:
                rows.append(_row(cy, service, CHECK, f"labeled a tender, but notes say: {notes}"))
            continue

        if service is not None and service >= 6:
            continue
        if later:
            continue
        if signed:
            continue
        if fa_note:
            rows.append(_row(cy, service, UNCLEAR, f"notes say: {notes}", super_two=super_two))
            continue
        if service is None:
            rows.append(_row(cy, None, UNCLEAR, "no service time on file", super_two=super_two))
            continue
        if cy.amount and cy.amount >= BIG_SALARY:
            rows.append(_row(cy, service, UNCLEAR, "salary of $10M or more with no note saying why", super_two=super_two))
            continue
        prior_class = prior.salary_class if prior is not None else None
        if prior is not None and prior.salary_class in TENDER_CLASSES:
            reason = f"{year - 1} was {prior.get_salary_class_display().lower()}"
        elif prior is not None and prior.salary_class == GUARANTEED:
            if prior_minimum and prior.amount is not None and prior.amount <= prior_minimum:
                reason = f"{year - 1} was the league minimum, also marked guaranteed"
            else:
                rows.append(
                    _row(cy, service, UNCLEAR, f"{year - 1} was a guaranteed ${prior.amount or 0:,} with no note", super_two=super_two)
                )
                continue
        elif prior is None:
            if minimum and cy.amount == minimum:
                reason = f"no {year - 1} salary; {year} is the league minimum"
            else:
                rows.append(_row(cy, service, UNCLEAR, f"no {year - 1} salary on this contract", super_two=super_two))
                continue
        else:
            rows.append(
                _row(cy, service, UNCLEAR, f"{year - 1} was {prior.get_salary_class_display().lower()}", super_two=super_two)
            )
            continue
        new_class = tender_class(service, super_two, prior_class)
        rows.append(_row(cy, service, RELABEL, reason, new_class))

    rows.sort(key=lambda r: (r["club"], r["group"], r["player"]))
    return {"year": year, "super_two": super_two, "rows": rows}


def _row(cy, service, group, reason, new_class=None, super_two=None, prior_class=None):
    contract = cy.contract
    if new_class is None and group == UNCLEAR:
        # What it would become with --include-unclear. No service on file is
        # a new contract at the minimum, so the youngest class.
        new_class = tender_class(service if service is not None else Decimal(0), super_two, prior_class)
    if new_class is None and group == CHECK:
        new_class = GUARANTEED
    return {
        "id": cy.pk,
        "club": contract.team.abbreviation if contract.team_id else "",
        "player": contract.player.name,
        "mlb_id": contract.player.mlb_id,
        "service": service,
        "amount": cy.amount,
        "current": cy.salary_class,
        "new_class": new_class,
        "group": group,
        "reason": reason,
        "contract_year": cy,
    }


@transaction.atomic
def apply(rows, include_unclear=False, fix_check=False, keep=()):
    """Write the chosen rows. Only salary_class changes; no money moves.

    The relabel group always. The unclear group with ``include_unclear``,
    the check group (tender label back to guaranteed) with ``fix_check``.
    A player whose mlb_id is in ``keep`` is never changed.
    """
    keep = {str(item).strip() for item in keep if str(item).strip()}
    groups = {RELABEL}
    if include_unclear:
        groups.add(UNCLEAR)
    if fix_check:
        groups.add(CHECK)
    changed = 0
    for row in rows:
        if row["group"] not in groups or not row["new_class"] or str(row["mlb_id"]) in keep:
            continue
        cy = models.ContractYear.objects.select_for_update().get(pk=row["id"])
        if cy.salary_class != row["current"]:
            continue
        cy.salary_class = row["new_class"]
        cy.save(update_fields=["salary_class", "last_modified"])
        changed += 1
    return changed
