"""Payroll and cap space, worked out from the site's own tables.

The club books sheets are no longer the source of truth. A club's payroll
for a year is the salary of every contract year it holds for a player still
on the club, less declined option years and players in the minors off the
40-man (a purchase puts them on it), plus that year's payroll lines on
its ledger (termination pay, carried salary, cap space traded). Cap space is
that year's ``SalaryCap`` row less payroll.

``refresh_books`` stores those figures, with carried salary, on the club
and on its ``TeamSeason`` row, so the pages, the filing checks, and the MCP
server keep reading the same fields. They stay current on their own: any
save to a contract year, contract, payroll ledger line, club roster spot,
or salary cap recalculates the clubs it touches (``npl.payroll_signals``). Cash is left alone: the filings still charge luxury tax and
buyouts to it.
"""

import re
import threading
import unicodedata
from contextlib import contextmanager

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


def counted_contract_years(team, year=None):
    """The contract years that count on this club's payroll.

    The player is still on the club, the year is not a declined option,
    and he is not in the minors off the 40-man.
    """
    years = models.ContractYear.objects.filter(
        contract__team=team,
        contract__player__team=team,
        declined=False,
    ).exclude(MINOR_ONLY)
    if year is not None:
        years = years.filter(year=int(year))
    return years


def contract_salary(team, year):
    total = counted_contract_years(team, year).aggregate(total=Sum("amount"))["total"]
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

    Sheet rows say "Carried salary by Villagers" or "Carried by GmbH", on
    both the paying club (+) and the club holding the contract (-). A trade
    posted on the site writes "Paid by GmbH" on the holder's credit line.
    An outright that leaves the club writes "Carried salary" in the note.
    Cash lines such as carried reserves are a different book.
    """
    if entry.book != models.ClubLedgerEntry.PAYROLL:
        return False
    text = f"{entry.label} {entry.detail}".lower()
    return "carried" in text or str(entry.detail or "").strip().lower().startswith("paid by ")


def _fold(text):
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub(r"\b(jr|sr|ii|iii|iv)\b\.?", " ", text)
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text).split())


def name_key(label):
    """'Edman, Tommy' and 'Tommy Edman' give the same key."""
    label = str(label or "").strip()
    if "," in label:
        last, first = label.split(",", 1)
        label = f"{first} {last}"
    return _fold(label)


def player_key(player):
    if player.first_name or player.last_name:
        return _fold(f"{player.first_name or ''} {player.last_name or ''}")
    return name_key(player.name)


def player_credits(player, team_id, from_year):
    """The club's carried-salary credits (negative lines) for this player.

    Lukas (2026-12-29): a carried-salary credit always travels with the
    player, so a trade moves these to the club that receives him.
    """
    key = player_key(player)
    return [
        entry
        for entry in models.ClubLedgerEntry.objects.filter(
            team_id=team_id,
            book=models.ClubLedgerEntry.PAYROLL,
            year__gte=int(from_year),
            amount__lt=0,
        ).order_by("year", "row_order", "id")
        if is_carried_salary_entry(entry) and name_key(entry.label) == key
    ]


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
    penalties) and lines that posted trades and signings wrote. Cash
    reserves carried into a year after the league year are calculated
    (see ``carry_cash_reserves``).
    """
    entries = models.ClubLedgerEntry.objects.filter(team=team, book=book).order_by(
        "year", "row_order", "id"
    )
    if book == models.ClubLedgerEntry.CASH:
        entries = carry_cash_reserves(entries)
    return _ledger_years(entries)


CARRIED_RESERVES_LABEL = "Carried $ Reserves (Prior Seasons)"


def is_carried_reserves_entry(entry):
    """The cash line that opens a year with what the club had left the year before."""
    return entry.book == models.ClubLedgerEntry.CASH and _fold(entry.label) == _fold(CARRIED_RESERVES_LABEL)


