"""The log check names a committed purchase the roster and the cap do not show."""

import datetime
from io import StringIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from npl.tests.books_helpers import seed_books
from npl.models import (
    Contract,
    ContractYear,
    Owner,
    Player,
    Season,
    Team,
    TeamSeason,
    Transaction,
    TransactionType,
)
from npl.transactions.service import create_proposal

User = get_user_model()

SALARY = 812_500
CAP = 10_000_000
PAYROLL = 4_000_000
CASH = 2_000_000
WHEN = datetime.date(2026, 12, 6)


class CommittedPurchaseCheckTests(TestCase):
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
        self.other = Team.objects.create(full_name="Denver Bears", short_name="Bears", abbreviation="DEN")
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

    def _approve(self, when=WHEN):
        proposal = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="purchase_contract",
            assets=[{"asset_type": "player", "player": self.player}],
            contract_terms={"text": "Purchase Chase Petty"},
            effective_date=when,
        )
        return proposal

    def _sheet_reverts_the_purchase(self):
        """The roster sheet still has the old row. Cap space is the old figure."""
        self.player.roster_40man = False
        self.player.roster_doubleA = True
        self.player.roster_status = "MINORS"
        self.player.team = self.team
        self.player.save()
        self.team.cap_space = CAP
        self.team.mlb_payroll = PAYROLL
        self.team.contract_salary = PAYROLL
        self.team.cash = CASH
        self.team.save()
        books = TeamSeason.objects.get(team=self.team)
        books.cap_space = CAP
        books.mlb_payroll = PAYROLL
        books.contract_salary = PAYROLL
        books.cash = CASH
        books.save()

    def _run(self, *args):
        out = StringIO()
        call_command("check_committed_transactions", *args, stdout=out)
        return out.getvalue()

    def test_an_unapplied_purchase_names_chase_petty_and_changes_nothing(self):
        self._approve()
        self._sheet_reverts_the_purchase()

        text = self._run()

        self.assertIn("Chase Petty", text)
        self.assertIn("Not on the Kodiaks 40-man (still at Double-A).", text)
        self.assertIn("Cap space was not lowered by $812,500.", text)
        self.assertIn("2027 transaction log, 2026-10-01 through 2027-12-31", text)
        self.assertIn("Dry run: nothing was changed.", text)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertFalse(self.player.roster_40man)
        self.assertTrue(self.player.roster_doubleA)
        self.assertEqual(self.team.cap_space, CAP)
        self.assertEqual(TeamSeason.objects.get(team=self.team).cap_space, CAP)

    def test_a_purchase_already_on_the_roster_and_the_cap_is_not_listed(self):
        self._approve()

        text = self._run()

        self.assertNotIn("Chase Petty", text)
        self.assertIn("Every committed purchase is on the club 40-man", text)
        self.assertIn("Dry run: nothing was changed.", text)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP - SALARY)

    def test_repair_uses_the_approval_path_and_is_off_by_default(self):
        self._approve()
        self._sheet_reverts_the_purchase()

        text = self._run("--repair")

        self.assertIn("Chase Petty", text)
        self.assertIn("Reapplied 1 approved purchase.", text)
        self.assertNotIn("Dry run", text)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        books = TeamSeason.objects.get(team=self.team)
        self.assertTrue(self.player.roster_40man)
        self.assertFalse(self.player.roster_doubleA)
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.team.cap_space, CAP - SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL + SALARY)
        self.assertEqual(self.team.cash, CASH)
        self.assertEqual(books.cap_space, CAP - SALARY)
        self.assertIn("After the repair, every committed purchase is on the club 40-man and the cap.", text)

    def test_a_cap_mismatch_is_named_while_he_is_on_the_40_man(self):
        self._approve()
        self.team.cap_space = CAP
        self.team.save(update_fields=["cap_space"])

        text = self._run()

        self.assertIn("Chase Petty", text)
        self.assertIn("Cap space is $10,000,000 on the club and $9,187,500 on the 2027 season.", text)
        self.assertNotIn("Not on the Kodiaks 40-man", text)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP)

    def test_a_player_on_the_wrong_club_is_listed(self):
        self._approve()
        self.player.team = self.other
        self.player.roster_40man = False
        self.player.roster_doubleA = True
        self.player.save()

        text = self._run()

        self.assertIn("Chase Petty", text)
        self.assertIn("On the Bears roster, not the Kodiaks.", text)
        self.player.refresh_from_db()
        self.assertEqual(self.player.team_id, self.other.id)

    def test_a_later_release_replaces_the_purchase(self):
        self._approve()
        self._sheet_reverts_the_purchase()
        release = TransactionType.objects.get(code="release")
        Transaction.objects.create(
            date=datetime.date(2026, 12, 20),
            team=self.team,
            transaction_type=release,
            raw_player="Petty, Chase",
            raw_transaction_type="Release",
        )

        text = self._run()

        self.assertNotIn("Chase Petty", text)
        self.assertNotIn("Not on the Kodiaks 40-man", text)
        self.assertIn("2 rows, 1 committed purchase.", text)
        self.assertIn(
            "1 committed purchase was followed by a later move, so that purchase is not the current roster effect.",
            text,
        )

    def test_a_release_on_its_own_is_not_a_purchase(self):
        self.player.roster_40man = True
        self.player.roster_doubleA = False
        self.player.save()
        release = TransactionType.objects.get(code="release")
        Transaction.objects.create(
            date=datetime.date(2027, 1, 4),
            player=self.player,
            team=self.team,
            transaction_type=release,
            raw_player="Only Release",
            raw_transaction_type="Release",
        )

        text = self._run()

        self.assertNotIn("Only Release", text)
        self.assertNotIn("Chase Petty", text)
        self.assertIn("No committed purchases in this log.", text)

    def test_the_log_opens_the_previous_october(self):
        proposal = self._approve(when=datetime.date(2026, 9, 30))
        self._sheet_reverts_the_purchase()

        before = self._run()
        self.assertNotIn("Chase Petty", before)

        Transaction.objects.filter(proposal=proposal).update(date=datetime.date(2026, 10, 1))
        after = self._run()
        self.assertIn("Chase Petty", after)
        self.assertIn("Cap space was not lowered by $812,500.", after)

    def test_a_sheet_row_without_an_approval_is_listed_and_repair_leaves_it(self):
        kind = TransactionType.objects.get(code="purchase_contract")
        Transaction.objects.create(
            date=datetime.date(2027, 1, 8),
            team=self.team,
            raw_player="Petty, Chase",
            raw_team="Kodiaks",
            raw_transaction_type="Contract: Purchased",
            transaction_type=kind,
            is_archive_transaction=True,
        )

        text = self._run("--repair")

        self.assertIn("Chase Petty", text)
        self.assertIn("Not on the Kodiaks 40-man (still at Double-A).", text)
        self.assertIn("Reapplied 0 approved purchases.", text)
        self.assertIn("Left 1 listed row unchanged.", text)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP)

    def test_a_missing_salary_is_a_cap_effect(self):
        self._approve()
        self._sheet_reverts_the_purchase()
        ContractYear.objects.all().delete()

        text = self._run()

        self.assertIn("Chase Petty", text)
        self.assertIn("No 2027 salary is stored, so cap space was not lowered.", text)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP)
