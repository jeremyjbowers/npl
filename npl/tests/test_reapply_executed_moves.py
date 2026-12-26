"""Reapply posted moves without a roster sheet reload."""

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from io import StringIO

from npl.tests.books_helpers import seed_books
from npl.models import Contract, ContractYear, Owner, Player, Season, Team, TeamSeason
from npl.sheetload import GUARANTEED
from npl.transactions.service import create_proposal

User = get_user_model()

SALARY = 1_100_000
CAP = 8_000_000
PAYROLL = 12_000_000


class ReapplyExecutedMovesTests(TestCase):
    def setUp(self):
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        self.owner_user = User.objects.create_user(email="owner@example.com", password="secret")
        owner = Owner.objects.create(name="Owner", user=self.owner_user)
        self.team = Team.objects.create(
            full_name="Durham Tobacconists",
            short_name="Tobacconists",
            abbreviation="DUR",
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
        )
        self.team.owners.add(owner)
        self.player = Player.objects.create(
            mlb_id="678394",
            name="Casey Legumina",
            team=self.team,
            roster_40man=True,
            service_time=Decimal("0.014"),
        )
        deal = Contract.objects.create(
            player=self.player, team=self.team, total_years=1, total_amount=SALARY
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class=GUARANTEED,
        )
        season = Season.objects.create(
            year=settings.LEAGUE_YEAR, phase=Season.OFFSEASON, is_current=True
        )
        TeamSeason.objects.create(
            team=self.team,
            season=season,
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
        )
        seed_books(self.team, PAYROLL, CAP)

    def test_reapply_fixes_an_executed_non_tender_left_on_the_roster(self):
        proposal = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        self.player.team = self.team
        self.player.roster_40man = True
        self.player.save()
        self.team.cap_space = CAP
        self.team.mlb_payroll = PAYROLL
        self.team.save()

        out = StringIO()
        call_command("reapply_executed_moves", stdout=out)
        self.assertIn("Reapplied 1 executed non-tender", out.getvalue())

        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertEqual(self.team.cap_space, CAP + SALARY)