"""Seed a club's books so the calculated payroll and cap space start at given figures.

Payroll and cap space are worked out from contracts, the ledger, and the
season's ``SalaryCap`` row (``npl.payroll``). A test that starts a club at a
round payroll and cap space sets (or resets) the cap row to their sum and adds one
ledger payroll line for whatever the club's contracts do not already cover.
"""

from django.conf import settings

from npl.models import ClubLedgerEntry, SalaryCap
from npl.payroll import club_books, refresh_books


def seed_books(team, payroll, cap_space, year=None):
    year = int(year or settings.LEAGUE_YEAR)
    SalaryCap.objects.update_or_create(season=year, defaults={"amount": payroll + cap_space})
    ClubLedgerEntry.objects.filter(team=team, year=year, label="Opening payroll").delete()
    gap = payroll - club_books(team, year)["mlb_payroll"]
    if gap:
        ClubLedgerEntry.objects.create(
            team=team, year=year, book=ClubLedgerEntry.PAYROLL, label="Opening payroll", amount=gap
        )
    refresh_books(team, year)
    team.refresh_from_db()
