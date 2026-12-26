"""Declining a club option drops the salary and, when nothing later is guaranteed, the roster spot."""

from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from npl.models import Contract, ContractYear, JobRun, Owner, Player, ScheduledJob, Season, Team, TeamSeason, Transaction, TransactionAsset, TransactionProposal
from npl.scheduler import run_due_jobs
from npl.tests.books_helpers import seed_books
from npl.sheetload import CLUB_OPTION, GUARANTEED
from npl.transactions.pending import _current_salary
from npl.transactions.service import create_proposal

User = get_user_model()

OPTION = 1_201_600
BUYOUT = 180_200
LATER = 5_500_000
CAP = 2_000_000
PAYROLL = 10_000_000
CASH = 750_000


class DeclineOptionRosterTests(TestCase):
    def setUp(self):
        self.owner_user = User.objects.create_user(email="bosses@example.com", password="secret")
        self.owner = Owner.objects.create(name="Bosses Owner", user=self.owner_user)
        self.team = Team.objects.create(
            full_name="Boston Bosses",
            short_name="Bosses",
            abbreviation="BOS",
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
            cash=CASH,
        )
        self.team.owners.add(self.owner)
        self.season = Season.objects.create(
            year=settings.LEAGUE_YEAR, phase=Season.OFFSEASON, is_current=True
        )
        TeamSeason.objects.create(
            team=self.team,
            season=self.season,
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
            cash=CASH,
        )
        self.client.force_login(self.owner_user)

    def _foreign(self, mlb_id, name):
        first, last = name.split()
        return Player.objects.create(
            mlb_id=mlb_id,
            name=name,
            first_name=first,
            last_name=last,
            team=self.team,
            roster_40man=False,
            roster_foreign=True,
            roster_status="FOREIGN",
            simple_position="P",
            position="RHP",
            service_time=Decimal("6.124"),
        )

    def test_a_foreign_list_club_option_comes_off_the_roster_and_stops_counting(self):
        paddack = self._foreign("663978", "Chris Paddack")
        deal = Contract.objects.create(
            player=paddack,
            team=self.team,
            total_years=2,
            total_amount=2_162_900,
            can_buyout=True,
            buyout_amount=BUYOUT,
            buyout=str(BUYOUT),
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR - 1,
            amount=961_300,
            salary_class=GUARANTEED,
        )
        option = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=OPTION,
            salary_class=CLUB_OPTION,
        )
        seed_books(self.team, PAYROLL, CAP)

        posted = self.client.post(
            "/transactions/form/step2/?type=decline_option",
            {"team": str(self.team.id), "player": paddack.mlb_id, "notes": ""},
            follow=True,
        )
        self.assertEqual(posted.status_code, 200, posted.content[:800])
        self.assertContains(posted, "The option year is marked declined.")
        self.assertContains(posted, "He is off the roster.")

        proposal = TransactionProposal.objects.get(assets__player=paddack)
        self.assertEqual(proposal.kind, "decline_option")
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        option.refresh_from_db()
        deal.refresh_from_db()
        paddack.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(option.declined)
        self.assertTrue(option.decline_settled)
        self.assertEqual(option.amount, OPTION)
        self.assertEqual(option.salary_class, CLUB_OPTION)
        self.assertEqual(deal.buyout_amount, BUYOUT)
        self.assertIsNone(paddack.team_id)
        self.assertFalse(paddack.roster_foreign)
        self.assertFalse(paddack.roster_40man)
        self.assertEqual(_current_salary(paddack, self.team), 0)
        self.assertEqual(self.team.cap_space, CAP + OPTION)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - OPTION)
        self.assertEqual(self.team.contract_salary, 0)
        self.assertEqual(self.team.cash, CASH - BUYOUT)
        books = TeamSeason.objects.get(team=self.team)
        self.assertEqual(books.cap_space, CAP + OPTION)
        self.assertEqual(books.cash, CASH - BUYOUT)

        log = Transaction.objects.get(proposal=proposal)
        self.assertEqual(log.raw_transaction_type, "Decline Option")
        self.assertIn(f"adds ${OPTION:,} to cap space", log.impact_summary)
        self.assertIn("takes him off the roster", log.impact_summary)
        self.assertNotIn("40-man", log.impact_summary)
        self.assertNotIn("non-tender", log.impact_summary.lower())
        self.assertIn(f"removes ${BUYOUT:,} from cash", log.impact_summary)

        page = self.client.get("/teams/bosses/")
        self.assertNotContains(page, "Chris Paddack")
        self.assertNotContains(page, f"{OPTION:,}")

    def test_a_later_guaranteed_year_keeps_him_on_the_roster(self):
        arm = self._foreign("663979", "Later Guarantee")
        deal = Contract.objects.create(
            player=arm,
            team=self.team,
            total_years=2,
            total_amount=OPTION + LATER,
            can_buyout=True,
            buyout_amount=BUYOUT,
        )
        option = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=OPTION,
            salary_class=CLUB_OPTION,
        )
        later = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR + 1,
            amount=LATER,
            salary_class=GUARANTEED,
        )
        seed_books(self.team, PAYROLL, CAP)

        proposal = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="decline_option",
            assets=[{"asset_type": "player", "player": arm}],
        )
        self.assertEqual(proposal.kind, "decline_option")
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        option.refresh_from_db()
        later.refresh_from_db()
        deal.refresh_from_db()
        arm.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(option.declined)
        self.assertEqual(option.amount, OPTION)
        self.assertEqual(option.salary_class, CLUB_OPTION)
        self.assertFalse(later.declined)
        self.assertFalse(later.decline_settled)
        self.assertEqual(later.amount, LATER)
        self.assertEqual(later.salary_class, GUARANTEED)
        self.assertEqual(deal.buyout_amount, BUYOUT)
        self.assertEqual(arm.team_id, self.team.id)
        self.assertTrue(arm.roster_foreign)
        self.assertFalse(arm.roster_40man)
        self.assertEqual(arm.roster_status, "FOREIGN")
        self.assertEqual(_current_salary(arm, self.team), 0)
        self.assertEqual(self.team.cap_space, CAP + OPTION)
        self.assertEqual(self.team.cash, CASH - BUYOUT)

        log = Transaction.objects.get(proposal=proposal)
        self.assertIn("later guaranteed year keeps him on the roster", log.impact_summary)
        self.assertIn(f"adds ${OPTION:,} to cap space", log.impact_summary)
        self.assertNotIn("takes him off the roster", log.impact_summary)

        page = self.client.get("/teams/bosses/")
        self.assertContains(page, "Later Guarantee")
        self.assertContains(page, f"{LATER:,}")
        self.assertContains(page, 'title="Declined"')
        self.assertNotContains(page, f"{OPTION:,}")

    def test_heal_settles_an_already_declined_year_without_a_second_filing_or_a_club(self):
        paddack = self._foreign("663978", "Chris Paddack")
        deal = Contract.objects.create(
            player=paddack,
            team=self.team,
            total_years=2,
            total_amount=2_162_900,
            can_buyout=True,
            buyout_amount=BUYOUT,
        )
        option = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=OPTION,
            salary_class=CLUB_OPTION,
            decline_settled=False,
        )
        # The books were stored while the option still counted. The decline
        # was marked later and never settled.
        seed_books(self.team, PAYROLL, CAP)
        ContractYear.objects.filter(pk=option.pk).update(declined=True)
        option.refresh_from_db()
        free_agent = Player.objects.create(
            mlb_id="663980",
            name="Unassigned Arm",
            first_name="Unassigned",
            last_name="Arm",
            team=None,
            roster_40man=False,
            roster_foreign=False,
        )
        bystander = Player.objects.create(
            mlb_id="663981",
            name="Other Club",
            first_name="Other",
            last_name="Club",
            team=None,
        )
        proposal = TransactionProposal.objects.create(
            kind="decline_option",
            status=TransactionProposal.EXECUTED,
            submitted_by=self.owner_user,
            originating_team=self.team,
            executed_at=timezone.now(),
        )
        TransactionAsset.objects.create(
            proposal=proposal,
            asset_type="player",
            player=paddack,
            from_team=self.team,
            mlb_id=paddack.mlb_id,
            raw_label=paddack.name,
        )
        ledger = Transaction.objects.create(
            date=timezone.localdate(),
            player=paddack,
            mlb_id=paddack.mlb_id,
            raw_player=paddack.name,
            team=self.team,
            raw_transaction_type="Decline Option",
            impact_summary="No cap, cash, or roster change.",
            proposal=proposal,
        )
        before_proposals = TransactionProposal.objects.count()
        before_ledger = Transaction.objects.count()
        before_players = Player.objects.count()

        out = StringIO()
        with (
            patch("npl.utils.get_sheet_grid", side_effect=AssertionError("sheet")),
            patch("npl.utils.get_sheet", side_effect=AssertionError("sheet")),
        ):
            call_command("settle_declined_options", stdout=out)
        text = out.getvalue()
        self.assertIn("Settled 1 declined option.", text)
        self.assertIn("Chris Paddack — off the roster", text)
        self.assertIn(f"${OPTION:,} back to cap space", text)
        self.assertIn(f"${BUYOUT:,} buyout from cash", text)

        paddack.refresh_from_db()
        option.refresh_from_db()
        deal.refresh_from_db()
        self.team.refresh_from_db()
        free_agent.refresh_from_db()
        bystander.refresh_from_db()
        ledger.refresh_from_db()
        proposal.refresh_from_db()
        self.assertIsNone(paddack.team_id)
        self.assertFalse(paddack.roster_foreign)
        self.assertFalse(paddack.roster_40man)
        self.assertIsNone(free_agent.team_id)
        self.assertIsNone(bystander.team_id)
        self.assertTrue(option.declined)
        self.assertTrue(option.decline_settled)
        self.assertEqual(option.amount, OPTION)
        self.assertEqual(deal.buyout_amount, BUYOUT)
        self.assertEqual(_current_salary(paddack, self.team), 0)
        self.assertEqual(self.team.cap_space, CAP + OPTION)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - OPTION)
        self.assertEqual(self.team.cash, CASH - BUYOUT)
        self.assertEqual(TransactionProposal.objects.count(), before_proposals)
        self.assertEqual(Transaction.objects.count(), before_ledger)
        self.assertEqual(Player.objects.count(), before_players)
        self.assertEqual(proposal.kind, "decline_option")
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertEqual(ledger.impact_summary, "No cap, cash, or roster change.")
        self.assertFalse(TransactionProposal.objects.filter(kind="non_tender").exists())

        again = StringIO()
        call_command("settle_declined_options", stdout=again)
        self.assertIn("Every posted decline already matches the roster.", again.getvalue())
        self.team.refresh_from_db()
        paddack.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP + OPTION)
        self.assertEqual(self.team.cash, CASH - BUYOUT)
        self.assertIsNone(paddack.team_id)
        self.assertEqual(TransactionProposal.objects.count(), before_proposals)

    def test_the_seeded_one_off_runs_the_heal_once_and_turns_off(self):
        paddack = self._foreign("663978", "Chris Paddack")
        deal = Contract.objects.create(
            player=paddack,
            team=self.team,
            total_years=2,
            total_amount=2_162_900,
            can_buyout=True,
            buyout_amount=BUYOUT,
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=OPTION,
            salary_class=CLUB_OPTION,
            declined=True,
            decline_settled=False,
        )
        proposal = TransactionProposal.objects.create(
            kind="decline_option",
            status=TransactionProposal.EXECUTED,
            submitted_by=self.owner_user,
            originating_team=self.team,
            executed_at=timezone.now(),
        )
        TransactionAsset.objects.create(
            proposal=proposal,
            asset_type="player",
            player=paddack,
            from_team=self.team,
            mlb_id=paddack.mlb_id,
            raw_label=paddack.name,
        )
        before_proposals = TransactionProposal.objects.count()
        job = ScheduledJob.objects.get(name="Settle declined options")
        job.next_run = timezone.now() - timedelta(minutes=1)
        job.save(update_fields=["next_run", "last_modified"])

        run_due_jobs()
        run_due_jobs()

        job.refresh_from_db()
        paddack.refresh_from_db()
        run = job.runs.get()
        self.assertEqual(run.status, JobRun.SUCCESS)
        self.assertIn("Chris Paddack — off the roster", run.stdout)
        self.assertFalse(job.enabled)
        self.assertEqual(job.runs.count(), 1)
        self.assertIsNone(paddack.team_id)
        self.assertFalse(paddack.roster_foreign)
        self.assertEqual(TransactionProposal.objects.count(), before_proposals)
