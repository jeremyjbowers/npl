"""An approved purchase puts the player on the club roster and lowers the cap."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.models import Contract, ContractYear, Owner, Player, Season, Team, TeamSeason
from npl.transactions.impact import impact_lines
from npl.transactions.purchases import manifest_executed_purchases
from npl.transactions.service import create_proposal, execute_proposal

User = get_user_model()

SALARY = 812_500
CAP = 10_000_000
PAYROLL = 4_000_000
CASH = 2_000_000


class ApprovedPurchaseTests(TestCase):
    def setUp(self):
        self.owner_user = User.objects.create_user(email="kodiaks@example.com", password="secret")
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        self.owner = Owner.objects.create(name="Kodiaks Owner", user=self.owner_user)
        self.team = Team.objects.create(
            full_name="Chicago Kodiaks",
            short_name="Kodiaks",
            abbreviation="KOD",
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
            cash=CASH,
        )
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="695534",
            name="Chase Petty",
            first_name="Chase",
            last_name="Petty",
            team=self.team,
            roster_40man=False,
            roster_doubleA=True,
            simple_position="P",
            position="P",
        )
        deal = Contract.objects.create(
            player=self.player, team=self.team, total_years=1, total_amount=SALARY
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class="guaranteed",
        )
        season = Season.objects.create(
            year=settings.LEAGUE_YEAR, phase=Season.REGULAR, is_current=True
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
            code="purchase_contract",
            assets=[{"asset_type": "player", "player": self.player}],
            contract_terms={"text": "Purchase Chase Petty"},
        )

    def test_the_filing_names_the_cap_hit_before_it_is_approved(self):
        proposal = self._proposal()
        text = " ".join(impact_lines(
            proposal.kind,
            proposal.originating_team,
            [
                {
                    "asset_type": "player",
                    "player": self.player,
                    "from_team": self.team,
                }
            ],
        ))
        self.assertIn("removes $812,500 from cap space", text)
        self.assertIn("adds 1 player to the 40-man", text)

        page = self.client.get("/teams/kodiaks/")
        self.assertContains(page, "(if pending clear $9,187,500)")
        self.assertContains(page, "Cap $10,000,000")
        sections = {section["key"]: section for section in page.context["roster_sections"]}
        self.assertNotIn("mlb", sections)
        self.assertIn("Chase Petty", [player.name for player in sections["roster_doubleA"]["players"]])

    def test_approving_the_purchase_puts_him_on_the_kodiaks_and_lowers_the_cap(self):
        proposal = self._proposal()
        posted = self.client.post(
            f"/transactions/proposals/{proposal.id}/",
            {"action": "post"},
            follow=True,
        )
        self.assertContains(posted, "He is on the roster, and his salary came off the cap.")

        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_40man)
        self.assertFalse(self.player.roster_doubleA)
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.player.player_level, "MLB")
        self.assertEqual(self.team.cap_space, CAP - SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL + SALARY)
        self.assertEqual(self.team.contract_salary, PAYROLL + SALARY)
        self.assertEqual(self.team.cash, CASH)

        season_books = TeamSeason.objects.get(team=self.team)
        self.assertEqual(season_books.cap_space, CAP - SALARY)
        self.assertEqual(season_books.mlb_payroll, PAYROLL + SALARY)

        page = self.client.get("/teams/kodiaks/")
        self.assertContains(page, "Cap $9,187,500")
        self.assertNotContains(page, "if pending clear")
        sections = {section["key"]: section for section in page.context["roster_sections"]}
        self.assertIn("Chase Petty", [player.name for player in sections["mlb"]["players"]])
        self.assertNotIn("roster_doubleA", sections)
        self.assertEqual(page.context["roster_40_man_count"], 1)

    def test_a_sheet_reload_does_not_drop_an_approved_purchase(self):
        proposal = self._proposal()
        execute_proposal(self.director, proposal)

        # The roster sheet still has him at Double-A, with the old cap.
        self.player.roster_40man = False
        self.player.roster_doubleA = True
        self.player.roster_status = "MINORS"
        self.player.save()
        self.team.cap_space = CAP
        self.team.mlb_payroll = PAYROLL
        self.team.contract_salary = PAYROLL
        self.team.cash = CASH
        self.team.save()

        manifest_executed_purchases()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_40man)
        self.assertFalse(self.player.roster_doubleA)
        self.assertEqual(self.team.cap_space, CAP - SALARY)

        manifest_executed_purchases()
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP - SALARY)
        self.assertEqual(self.team.cash, CASH)

    def test_a_player_missing_from_the_sheet_is_put_back_on_the_club(self):
        proposal = self._proposal()
        execute_proposal(self.director, proposal)
        self.player.team = None
        self.player.roster_40man = False
        self.player.roster_doubleA = False
        self.player.save()
        self.team.cap_space = CAP
        self.team.mlb_payroll = PAYROLL
        self.team.contract_salary = PAYROLL
        self.team.save()

        manifest_executed_purchases()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP - SALARY)

        page = self.client.get("/teams/kodiaks/")
        sections = {section["key"]: section for section in page.context["roster_sections"]}
        self.assertIn("Chase Petty", [player.name for player in sections["mlb"]["players"]])

    def test_option_to_minors_still_leaves_the_roster_alone_on_post(self):
        self.player.roster_40man = True
        self.player.roster_doubleA = False
        self.player.save()
        proposal = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="option_minors",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        execute_proposal(self.director, proposal)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.team.cap_space, CAP)
