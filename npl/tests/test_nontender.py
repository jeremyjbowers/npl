"""An approved non-tender releases the player and returns his salary to cap space."""

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.models import ClubLedgerEntry, Contract, ContractYear, Owner, Player, Season, Team, TeamSeason, Transaction
from npl.tests.books_helpers import seed_books
from npl.sheetload import GUARANTEED, PRE_ARB_0
from npl.transactions.nontenders import manifest_executed_non_tenders
from npl.transactions.service import create_proposal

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
        seed_books(self.team, PAYROLL, CAP)
        self.client.force_login(self.director)

    def _proposal(self):
        return create_proposal(
            user=self.owner_user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": self.player}],
        )

    def test_the_filing_describes_cap_and_roster_relief_and_posts(self):
        proposal = self._proposal()
        self.assertEqual(proposal.status, "executed")
        text = Transaction.objects.get(proposal=proposal).impact_summary
        self.assertIn("adds $1,100,000 to cap space", text)
        self.assertIn("removes 1 player from the 40-man", text)
        self.assertIn("removes 1 player from the 85-man", text)

    def test_filing_the_non_tender_releases_him_and_raises_cap_space(self):
        proposal = self._proposal()
        review = self.client.get(f"/transactions/proposals/{proposal.id}/")
        self.assertContains(review, "already on the transaction log")
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP + SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - SALARY)
        # Contract salary is the contracts alone. Legumina was the only one.
        self.assertEqual(self.team.contract_salary, 0)

        season_books = TeamSeason.objects.get(team=self.team)
        self.assertEqual(season_books.cap_space, CAP + SALARY)
        self.assertEqual(season_books.mlb_payroll, PAYROLL - SALARY)

        page = self.client.get("/teams/tobacconists/")
        self.assertNotContains(page, "Casey Legumina")

    def test_a_sheet_reload_does_not_put_back_an_approved_non_tender(self):
        self._proposal()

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

    def test_a_renewed_foreign_player_can_still_be_nontendered(self):
        """Jon Duplantier sits on the foreign list with next year's raise already written.

        That renewal takes him off the 40-man. The filing still has to list
        him, and posting still clears the roster and returns the salary.
        """
        from npl.forms import NonTenderForm

        renewed = 798_000
        duplantier = Player.objects.create(
            mlb_id="641541",
            name="Jon Duplantier",
            first_name="Jon",
            last_name="Duplantier",
            team=self.team,
            roster_40man=False,
            roster_foreign=True,
            roster_status="FOREIGN",
            simple_position="P",
            position="RHP",
            service_time=Decimal("0.063"),
        )
        deal = Contract.objects.create(
            player=duplantier, team=self.team, total_years=1, total_amount=renewed
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR - 1,
            amount=760_000,
            salary_class=PRE_ARB_0,
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=renewed,
            salary_class=PRE_ARB_0,
        )
        minor = Player.objects.create(
            mlb_id="641542",
            name="Farm Arm",
            first_name="Farm",
            last_name="Arm",
            team=self.team,
            roster_doubleA=True,
        )
        seed_books(self.team, PAYROLL, CAP)

        self.client.force_login(self.owner_user)
        form = NonTenderForm(user=self.owner_user)
        ids = set(form.fields["player"].queryset.values_list("mlb_id", flat=True))
        self.assertIn(duplantier.mlb_id, ids)
        self.assertNotIn(minor.mlb_id, ids)

        page = self.client.get("/transactions/form/step2/?type=non_tender")
        self.assertContains(page, "Jon Duplantier")
        self.assertContains(page, "foreign list")
        self.assertNotContains(page, "Farm Arm")

        posted = self.client.post(
            "/transactions/form/step2/?type=non_tender",
            {"team": str(self.team.id), "player": duplantier.mlb_id, "notes": ""},
        )
        self.assertEqual(posted.status_code, 302, posted.content[:800])

        duplantier.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(duplantier.team_id)
        self.assertFalse(duplantier.roster_foreign)
        self.assertFalse(duplantier.roster_40man)
        self.assertEqual(self.team.cap_space, CAP + renewed)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - renewed)
        self.assertEqual(self.team.contract_salary, SALARY)
        season_books = TeamSeason.objects.get(team=self.team)
        self.assertEqual(season_books.cap_space, CAP + renewed)

        log = Transaction.objects.get(player=duplantier)
        self.assertIn(f"adds ${renewed:,} to cap space", log.impact_summary)

    def test_a_release_of_his_one_year_tender_owes_termination_pay(self):
        # He is under six years with only the league year written: that salary
        # is his tender, so a release owes 30/187 of it (NPL Rules 8.4.2.1).
        create_proposal(
            user=self.owner_user,
            team=self.team,
            code="release",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        owed = round(SALARY * 30 / 187)
        self.assertEqual(self.team.cap_space, CAP + SALARY - owed)
        self.assertTrue(
            ClubLedgerEntry.objects.filter(team=self.team, detail__startswith="Released: termination pay").exists()
        )