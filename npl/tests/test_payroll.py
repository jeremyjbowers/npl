"""Payroll and cap space come from the site's own tables, not the books sheet."""

from io import StringIO

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from npl.models import ClubLedgerEntry, Contract, ContractYear, Player, SalaryCap, Season, Team, TeamSeason
from npl.payroll import club_books, refresh_books

YEAR = settings.LEAGUE_YEAR


class PayrollTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(
            full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR",
            cap_space=22_029_502, mlb_payroll=1, contract_salary=1,
        )
        self.season = Season.objects.create(year=YEAR, is_current=True)

    def _deal(self, mlb_id, amount, year=YEAR, declined=False, **flags):
        flags.setdefault("roster_40man", True)
        player = Player.objects.create(mlb_id=mlb_id, name=f"Player {mlb_id}", team=self.team, **flags)
        contract = Contract.objects.create(player=player, team=self.team, total_years=1, total_amount=amount)
        ContractYear.objects.create(contract=contract, year=year, amount=amount, declined=declined)
        return player

    def test_payroll_is_counted_contracts_plus_ledger_payroll_lines(self):
        self._deal("1", 10_000_000)
        self._deal("2", 2_000_000, roster_foreign=True, roster_40man=False)
        self._deal("3", 5_000_000, declined=True)
        self._deal("4", 900_000, roster_doubleA=True, roster_40man=False)
        self._deal("5", 700_000, roster_nonroster=True, roster_40man=False)
        self._deal("6", 800_000, roster_tripleA_option=True)
        self._deal("7", 3_000_000, year=YEAR + 1)
        gone = self._deal("8", 4_000_000)
        gone.team = None
        gone.save()
        ClubLedgerEntry.objects.create(team=self.team, year=YEAR, book="payroll", label="Carried", amount=1_500_000)
        ClubLedgerEntry.objects.create(team=self.team, year=YEAR, book="cash", label="IFA", amount=9_000_000)
        ClubLedgerEntry.objects.create(team=self.team, year=YEAR + 1, book="payroll", label="Later", amount=7)

        books = club_books(self.team)
        self.assertEqual(books["contract_salary"], 10_000_000 + 2_000_000 + 800_000)
        self.assertEqual(books["mlb_payroll"], 12_800_000 + 1_500_000)
        self.assertEqual(books["cap_space"], SalaryCap.amount_for(YEAR) - 14_300_000)

    def test_refresh_stores_the_figures_on_the_club_and_its_season(self):
        self._deal("1", 10_000_000)
        refresh_books(self.team)
        self.team.refresh_from_db()
        row = TeamSeason.objects.get(team=self.team, season=self.season)
        expected = SalaryCap.amount_for(YEAR) - 10_000_000
        for obj in (self.team, row):
            self.assertEqual(obj.mlb_payroll, 10_000_000)
            self.assertEqual(obj.contract_salary, 10_000_000)
            self.assertEqual(obj.cap_space, expected)

    def test_a_year_with_no_stored_cap_leaves_cap_space_alone(self):
        later = Season.objects.create(year=YEAR + 5)
        row = TeamSeason.objects.create(team=self.team, season=later, cap_space=123)
        books = refresh_books(self.team, YEAR + 5)
        self.assertIsNone(books["cap_space"])
        row.refresh_from_db()
        self.assertEqual(row.cap_space, 123)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, 22_029_502)

    def test_the_command_previews_then_saves(self):
        self._deal("1", 10_000_000)
        out = StringIO()
        call_command("recalculate_cap_space", "--dry-run", stdout=out)
        self.assertIn("stored: $22,029,502", out.getvalue())
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, 22_029_502)
        call_command("recalculate_cap_space", stdout=StringIO())
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, SalaryCap.amount_for(YEAR) - 10_000_000)
