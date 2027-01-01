"""An approved purchase puts the player on the club roster and lowers the cap."""

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.models import Contract, ContractYear, Owner, Player, Season, Team, TeamSeason, Transaction
from npl.tests.books_helpers import seed_books
from npl.transactions.purchases import manifest_executed_purchases
from npl.transactions.service import create_proposal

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
        seed_books(self.team, PAYROLL, CAP)
        self.client.force_login(self.director)

    def _proposal(self):
        return create_proposal(
            user=self.owner_user,
            team=self.team,
            code="purchase_contract",
            assets=[{"asset_type": "player", "player": self.player}],
            contract_terms={"text": "Purchase Chase Petty"},
        )

    def test_the_filing_names_the_cap_hit_and_posts_without_a_director(self):
        proposal = self._proposal()
        self.assertEqual(proposal.status, "executed")
        text = Transaction.objects.get(proposal=proposal).impact_summary
        self.assertIn("removes $812,500 from cap space", text)
        self.assertIn("adds 1 player to the 40-man", text)

        review = self.client.get(f"/transactions/proposals/{proposal.id}/")
        self.assertContains(review, "already on the transaction log")
        self.assertNotContains(review, "Approve")

    def test_filing_the_purchase_puts_him_on_the_kodiaks_and_lowers_the_cap(self):
        self._proposal()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_40man)
        self.assertFalse(self.player.roster_doubleA)
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.player.player_level, "MLB")
        self.assertEqual(self.team.cap_space, CAP - SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL + SALARY)
        # Contract salary is the contracts alone. Petty's is the only one.
        self.assertEqual(self.team.contract_salary, SALARY)
        self.assertEqual(self.team.cash, CASH)

        season_books = TeamSeason.objects.get(team=self.team)
        self.assertEqual(season_books.cap_space, CAP - SALARY)
        self.assertEqual(season_books.mlb_payroll, PAYROLL + SALARY)

        money = self.client.get("/teams/kodiaks/financials/")
        self.assertEqual(money.context["summary"]["years"][0]["cap_space"], 9_187_500)
        self.assertContains(money, "$9,187,500")
        self.assertNotContains(money, "if pending clear")
        page = self.client.get("/teams/kodiaks/")
        sections = {section["key"]: section for section in page.context["roster_sections"]}
        self.assertIn("Chase Petty", [player.name for player in sections["mlb"]["players"]])
        self.assertNotIn("roster_doubleA", sections)
        self.assertEqual(page.context["roster_40_man_count"], 1)

    def test_a_sheet_reload_does_not_drop_an_approved_purchase(self):
        self._proposal()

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
        self._proposal()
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

    def test_a_release_takes_him_off_the_roster_and_the_club_still_owes_his_guaranteed_salary(self):
        self.player.roster_40man = True
        self.player.roster_doubleA = False
        self.player.save()
        seed_books(self.team, PAYROLL, CAP)
        create_proposal(
            user=self.owner_user,
            team=self.team,
            code="release",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertFalse(self.player.roster_40man)
        self.assertIsNone(self.player.team_id)
        # NPL Rules 8.4.1.1: guaranteed salary stays on the releasing club's books.
        self.assertEqual(self.team.cap_space, CAP)


class PurchaseWithNoContractTests(ApprovedPurchaseTests):
    """A minor leaguer with no league-year salary is purchased at the league minimum."""

    MINIMUM = 780_000

    def setUp(self):
        super().setUp()
        Contract.objects.filter(player=self.player).delete()
        Season.objects.filter(year=settings.LEAGUE_YEAR).update(league_min=self.MINIMUM)
        seed_books(self.team, PAYROLL, CAP)

    def _years(self):
        return ContractYear.objects.filter(
            contract__player=self.player, year=settings.LEAGUE_YEAR
        )

    # The inherited tests assume he already has a contract.
    test_the_filing_names_the_cap_hit_and_posts_without_a_director = None
    test_filing_the_purchase_puts_him_on_the_kodiaks_and_lowers_the_cap = None
    test_a_sheet_reload_does_not_drop_an_approved_purchase = None
    test_a_player_missing_from_the_sheet_is_put_back_on_the_club = None
    test_a_release_takes_him_off_the_roster_and_the_club_still_owes_his_guaranteed_salary = None

    def test_the_purchase_writes_a_league_minimum_year_and_charges_it(self):
        proposal = self._proposal()
        text = Transaction.objects.get(proposal=proposal).impact_summary
        self.assertIn("removes $780,000 from cap space", text)

        years = list(self._years())
        self.assertEqual(len(years), 1)
        self.assertEqual(years[0].amount, self.MINIMUM)
        self.assertEqual(years[0].salary_class, "pre_arb_0")
        self.assertEqual(Contract.objects.filter(player=self.player).count(), 1)
        self.assertIn(f"proposal #{proposal.pk}", years[0].contract.notes)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP - self.MINIMUM)

    def test_the_year_goes_on_the_contract_he_already_has(self):
        old = Contract.objects.create(player=self.player, team=self.team, total_years=1)
        ContractYear.objects.create(
            contract=old, year=settings.LEAGUE_YEAR - 1, amount=760_000, salary_class="pre_arb_0"
        )
        self._proposal()
        self.assertEqual(Contract.objects.filter(player=self.player).count(), 1)
        self.assertEqual(self._years().get().contract_id, old.id)

    def test_replay_does_not_write_a_second_year(self):
        self._proposal()
        self.player.roster_40man = False
        self.player.roster_doubleA = True
        self.player.save()
        manifest_executed_purchases()
        manifest_executed_purchases()
        self.assertEqual(self._years().count(), 1)
        self.assertEqual(Contract.objects.filter(player=self.player).count(), 1)

    def test_a_year_entered_by_hand_is_left_alone(self):
        proposal = self._proposal()
        # A director fixes the salary by hand, then the roster drifts and replay runs.
        year = self._years().get()
        year.amount = 1_000_000
        year.save()
        self.player.roster_40man = False
        self.player.save()
        manifest_executed_purchases()
        self.assertEqual(self._years().count(), 1)
        self.assertEqual(self._years().get().amount, 1_000_000)
        self.assertEqual(proposal.status, "executed")

    def test_a_hand_entered_contract_before_replay_is_not_doubled(self):
        """Live case: the purchase posted before the fix, a director then added the contract."""
        proposal = self._proposal()
        Contract.objects.filter(player=self.player).delete()
        by_hand = Contract.objects.create(player=self.player, team=self.team, total_years=1)
        ContractYear.objects.create(
            contract=by_hand, year=settings.LEAGUE_YEAR, amount=self.MINIMUM, salary_class="guaranteed"
        )
        self.player.roster_40man = False
        self.player.save()
        manifest_executed_purchases()
        self.assertEqual(self._years().count(), 1)
        self.assertEqual(Contract.objects.filter(player=self.player).count(), 1)
        self.assertEqual(proposal.status, "executed")


class FirstPurchaseServiceTests(ApprovedPurchaseTests):
    """Lukas: a purchased minor leaguer starts at 0.000 service with 3 options."""

    def setUp(self):
        super().setUp()
        # A farmhand as the sheet loads him: arrival year, no MLS, no option count.
        Player.objects.filter(pk=self.player.pk).update(
            mls_year="2026", mls_time=None, service_time=None, options=None
        )
        self.player.refresh_from_db()

    def test_a_first_purchase_starts_him_at_zero_service_and_three_options(self):
        self._proposal()
        self.player.refresh_from_db()
        self.assertEqual(self.player.service_time, Decimal("0.000"))
        self.assertEqual(self.player.mls_time, "0.000")
        self.assertEqual(self.player.options, 3)

    def test_a_repurchase_keeps_his_service_and_options(self):
        """Rule 8.3.2: options are granted once. An outrighted player keeps what he has."""
        Player.objects.filter(pk=self.player.pk).update(
            mls_time="1.080", service_time=Decimal("1.080"), options=1, option_used=True
        )
        self._proposal()
        self.player.refresh_from_db()
        self.assertEqual(self.player.service_time, Decimal("1.080"))
        self.assertEqual(self.player.mls_time, "1.080")
        self.assertEqual(self.player.options, 1)

    def test_zero_options_left_stays_zero(self):
        Player.objects.filter(pk=self.player.pk).update(
            mls_time="2.010", service_time=Decimal("2.010"), options=0
        )
        self._proposal()
        self.player.refresh_from_db()
        self.assertEqual(self.player.options, 0)
        self.assertEqual(self.player.service_time, Decimal("2.010"))

    def test_replay_fills_in_a_purchase_that_posted_before_the_fix(self):
        proposal = self._proposal()
        Player.objects.filter(pk=self.player.pk).update(
            roster_40man=False, service_time=None, mls_time=None, options=None
        )
        manifest_executed_purchases()
        self.player.refresh_from_db()
        self.assertEqual(self.player.service_time, Decimal("0.000"))
        self.assertEqual(self.player.options, 3)
        self.assertEqual(proposal.status, "executed")