def carry_cash_reserves(entries, league_year=None):
    """One club's cash lines, with each future year's carried reserves calculated.

    A year after the league year opens with what the club has at the end of
    the year before: that year's cash lines, summed. The club books sheet
    stored those as fixed numbers, so a later cash change (a buyout, a
    trade) never reached them. The league year's own carried reserves and
    every earlier year are left as stored. Only the amount in memory
    changes; the stored line is not written. ``entries`` are in year order.
    """
    league_year = int(league_year or models.LeagueSettings.year())
    entries = list(entries)
    totals = {}
    for entry in entries:
        if entry.year > league_year and is_carried_reserves_entry(entry) and entry.year - 1 in totals:
            entry.stored_amount = entry.amount
            entry.amount = totals[entry.year - 1]
        totals[entry.year] = totals.get(entry.year, 0) + entry.amount
    return entries


def cash_book(team, year=None):
    """The club's cash lines for ``year`` (default every year), reserves carried."""
    entries = carry_cash_reserves(
        models.ClubLedgerEntry.objects.filter(team=team, book=models.ClubLedgerEntry.CASH).order_by(
            "year", "row_order", "id"
        )
    )
    if year is None:
        return entries
    return [entry for entry in entries if entry.year == int(year)]


def carried_salary(team, year):
    """This year's carried-salary ledger lines, summed."""
    total = 0
    for entry in models.ClubLedgerEntry.objects.filter(
        team=team, year=int(year), book=models.ClubLedgerEntry.PAYROLL
    ).only("book", "label", "detail", "amount"):
        if is_carried_salary_entry(entry):
            total += entry.amount
    return total


def club_books(team, year=None):
    """Payroll, contract salary, carried salary, and cap space for ``year``.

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
        "carried_salary": carried_salary(team, year),
        "mlb_payroll": payroll,
        "cap_space": None if cap is None else cap - payroll,
    }


STORED = ("mlb_payroll", "contract_salary", "carried_salary", "cap_space")


def _write(obj, fields):
    changed = [name for name, value in fields.items() if getattr(obj, name) != value]
    for name in changed:
        setattr(obj, name, fields[name])
    return changed


def refresh_books(team, year=None):
    """Store this year's calculated payroll, carried salary, and cap space.

    The club's own fields are the league year. Another year writes only its
    ``TeamSeason`` row. A year with no stored cap leaves cap space as it was.
    Only figures that changed are written. The club object passed in is
    updated in place, so a caller can read the fresh figures from it.
    """
    league_year = models.LeagueSettings.year()
    books = club_books(team, year or league_year)
    fields = {name: books[name] for name in STORED if books[name] is not None}

    if books["year"] == league_year and team.pk:
        for name, value in fields.items():
            setattr(team, name, value)
        # Compare with the stored row, not this object, which may be stale.
        stored = models.Team.objects.filter(pk=team.pk).values(*fields).first() or {}
        changed = {name: value for name, value in fields.items() if stored.get(name) != value}
        if changed:
            models.Team.objects.filter(pk=team.pk).update(**changed)

    season = (
        models.Season.objects.filter(year=books["year"]).order_by("-is_current", "-id").first()
    )
    if season is not None and team.pk:
        row = models.TeamSeason.objects.filter(team=team, season=season).first()
        if row is None:
            row = models.TeamSeason(team=team, season=season)
            _write(row, fields)
            row.save()
        elif _write(row, fields):
            row.save()
    return books


def refresh_all(year=None):
    """Recalculate every active club. Returns (team, books) pairs."""
    return [
        (team, refresh_books(team, year))
        for team in models.Team.objects.filter(active=True).order_by("id")
    ]


# Saves to contracts, the ledger, rosters, and the cap recalculate the clubs
# they touch (npl.payroll_signals). A bulk load runs inside
# ``deferred_refresh`` so it recalculates every club once at the end
# instead of once per row.
_state = threading.local()


def refresh_is_deferred():
    return getattr(_state, "depth", 0) > 0


@contextmanager
def deferred_refresh(refresh_at_end=True):
    """Hold per-row recalculation, then recalculate every club once.

    Pass ``refresh_at_end=False`` when the caller runs ``refresh_all`` itself.
    """
    _state.depth = getattr(_state, "depth", 0) + 1
    try:
        yield
    finally:
        _state.depth -= 1
    if _state.depth == 0 and refresh_at_end:
        refresh_all()
