"""Filings that post when the club files them, and signings that do not."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.tests.books_helpers import seed_books
from npl.models import (
    Contract,
    ContractYear,
    InLimboAssignment,
    Owner,
    Player,
    Season,
    Team,
    TeamSeason,
    Transaction,
    TransactionAsset,
    TransactionProposal,
)
from npl.transactions.catalog import AUTO_POST
from npl.transactions.moves import manifest_executed_moves
from npl.transactions.service import TransactionError, create_proposal, execute_proposal

User = get_user_model()

CAP = 10_000_000
PAYROLL = 4_000_000
SALARY = 900_000


class AutoPostTests(TestCase):
    def setUp(self):
        self.owner_user = User.objects.create_user(email="filer@example.com", password="secret")
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        self.owner = Owner.objects.create(name="Filer", user=self.owner_user)
        self.team = Team.objects.create(
            full_name="Auto Club",
            short_name="Auto",
            abbreviation="AUT",
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
        )
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="910001",
            name="Roster Player",
            first_name="Roster",
            last_name="Player",
            team=self.team,
            roster_40man=True,
            roster_status="MLB",
            options=2,
        )
        self.season = Season.objects.create(
            year=settings.LEAGUE_YEAR, phase=Season.REGULAR, is_current=True
        )
        TeamSeason.objects.create(
            team=self.team,
            season=self.season,
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
        )
        seed_books(self.team, PAYROLL, CAP)
        self.client.force_login(self.owner_user)

    def _file(self, code, player=None, **kwargs):
        target = player or self.player
        target.refresh_from_db()
        return create_proposal(
            user=self.owner_user,
            team=self.team,
            code=code,
            assets=[{"asset_type": "player", "player": target}],
            **kwargs,
        )

    def _salary(self, player):
        deal = Contract.objects.create(
            player=player, team=self.team, total_years=1, total_amount=SALARY
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class="guaranteed",
        )

    def test_mlb_signing_waits_for_a_director_then_signs_him(self):
        self.assertNotIn("mlb_signing", AUTO_POST)
        from npl.models import LeagueSettings

        league = LeagueSettings.load()
        league.mlb_signings_open = True
        league.save(update_fields=["mlb_signings_open"])
        free_agent = Player.objects.create(
            mlb_id="910099",
            name="Free Agent",
            first_name="Free",
            last_name="Agent",
        )
        proposal = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="mlb_signing",
            assets=[{"asset_type": "player", "player": free_agent}],
            contract_terms={"years": 1, "total": SALARY},
        )
        self.assertEqual(proposal.status, TransactionProposal.PROPOSED)
        free_agent.refresh_from_db()
        self.assertIsNone(free_agent.team_id)
        self.assertFalse(free_agent.roster_40man)
        with self.assertRaises(TransactionError):
            execute_proposal(self.owner_user, proposal)
        execute_proposal(self.director, proposal)
        proposal.refresh_from_db()
        free_agent.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        # Once the league office posts it, he is signed: on the club, on the
        # 40-man, with the contract the filing named.
        self.assertEqual(free_agent.team_id, self.team.id)
        self.assertTrue(free_agent.roster_40man)
        self.assertEqual(
            list(ContractYear.objects.filter(contract__player=free_agent).values_list("year", "amount")),
            [(settings.LEAGUE_YEAR, SALARY)],
        )

    def test_a_trade_and_a_waiver_still_wait(self):
        other_user = User.objects.create_user(email="other-auto@example.com", password="secret")
        other_owner = Owner.objects.create(name="Other", user=other_user)
        other = Team.objects.create(full_name="Other Club", short_name="Other", abbreviation="OTH")
        other.owners.add(other_owner)
        trade = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="trade",
            counterparty_team=other,
            assets=[{"asset_type": "player", "player": self.player, "to_team": other}],
        )
        self.assertEqual(trade.status, TransactionProposal.AWAITING)
        self.player.refresh_from_db()
        self.assertEqual(self.player.team_id, self.team.id)

        other_player = Player.objects.create(
            mlb_id="910010",
            name="Waiver Player",
            first_name="Waiver",
            last_name="Player",
            team=self.team,
            roster_40man=True,
        )
        waiver = self._file("waiver_request_outright", player=other_player)
        self.assertEqual(waiver.status, TransactionProposal.PROPOSED)
        other_player.refresh_from_db()
        self.assertTrue(other_player.roster_40man)
        self.assertEqual(other_player.team_id, self.team.id)

    def test_seven_day_il_posts_and_leaves_the_cap_alone(self):
        posted = self.client.post(
            "/transactions/form/step2/?type=injured_list",
            {
                "team": str(self.team.id),
                "player": self.player.mlb_id,
                "il_type": "7-day",
                "injury_description": "Hamstring",
            },
            follow=True,
        )
        self.assertEqual(posted.status_code, 200)
        self.assertContains(posted, "is posted")
        self.assertContains(posted, "The roster is updated.")
        self.assertNotContains(posted, "The roster and the cap are updated.")
        proposal = TransactionProposal.objects.get()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertEqual(proposal.kind, "il_7")
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_7dayIL)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.team.cap_space, CAP)
        roster = self.client.get("/teams/auto/")
        sections = {section["key"]: section for section in roster.context["roster_sections"]}
        self.assertIn("Roster Player", [player.name for player in sections["roster_7dayIL"]["players"]])
        self.assertNotIn("mlb", sections)

    def test_end_of_season_il_drops_the_40_man(self):
        proposal = self._file(
            "il_eos",
            notes="Out for the year. https://www.mlb.com/news/roster-player",
        )
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_eosIL)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP)

    def test_option_then_recall_and_a_second_pass_spends_one_year(self):
        optioned = self._file("option_minors")
        self.assertEqual(optioned.status, TransactionProposal.EXECUTED)
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_tripleA_option)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.options, 1)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP)

        recalled = self._file("recall_option")
        self.assertEqual(recalled.status, TransactionProposal.EXECUTED)
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_tripleA_option)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.options, 1)
        self.assertEqual(self.player.roster_status, "MLB")

        self.player.roster_tripleA = False
        self.player.roster_tripleA_option = False
        self.player.roster_40man = True
        self.player.roster_status = "MLB"
        self.player.options = 2
        self.player.save()

        manifest_executed_moves()
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_tripleA_option)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.options, 1)

        manifest_executed_moves()
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_tripleA_option)
        self.assertEqual(self.player.options, 1)

    def test_a_later_option_survives_a_second_pass(self):
        self._file("option_minors")
        self._file("recall_option")
        self._file("option_minors")
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_tripleA_option)
        self.assertEqual(self.player.options, 0)

        self.player.roster_tripleA = False
        self.player.roster_tripleA_option = False
        self.player.roster_40man = True
        self.player.roster_status = "MLB"
        self.player.options = 2
        self.player.save()

        manifest_executed_moves()
        manifest_executed_moves()
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_tripleA_option)
        self.assertEqual(self.player.options, 0)
        self.assertEqual(self.player.team_id, self.team.id)

    def test_covid_posts_on_the_40_man_without_a_new_section(self):
        covid = self._file("il_covid")
        self.assertEqual(covid.status, TransactionProposal.EXECUTED)
        self.assertEqual(covid.il_stints.get().length, "covid")
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_56dayIL)
        self.assertFalse(self.player.roster_eosIL)
        self.assertTrue(self.player.roster_40man)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cap_space, CAP)

    def test_restricted_list_posts_and_a_suspension_leaves_the_40_man(self):
        ped = self._file("restricted_place", rl_type="PED")
        self.assertEqual(ped.status, TransactionProposal.EXECUTED)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_restricted)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.team.cap_space, CAP)

        other = Player.objects.create(
            mlb_id="910002",
            name="Paternity Player",
            first_name="Paternity",
            last_name="Player",
            team=self.team,
            roster_40man=True,
        )
        pat = self._file("restricted_place", player=other, rl_type="Pat")
        self.assertEqual(pat.status, TransactionProposal.EXECUTED)
        other.refresh_from_db()
        self.assertTrue(other.roster_restricted)
        self.assertTrue(other.roster_40man)

    def test_in_limbo_posts_and_the_player_stays(self):
        proposal = self._file("in_limbo", limbo_reason="pending_trade")
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        assignment = InLimboAssignment.objects.get(proposal=proposal)
        self.assertEqual(assignment.reason, "pending_trade")
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP)

    def test_purchase_then_release_reapplies_once(self):
        self.player.roster_40man = False
        self.player.roster_doubleA = True
        self.player.roster_status = "MINORS"
        self.player.save()
        self._salary(self.player)

        self._file("purchase_contract")
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP - SALARY)

        # A release still owes his guaranteed salary (NPL Rules 8.4.1.1).
        self._file("release")
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP - SALARY)

        self.player.team = self.team
        self.player.roster_40man = False
        self.player.roster_doubleA = True
        self.player.roster_status = "MINORS"
        self.player.save()
        self.team.cap_space = CAP
        self.team.mlb_payroll = PAYROLL
        self.team.contract_salary = PAYROLL
        self.team.save()

        manifest_executed_moves()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertEqual(self.team.cap_space, CAP - SALARY)

        manifest_executed_moves()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertEqual(self.team.cap_space, CAP - SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL + SALARY)

    def test_decline_option_posts_and_takes_him_off_when_nothing_later_is_guaranteed(self):
        self.season.phase = Season.OFFSEASON
        self.season.save(update_fields=["phase", "last_modified"])
        deal = Contract.objects.create(
            player=self.player, team=self.team, total_years=1, total_amount=SALARY
        )
        year = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class="club_option",
        )
        seed_books(self.team, PAYROLL, CAP)
        self.assertIn("decline_option", AUTO_POST)

        posted = self.client.post(
            "/transactions/form/step2/?type=decline_option",
            {"team": str(self.team.id), "player": self.player.mlb_id, "notes": ""},
            follow=True,
        )
        self.assertEqual(posted.status_code, 200)
        self.assertContains(posted, "is posted")
        self.assertContains(posted, "The option year is marked declined.")
        self.assertContains(posted, "He is off the roster.")
        self.assertContains(posted, "That option salary returned to cap space.")
        self.assertNotContains(posted, "proposed for the Monday processing window")

        proposal = TransactionProposal.objects.get()
        self.assertEqual(proposal.kind, "decline_option")
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertIsNotNone(proposal.executed_at)
        year.refresh_from_db()
        self.assertTrue(year.declined)
        self.assertEqual(year.amount, SALARY)
        self.assertEqual(year.salary_class, "club_option")
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.player.roster_status, "")
        self.assertEqual(self.team.cap_space, CAP + SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - SALARY)
        self.assertEqual(self.team.contract_salary, 0)
        ledger = Transaction.objects.get(proposal=proposal)
        self.assertEqual(ledger.player_id, self.player.mlb_id)
        self.assertEqual(ledger.team_id, self.team.id)
        self.assertIn(f"adds ${SALARY:,} to cap space", ledger.impact_summary)

        manifest_executed_moves()
        year.refresh_from_db()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(year.declined)
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP + SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - SALARY)

        with self.assertRaises(TransactionError):
            execute_proposal(self.owner_user, proposal)
        with self.assertRaises(TransactionError):
            execute_proposal(self.director, proposal)

    def test_a_contract_reload_keeps_a_posted_decline_and_leaves_a_proposal_alone(self):
        """The contract load deletes every year. A posted decline is marked again. A proposed filing is not."""
        self.season.phase = Season.OFFSEASON
        self.season.save(update_fields=["phase", "last_modified"])
        deal = Contract.objects.create(
            player=self.player, team=self.team, total_years=1, total_amount=SALARY
        )
        year = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class="club_option",
        )
        seed_books(self.team, PAYROLL, CAP)
        self._file("decline_option")
        year.refresh_from_db()
        self.assertTrue(year.declined)
        posted = TransactionProposal.objects.get(assets__player=self.player)
        self.assertEqual(posted.status, TransactionProposal.EXECUTED)

        other = Player.objects.create(
            mlb_id="910099",
            name="Still Proposed",
            first_name="Still",
            last_name="Proposed",
            team=self.team,
            roster_40man=True,
        )
        other_deal = Contract.objects.create(
            player=other, team=self.team, total_years=1, total_amount=SALARY
        )
        other_year = ContractYear.objects.create(
            contract=other_deal,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class="club_option",
        )
        waiting = TransactionProposal.objects.create(
            kind="decline_option",
            status=TransactionProposal.PROPOSED,
            submitted_by=self.owner_user,
            originating_team=self.team,
        )
        TransactionAsset.objects.create(
            proposal=waiting,
            asset_type="player",
            player=other,
            from_team=self.team,
            mlb_id=other.mlb_id,
            raw_label=other.name,
        )

        Contract.objects.all().delete()
        reloaded = Contract.objects.create(
            player=self.player, team=self.team, total_years=1, total_amount=SALARY
        )
        reloaded_year = ContractYear.objects.create(
            contract=reloaded,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class="club_option",
        )
        other_reloaded = Contract.objects.create(
            player=other, team=self.team, total_years=1, total_amount=SALARY
        )
        other_reloaded_year = ContractYear.objects.create(
            contract=other_reloaded,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class="club_option",
        )

        manifest_executed_moves()
        reloaded_year.refresh_from_db()
        other_reloaded_year.refresh_from_db()
        posted.refresh_from_db()
        waiting.refresh_from_db()
        self.assertTrue(reloaded_year.declined)
        self.assertEqual(reloaded_year.amount, SALARY)
        self.assertEqual(reloaded_year.salary_class, "club_option")
        self.assertEqual(posted.status, TransactionProposal.EXECUTED)
        self.assertFalse(other_reloaded_year.declined)
        self.assertEqual(waiting.status, TransactionProposal.PROPOSED)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        # His salary came off. Still Proposed joined after the books were
        # seeded, and his option year counts until his decline posts.
        self.assertEqual(self.team.cap_space, CAP + SALARY - SALARY)

    def test_a_decline_left_proposed_posts_when_a_director_approves_it(self):
        """A filing made before this change stays Proposed until a director posts it."""
        self.season.phase = Season.OFFSEASON
        self.season.save(update_fields=["phase", "last_modified"])
        deal = Contract.objects.create(
            player=self.player, team=self.team, total_years=1, total_amount=SALARY
        )
        year = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=SALARY,
            salary_class="club_option",
        )
        seed_books(self.team, PAYROLL, CAP)
        proposal = TransactionProposal.objects.create(
            kind="decline_option",
            status=TransactionProposal.PROPOSED,
            submitted_by=self.owner_user,
            originating_team=self.team,
        )
        TransactionAsset.objects.create(
            proposal=proposal,
            asset_type="player",
            player=self.player,
            from_team=self.team,
            mlb_id=self.player.mlb_id,
            raw_label=self.player.name,
        )

        with self.assertRaises(TransactionError):
            execute_proposal(self.owner_user, proposal)
        year.refresh_from_db()
        self.assertFalse(year.declined)

        execute_proposal(self.director, proposal)
        proposal.refresh_from_db()
        year.refresh_from_db()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertTrue(year.declined)
        self.assertEqual(year.amount, SALARY)
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP + SALARY)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - SALARY)
        self.assertTrue(Transaction.objects.filter(proposal=proposal, player=self.player).exists())
