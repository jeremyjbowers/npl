"""Staff amnesty a new owner's player: he leaves and his contract is voided."""

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl import models
from npl.api_tokens import generate_token
from npl.mcp_app import filings, staff
from npl.mcp_app.context import reset_current_token, set_current_token
from npl.payroll import club_books
from npl.sheetload import GUARANTEED
from npl.tests.books_helpers import seed_books
from npl.transactions.moves import manifest_executed_moves

User = get_user_model()

YEAR = settings.LEAGUE_YEAR
SALARY = 27_272_727
CAP = 5_000_000
PAYROLL = 150_000_000
PAST = 13_000_000


class StaffAmnestyTests(TestCase):
    def setUp(self):
        self.owner_user = User.objects.create_user(email="outkasts@example.com", password="secret")
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        owner = models.Owner.objects.create(name="New Owner", user=self.owner_user)
        self.team = models.Team.objects.create(
            full_name="Atlanta Outkasts", short_name="Outkasts", abbreviation="ATL", cash=1_000_000
        )
        self.team.owners.add(owner)
        self.player = models.Player.objects.create(
            mlb_id="607208",
            name="Trea Turner",
            team=self.team,
            roster_40man=True,
            roster_status="MLB",
            service_time=Decimal("9.159"),
        )
        deal = models.Contract.objects.create(
            player=self.player, team=self.team, total_years=3, total_amount=SALARY * 3
        )
        models.ContractYear.objects.create(
            contract=deal, year=YEAR - 1, amount=PAST, salary_class=GUARANTEED
        )
        for offset in range(3):
            models.ContractYear.objects.create(
                contract=deal, year=YEAR + offset, amount=SALARY, salary_class=GUARANTEED
            )
        models.Season.objects.create(year=YEAR, phase=models.Season.OFFSEASON, is_current=True)
        seed_books(self.team, PAYROLL, CAP)
        self.staff_write, _ = generate_token(self.director, "staff", "read_write")
        self.staff_read, _ = generate_token(self.director, "staff-read", "read")
        self.owner_write, _ = generate_token(self.owner_user, "owner", "read_write")

    def _call(self, token, fn, *args, **kwargs):
        reset = set_current_token(token)
        try:
            return fn(*args, **kwargs)
        finally:
            reset_current_token(reset)

    def test_a_club_owner_cannot_amnesty(self):
        result = self._call(self.owner_write, staff.amnesty_player, "607208", dry_run=False)
        self.assertIn("staff", result["error"])
        filed = self._call(
            self.owner_write,
            filings.create_transaction_proposal,
            code="contract_amnesty",
            player="607208",
        )
        self.assertIn("cannot file", filed["error"])
        self.assertFalse(models.TransactionProposal.objects.exists())
        codes = {kind["code"] for kind in filings.list_transaction_kinds()["kinds"]}
        self.assertNotIn("contract_amnesty", codes)

    def test_a_read_only_staff_key_can_preview_but_not_post(self):
        preview = self._call(self.staff_read, staff.amnesty_player, "607208")
        self.assertTrue(preview["dry_run"], preview)
        self.assertEqual(preview["team"], "ATL")
        self.assertEqual(len(preview["contract_voided"]), 3)
        self.assertEqual(preview["league_year_salary_cleared"], SALARY)
        self.assertEqual(preview["cap_space_after"], CAP + SALARY)
        self.assertFalse(models.TransactionProposal.objects.exists())
        self.player.refresh_from_db()
        self.assertEqual(self.player.team_id, self.team.id)

        refused = self._call(self.staff_read, staff.amnesty_player, "607208", dry_run=False)
        self.assertIn("read-only", refused["error"])

    def test_posting_frees_the_player_and_voids_the_league_year_on(self):
        result = self._call(
            self.staff_write, staff.amnesty_player, "607208", team="ATL", dry_run=False
        )
        self.assertEqual(result["proposal"]["status"], "executed", result)
        self.assertEqual(result["cap_space_after"], CAP + SALARY)

        self.player.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        self.assertFalse(
            models.ContractYear.objects.filter(contract__player=self.player, year__gte=YEAR).exists()
        )
        # The season already played stays on the contract.
        kept = models.ContractYear.objects.get(contract__player=self.player)
        self.assertEqual((kept.year, kept.amount), (YEAR - 1, PAST))
        self.assertNotIn(str(YEAR - 1), proposal_notes := models.TransactionProposal.objects.get().notes)
        self.assertIn(f"{YEAR + 2} ${SALARY:,}", proposal_notes)
        for offset in range(3):
            books = club_books(self.team, YEAR + offset)
            self.assertEqual(books["contract_salary"], 0)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP + SALARY)
        self.assertEqual(self.team.cash, 1_000_000)

        proposal = models.TransactionProposal.objects.get()
        self.assertEqual(proposal.kind, "contract_amnesty")
        self.assertIn(f"{YEAR} ${SALARY:,}", proposal.notes)
        self.assertTrue(models.Transaction.objects.filter(proposal=proposal).exists())

    def test_a_sheet_reload_does_not_bring_the_contract_back(self):
        self._call(self.staff_write, staff.amnesty_player, "607208", dry_run=False)
        # A reload rebuilds him onto the club from the club tab.
        self.player.team = self.team
        self.player.roster_40man = True
        self.player.save()
        deal = models.Contract.objects.create(player=self.player, team=self.team)
        models.ContractYear.objects.create(contract=deal, year=YEAR, amount=SALARY)

        manifest_executed_moves()
        self.player.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(
            models.ContractYear.objects.filter(contract__player=self.player, year__gte=YEAR).exists()
        )
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP + SALARY)

        # A second replay changes nothing.
        manifest_executed_moves()
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP + SALARY)

    def test_a_player_on_another_club_is_refused(self):
        other = models.Team.objects.create(full_name="Calling", short_name="Calling", abbreviation="CALLING")
        result = self._call(
            self.staff_write, staff.amnesty_player, "607208", team="CALLING", dry_run=False
        )
        self.assertIn("not on Calling", result["error"])
        self.assertFalse(models.TransactionProposal.objects.exists())
        self.assertTrue(other.pk)
