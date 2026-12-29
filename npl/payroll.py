"""Payroll and cap space, worked out from the site's own tables.

The club books sheets are no longer the source of truth. A club's payroll
for a year is the salary of every contract year it holds for a player still
on the club, less declined option years and players in the minors off the
40-man (a purchase puts them on it), plus that year's payroll lines on
its ledger (termination pay, carried salary, cap space traded). Cap space is
that year's ``SalaryCap`` row less payroll.

``refresh_books`` stores those figures on the club and on its ``TeamSeason``
row, so the pages, the filing checks, and the MCP server keep reading the
same fields. Cash is left alone: the filings still charge luxury tax and
buyouts to it.
"""

from django.db.models import Q, Sum

from npl import models


# A player assigned to the minors off the 40-man does not count until a
# purchase puts him on it. Optioned players are still on the 40-man, and
# the foreign list, injured lists, and outright list still count.
MINOR_ONLY = (
    Q(contract__player__roster_tripleA=True)
    | Q(contract__player__roster_doubleA=True)
    | Q(contract__player__roster_singleA=True)
    | Q(contract__player__roster_nonroster=True)
) & Q(contract__player__roster_40man=False)


def contract_salary(team, year):
    total = (
        models.ContractYear.objects.filter(
            contract__team=team,
            contract__player__team=team,
            year=int(year),
            declined=False,
        )
        .exclude(MINOR_ONLY)
        .aggregate(total=Sum("amount"))["total"]
    )
    return int(total or 0)


def ledger_payroll(team, year):
    total = models.ClubLedgerEntry.objects.filter(
        team=team,
        year=int(year),
        book=models.ClubLedgerEntry.PAYROLL,
    ).aggregate(total=Sum("amount"))["total"]
    return int(total or 0)


def is_carried_salary_entry(entry):
    """A payroll ledger line whose label or note names carried salary.

    Sheet rows say "Carried salary by Villagers" or "Carried by GmbH".
    An outright that leaves the club writes "Carried salary" in the note.
    Cash lines such as carried reserves are a different book.
    """
    if entry.book != models.ClubLedgerEntry.PAYROLL:
        return False
    return "carried" in f"{entry.label} {entry.detail}".lower()


def _ledger_years(entries):
    """Ledger lines grouped by year, in order, with each year's total."""
    years = []
    current = None
    for entry in entries:
        if current is None or current["year"] != entry.year:
            current = {"year": entry.year, "lines": [], "total": 0}
            years.append(current)
        current["lines"].append(entry)
        current["total"] += entry.amount
    return years


def carried_salary_years(team):
    """Carried-salary ledger lines grouped by year, with each year's total."""
    entries = models.ClubLedgerEntry.objects.filter(
        team=team,
        book=models.ClubLedgerEntry.PAYROLL,
    ).order_by("year", "row_order", "id")
    return _ledger_years(entry for entry in entries if is_carried_salary_entry(entry))


def ledger_book_years(team, book):
    """Every cash or IFA ledger line of the club, grouped by year.

    These are the changes to the club's cash reserves or IFA pool: lines
    loaded from the club books (carried reserves, distributed funds,
    penalties) and lines that posted trades and signings wrote.
    """
    entries = models.ClubLedgerEntry.objects.filter(team=team, book=book).order_by(
        "year", "row_order", "id"
    )
    return _ledger_years(entries)


def club_books(team, year=None):
    """Payroll, contract salary, and cap space for ``year``.

    ``cap_space`` is None when the site has no salary cap stored for that year.
    """
    year = int(year or models.LeagueSettings.year())
    contracts = contract_salary(team, year)
    payroll = contracts + ledger_payroll(team, year)
    cap = models.SalaryCap.amount_for(year)
    return {
        "year": year,
        "salary_cap": cap,
        "contract_salary": contracts,
        "mlb_payroll": payroll,
        "cap_space": None if cap is None else cap - payroll,
    }


def refresh_books(team, year=None):
    """Store this year's calculated payroll and cap space on the club.

    The club's own fields are the league year. Another year writes only its
    ``TeamSeason`` row. A year with no stored cap leaves cap space as it was.
    """
    league_year = models.LeagueSettings.year()
    books = club_books(team, year or league_year)
    fields = {"mlb_payroll": books["mlb_payroll"], "contract_salary": books["contract_salary"]}
    if books["cap_space"] is not None:
        fields["cap_space"] = books["cap_space"]

    if books["year"] == league_year:
        for name, value in fields.items():
            setattr(team, name, value)
        team.save(update_fields=list(fields) + ["last_modified"])

    season = (
        models.Season.objects.filter(year=books["year"]).order_by("-is_current", "-id").first()
    )
    if season is not None:
        row = models.TeamSeason.objects.filter(team=team, season=season).first()
        if row is None:
            row = models.TeamSeason(team=team, season=season)
        for name, value in fields.items():
            setattr(row, name, value)
        row.save()
    return books


def refresh_all(year=None):
    """Recalculate every active club. Returns (team, books) pairs."""
    return [
        (team, refresh_books(team, year))
        for team in models.Team.objects.filter(active=True).order_by("id")
    ]
