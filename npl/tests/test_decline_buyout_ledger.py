"""A declined option's buyout is a cash ledger line naming the player and the filing, charged once."""

from decimal import Decimal
from io import StringIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from npl.models import (
    ClubLedgerEntry,
    Contract,
    ContractYear,
    Player,
    Season,
    Team,
    TeamSeason,
    TransactionAsset,
    TransactionProposal,
)
from npl.sheetload import CLUB_OPTION, GUARANTEED
from npl.tests.books_helpers import seed_books
from npl.transactions.declines import apply_decline, record_posted_buyouts, write_decline_books
from npl.transactions.moves import manifest_executed_moves

User = get_user_model()

OPTION = 2_500_000
BUYOUT = 375_000
CASH = 1_000_000
YEAR = settings.LEAGUE_YEAR


class DeclineBuyoutLedgerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="durham@example.com", password="secret")
        self.team = Team.objects.create(
            full_name="Durham Tobacconists",
            short_name="Tobacconists",
            abbreviation="DUR",
            cash=CASH,
        )
        self.season = Season.objects.create(year=YEAR, phase=Season.OFFSEASON, is_current=True)
        TeamSeason.objects.create(team=self.team, season=self.season, cash=CASH)
        self.player = Player.objects.create(
            mlb_id="663000",
            name="Tyler Austin",
            first_name="Tyler",
            last_name="Austin",
            team=self.team,
            roster_40man=True,
            simple_position="IF",
            service_time=Decimal("6.100"),
        )
        self.deal = Contract.objects.create(
            player=self.player,
            team=self.team,
            total_years=2,
            can_buyout=True,
            buyout_amount=BUYOUT,
        )
        ContractYear.objects.create(contract=self.deal, year=YEAR - 1, amount=2_000_000, salary_class=GUARANTEED)
        self.option = ContractYear.objects.create(
            contract=self.deal, year=YEAR, amount=OPTION, salary_class=CLUB_OPTION
        )
        seed_books(self.team, 10_000_000, 2_000_000)
        self.proposal = TransactionProposal.objects.create(
            kind="decline_option",
            status=TransactionProposal.EXECUTED,
            submitted_by=self.user,
            originating_team=self.team,
            executed_at=timezone.now(),
        )
        TransactionAsset.objects.create(
            proposal=self.proposal,
            asset_type="player",
            player=self.player,
            from_team=self.team,
            mlb_id=self.player.mlb_id,
            raw_label=self.player.name,
        )

    def _cash_lines(self):
        return list(ClubLedgerEntry.objects.filter(team=self.team, book=ClubLedgerEntry.CASH))

    def _cash(self):
        self.team.refresh_from_db()
        return self.team.cash, TeamSeason.objects.get(team=self.team).cash

    def test_filing_writes_one_cash_line_and_debits_once(self):
        apply_decline(self.proposal)

        lines = self._cash_lines()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line.year, YEAR)
        self.assertEqual(line.label, "Austin, Tyler")
        self.assertEqual(line.detail, f"Buyout, declined {YEAR} option (proposal #{self.proposal.pk})")
        self.assertEqual(line.amount, -BUYOUT)
        self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))
        self.proposal.refresh_from_db()
        self.assertEqual(
            self.proposal.contract_terms["decline_buyout"], {self.player.pk: [YEAR, BUYOUT, YEAR]}
        )

        apply_decline(self.proposal)
        write_decline_books(self.proposal)
        manifest_executed_moves()
        self.assertEqual(len(self._cash_lines()), 1)
        self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))

    def test_a_sheet_reload_gets_the_line_and_the_debit_back_once(self):
        apply_decline(self.proposal)
        # What initial_load_contracts does: wipe the ledger, cash from the club sheet.
        ClubLedgerEntry.objects.all().delete()
        Team.objects.filter(pk=self.team.pk).update(cash=CASH)
        TeamSeason.objects.filter(team=self.team).update(cash=CASH)

        manifest_executed_moves()
        self.assertEqual(len(self._cash_lines()), 1)
        self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))

        manifest_executed_moves()
        self.assertEqual(len(self._cash_lines()), 1)
        self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))

    def _posted_before_the_fix(self):
        """A decline settled by the old code: year marked, no line, nothing stored."""
        ContractYear.objects.filter(pk=self.option.pk).update(declined=True, decline_settled=True)
        self.player.team = None
        self.player.save()

    def test_record_stores_a_hand_written_line_without_charging_again(self):
        self._posted_before_the_fix()
        for detail in (
            f"Buyout, declined {YEAR} option (proposal #{self.proposal.pk})",
            f"Buyout, declined {YEAR} option (filing {self.proposal.pk})",
        ):
            ClubLedgerEntry.objects.all().delete()
            TransactionProposal.objects.filter(pk=self.proposal.pk).update(contract_terms={})
            ClubLedgerEntry.objects.create(
                team=self.team, year=YEAR, book=ClubLedgerEntry.CASH,
                label="Austin, Tyler", detail=detail, amount=-BUYOUT,
            )
            Team.objects.filter(pk=self.team.pk).update(cash=CASH - BUYOUT)
            TeamSeason.objects.filter(team=self.team).update(cash=CASH - BUYOUT)

            recorded, charged, missing = record_posted_buyouts(charge_missing=True)
            self.assertEqual([(p.pk, a) for p, _pl, a in recorded], [(self.proposal.pk, BUYOUT)])
            self.assertEqual((charged, missing), ([], []))
            self.assertEqual(len(self._cash_lines()), 1)
            self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))

            # A second run finds it stored; a replay adds nothing.
            self.assertEqual(record_posted_buyouts(charge_missing=True), ([], [], []))
            manifest_executed_moves()
            self.assertEqual(len(self._cash_lines()), 1)
            self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))

    def test_record_leaves_an_uncharged_filing_alone_unless_asked(self):
        self._posted_before_the_fix()
        out = StringIO()
        call_command("record_decline_buyouts", stdout=out)
        self.assertIn(f"proposal #{self.proposal.pk} Tobacconists: Tyler Austin, ${BUYOUT:,}", out.getvalue())
        self.assertIn("No line yet", out.getvalue())
        self.assertEqual(self._cash_lines(), [])
        self.assertEqual(self._cash(), (CASH, CASH))
        self.proposal.refresh_from_db()
        self.assertNotIn("decline_buyout", self.proposal.contract_terms or {})

        call_command("record_decline_buyouts", "--charge-missing", stdout=StringIO())
        self.assertEqual(len(self._cash_lines()), 1)
        self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))

        again = StringIO()
        call_command("record_decline_buyouts", "--charge-missing", stdout=again)
        self.assertIn("already stored", again.getvalue())
        self.assertEqual(len(self._cash_lines()), 1)
        self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))

    def test_a_held_buyout_is_never_charged_on_filing_record_or_reload(self):
        TransactionProposal.objects.filter(pk=self.proposal.pk).update(contract_terms={"buyout_hold": True})
        self.proposal.refresh_from_db()
        apply_decline(self.proposal)
        self.option.refresh_from_db()
        self.assertTrue(self.option.declined)
        self.assertEqual(self._cash_lines(), [])
        self.assertEqual(self._cash(), (CASH, CASH))

        self.assertEqual(record_posted_buyouts(charge_missing=True), ([], [], []))
        # A reload brings his option year back undeclined; the replay must not charge.
        ContractYear.objects.filter(pk=self.option.pk).update(declined=False, decline_settled=False)
        self.player.team = self.team
        self.player.save()
        manifest_executed_moves()
        self.assertEqual(self._cash_lines(), [])
        self.assertEqual(self._cash(), (CASH, CASH))

        # Lifting the hold lets --charge-missing charge it once.
        TransactionProposal.objects.filter(pk=self.proposal.pk).update(contract_terms={})
        call_command("record_decline_buyouts", "--charge-missing", stdout=StringIO())
        call_command("record_decline_buyouts", "--charge-missing", stdout=StringIO())
        self.assertEqual(len(self._cash_lines()), 1)
        self.assertEqual(self._cash(), (CASH - BUYOUT, CASH - BUYOUT))
