"""An approved non-tender releases the player and returns his salary to cap space."""

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.models import Contract, ContractYear, Owner, Player, Season, Team, TeamSeason
from npl.sheetload import GUARANTEED
from npl.transactions.impact import impact_lines
from npl.transactions.nontenders import manifest_executed_non_tenders
from npl.transactions.service import create_proposal, execute_proposal

User = get_user_model()

SALARY = 1_100_000
CAP = 8_000_000
PAYROLL = 12_000_000
CASH = 500_000


class ApprovedNonTenderTests(TestCase):
    def setUp(self):
        self.owner_user = User.objects.create_user(email="tobacconists@example.com", password="secret")
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        self.owner = Owner.objects.create(name="Tobacconists Owner", user=self.owner_user)
        self.team = Team.objects.create(
            full_name="Durham Tobacconists",
            short_name="Tobacconists",
            abbreviation="DUR",
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
            cash=CASH,
        )
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="678394",
            name="Casey Legumina",
            first_name="Casey",
            last_name="Legumina",
            team=self.team,
            roster_40man=True,
            roster_status="MLB",
            simple_position="P",
            position="P",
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
            cash=CASH,
        )
        self.client.force_login(self.director)

    def _proposal(self):
        return create_proposal(
            user=self.owner_user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": self.player}],
        )

    def test_the_filing_describes_cap_and_roster_relief_before_it_is_approved(self):
        proposal = self._proposal()
        text = " ".join(
            impact_lines(
                proposal.kind,
                proposal.originating_team,
                [{"asset_type": "player", "player": self.player, "from_team": self.team}],
            )
        )
        self.assertIn("adds $1,100,000 to cap space", text)
        self.assertIn("removes 1 player from the 40-man", text)
        self.assertIn("removes 1 player from the 85-man", text)

    def test_approving_the_non_tender_releases_him_and_raises_cap_space(self):
        proposal = self._proposal()
        posted = self.client.post(
            f"/transactions/proposals/{proposal.id}/",
            {"action": "post"},
            follow=True,
        )
        self.assertContains(
            posted, "He is off the roster, and his salary returned to cap space."
        )

        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP + SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - SALARY)
        self.assertEqual(self.team.contract_salary, PAYROLL - SALARY)

        season_books = TeamSeason.objects.get(team=self.team)
        self.assertEqual(season_books.cap_space, CAP + SALARY)
        self.assertEqual(season_books.mlb_payroll, PAYROLL - SALARY)

        page = self.client.get("/teams/tobacconists/")
        self.assertNotContains(page, "Casey Legumina")

    def test_a_sheet_reload_does_not_put_back_an_approved_non_tender(self):
        proposal = self._proposal()
        execute_proposal(self.director, proposal)

        self.player.team = self.team
        self.player.roster_40man = True
        self.player.roster_status = "MLB"
        self.player.save()
        self.team.cap_space = CAP
        self.team.mlb_payroll = PAYROLL
        self.team.contract_salary = PAYROLL
        self.team.save()

        manifest_executed_non_tenders()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP + SALARY)

        manifest_executed_non_tenders()
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP + SALARY)

    def test_a_release_still_leaves_the_roster_and_the_cap_alone(self):
        proposal = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="release",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        execute_proposal(self.director, proposal)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP)