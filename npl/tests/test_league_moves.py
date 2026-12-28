"""Every filing the league office posts changes the roster or the books.

Before these, posting a signing, a waiver result, a draft selection, a
foreign or retired placement, a death, or a restricted-list activation
only wrote a ledger row. Each test posts one kind and checks what it did,
then replays the posted moves the way a sheet reload does.
"""

import datetime

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from npl.models import (
    Auction,
    ClubLedgerEntry,
    Contract,
    ContractYear,
    MLBAuctionBid,
    Player,
    SalaryCap,
    Season,
    Team,
    TeamSeason,
    Transaction,
    TransactionAsset,
    TransactionParty,
    TransactionProposal,
    Waiver,
)
from npl.payroll import club_books, refresh_books
from npl.transactions.moves import manifest_executed_moves
from npl.transactions.service import execute_proposal, transaction_type_for

User = get_user_model()
YEAR = settings.LEAGUE_YEAR
CAP = 200_000_000


class LeagueMoveTests(TestCase):
    def setUp(self):
        self.director = User.objects.create_user(email="lo@example.com", password="x", is_staff=True)
        self.season = Season.objects.create(year=YEAR, phase=Season.OFFSEASON, is_current=True)
        SalaryCap.objects.update_or_create(season=YEAR, defaults={"amount": CAP})
        self.durham = self._team("Durham Tobacconists", "Tobacconists", "DUR")
        self.gmbh = self._team("Berlin GmbH", "GmbH", "GMB")

    # --- helpers ----------------------------------------------------------

    def _team(self, full, short, abbr):
        team = Team.objects.create(full_name=full, short_name=short, abbreviation=abbr, cash=5_000_000, ifa=5_000_000)
        TeamSeason.objects.create(team=team, season=self.season, cash=team.cash, ifa=team.ifa)
        refresh_books(team)
        return team

    def _player(self, mlb_id, last, team=None, salaries=(), salary_class="guaranteed", **flags):
        if team is not None:
            flags.setdefault("roster_40man", True)
        player = Player.objects.create(
            mlb_id=mlb_id, first_name="Joe", last_name=last, name=f"Joe {last}", team=team, is_owned=team is not None, **flags
        )
        if salaries:
            deal = Contract.objects.create(player=player, team=team, total_years=len(salaries), total_amount=sum(salaries))
            for offset, amount in enumerate(salaries):
                ContractYear.objects.create(contract=deal, year=YEAR + offset, amount=amount, salary_class=salary_class)
        return player

    def _post(self, code, team, player, terms=None, amount=None, from_team=None, to_team=None):
        proposal = TransactionProposal.objects.create(
            kind=code,
            transaction_type=transaction_type_for(code),
            status=TransactionProposal.PROPOSED,
            originating_team=team,
            contract_terms=terms,
        )
        TransactionParty.objects.create(
            proposal=proposal, team=team, role=TransactionParty.ORIGINATOR, agreement_status=TransactionParty.ACCEPTED
        )
        TransactionAsset.objects.create(
            proposal=proposal,
            asset_type="player",
            player=player,
            from_team=from_team,
            to_team=to_team,
            amount=amount,
            contract_terms=terms,
        )
        execute_proposal(self.director, proposal)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertTrue(Transaction.objects.filter(proposal=proposal).exists())
        player.refresh_from_db()
        return proposal

    def _years(self, player, team):
        return list(
            ContractYear.objects.filter(contract__player=player, contract__team=team)
            .order_by("year")
            .values_list("year", "amount", "salary_class")
        )

    def _reload(self):
        """What a sheet reload does: contracts and the ledger are rebuilt from the club tabs."""
        Contract.objects.all().delete()
        ContractYear.objects.all().delete()
        ClubLedgerEntry.objects.all().delete()
        manifest_executed_moves()

    def _payroll(self, team, year=YEAR):
        return club_books(team, year)["mlb_payroll"]

    # --- signings ---------------------------------------------------------

    def test_mlb_signing_puts_him_on_the_40_man_with_his_contract(self):
        player = self._player("700001", "Signee")
        self._post("mlb_signing", self.durham, player, terms={"years": 2, "total": 16_000_001})
        self.assertEqual(player.team_id, self.durham.id)
        self.assertTrue(player.roster_40man)
        self.assertEqual(
            self._years(player, self.durham),
            [(YEAR, 8_000_001, "guaranteed"), (YEAR + 1, 8_000_000, "guaranteed")],
        )
        self.assertEqual(self._payroll(self.durham), 8_000_001)

    def test_signing_uses_per_year_salaries_and_survives_a_reload(self):
        player = self._player("700002", "Backloaded")
        self._post("mlb_signing", self.durham, player, terms={"salaries": [5_000_000, 9_000_000], "total": 14_000_000, "years": 2})
        self._reload()
        player.refresh_from_db()
        self.assertEqual(player.team_id, self.durham.id)
        self.assertEqual([row[:2] for row in self._years(player, self.durham)], [(YEAR, 5_000_000), (YEAR + 1, 9_000_000)])
        # A second replay does not write the contract twice.
        manifest_executed_moves()
        self.assertEqual(ContractYear.objects.filter(contract__player=player).count(), 2)

    def test_signing_leaves_a_player_another_club_holds(self):
        player = self._player("700003", "Taken", team=self.gmbh)
        self._post("in_season_fa", self.durham, player, terms={"years": 1, "total": 1_000_000})
        self.assertEqual(player.team_id, self.gmbh.id)
        self.assertEqual(self._years(player, self.durham), [])

    def test_minor_league_signing_is_non_roster(self):
        player = self._player("700004", "Invite")
        self._post("minor_signing", self.durham, player, terms={"years": 1, "total": 780_000})
        self.assertEqual(player.team_id, self.durham.id)
        self.assertTrue(player.roster_nonroster)
        self.assertFalse(player.roster_40man)
        # Off the 40-man in the minors, his salary does not count yet.
        self.assertEqual(self._payroll(self.durham), 0)

    def test_ifa_signing_joins_single_a_and_spends_pool_space(self):
        player = self._player("700005", "Prospect")
        self._post("ifa_signing", self.durham, player, terms={"total": 750_000})
        self.assertTrue(player.roster_singleA)
        self.assertFalse(player.roster_40man)
        self.durham.refresh_from_db()
        self.assertEqual(self.durham.ifa, 4_250_000)
        self.assertEqual(ContractYear.objects.filter(contract__player=player).count(), 0)
        # Replaying after a reload writes the pool line again, once.
        self._reload()
        self.assertEqual(
            ClubLedgerEntry.objects.filter(team=self.durham, book=ClubLedgerEntry.IFA).values_list("amount", flat=True).get(),
            -750_000,
        )

    def test_extension_replaces_the_years_it_covers(self):
        player = self._player("700006", "Extended", team=self.durham, salaries=[3_000_000], salary_class="arbitration")
        self._post("extension", self.durham, player, terms={"years": 3, "total": 30_000_000})
        self.assertEqual(
            self._years(player, self.durham),
            [(YEAR + n, 10_000_000, "guaranteed") for n in range(3)],
        )
        self._reload()
        self.assertEqual(len(self._years(player, self.durham)), 3)

    def test_exercising_a_vesting_option_locks_it(self):
        player = self._player("700007", "Vester", team=self.durham, salaries=[12_000_000], salary_class="vesting_option")
        self._post("exercise_vesting_option", self.durham, player)
        self.assertEqual(self._years(player, self.durham), [(YEAR, 12_000_000, "guaranteed")])

    # --- roster sections --------------------------------------------------

    def test_restricted_activation_clears_the_flag(self):
        player = self._player("700010", "Restricted", team=self.durham, roster_40man=False, roster_restricted=True)
        self._post("restricted_activate", self.durham, player)
        self.assertFalse(player.roster_restricted)
        self.assertTrue(player.roster_40man)

    def test_foreign_list_and_back(self):
        player = self._player("700011", "Abroad", team=self.durham, salaries=[4_000_000])
        self._post("foreign_place", self.durham, player)
        self.assertTrue(player.roster_foreign)
        self.assertFalse(player.roster_40man)
        # The club still pays him (8.1.2).
        self.assertEqual(self._payroll(self.durham), 4_000_000)
        self._post("foreign_reinstate", self.durham, player)
        self.assertFalse(player.roster_foreign)
        self.assertTrue(player.roster_40man)

    def test_retirement_keeps_him_on_the_books(self):
        player = self._player("700012", "Retiree", team=self.durham, salaries=[6_000_000, 6_000_000])
        self._post("retirement", self.durham, player)
        self.assertEqual(player.team_id, self.durham.id)
        self.assertTrue(player.roster_retired)
        self.assertFalse(player.roster_40man)
        self.assertEqual(self._payroll(self.durham), 6_000_000)

    def test_death_charges_the_life_insurance_fee(self):
        player = self._player("700013", "Late", team=self.durham, salaries=[10_000_000, 8_000_000])
        self._post("death", self.durham, player)
        self.assertIsNone(player.team_id)
        self.assertEqual(self._payroll(self.durham), 2_500_000)
        self.assertEqual(self._payroll(self.durham, YEAR + 1), 2_000_000)
        self._reload()
        self.assertEqual(self._payroll(self.durham), 2_500_000)

    # --- releases and carried salary --------------------------------------

    def test_release_owes_guaranteed_years_and_the_buyout(self):
        player = self._player("700020", "Cut", team=self.durham, salaries=[7_000_000, 7_000_000])
        option = ContractYear.objects.create(
            contract=Contract.objects.get(player=player), year=YEAR + 2, amount=9_000_000, salary_class="club_option"
        )
        Contract.objects.filter(pk=option.contract_id).update(buyout_amount=1_000_000)
        self._post("release", self.durham, player)
        self.assertIsNone(player.team_id)
        self.assertEqual(self._payroll(self.durham), 7_000_000)
        self.assertEqual(self._payroll(self.durham, YEAR + 1), 7_000_000)
        self.assertEqual(self._payroll(self.durham, YEAR + 2), 0)
        self.durham.refresh_from_db()
        self.assertEqual(self.durham.cash, 4_000_000)
        # A reload removes the ledger. The replay writes the same lines once.
        self._reload()
        self.assertEqual(self._payroll(self.durham), 7_000_000)
        manifest_executed_moves()
        self.assertEqual(self._payroll(self.durham, YEAR + 1), 7_000_000)

    def _term_dates(self, first, second):
        Season.objects.filter(pk=self.season.pk).update(term_pay_1=first, term_pay_2=second)

    def test_release_of_arbitration_salary_owes_30_days_before_the_first_date(self):
        today = timezone.localdate()
        self._term_dates(today + datetime.timedelta(days=5), today + datetime.timedelta(days=20))
        player = self._player("700021", "Arb", team=self.durham, salaries=[1_870_000], salary_class="arbitration")
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.durham), 300_000)
        self._reload()
        self.assertEqual(self._payroll(self.durham), 300_000)

    def test_release_of_arbitration_salary_owes_45_days_between_the_dates(self):
        today = timezone.localdate()
        self._term_dates(today - datetime.timedelta(days=1), today + datetime.timedelta(days=10))
        player = self._player("700025", "Later", team=self.durham, salaries=[1_870_000], salary_class="pre_arb_2")
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.durham), 450_000)

    def test_release_of_arbitration_salary_after_both_dates_owes_it_all(self):
        today = timezone.localdate()
        self._term_dates(today - datetime.timedelta(days=20), today - datetime.timedelta(days=1))
        player = self._player("700026", "Late", team=self.durham, salaries=[1_870_000], salary_class="arbitration")
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.durham), 1_870_000)

    def test_release_of_arbitration_salary_in_season_owes_it_all(self):
        Season.objects.filter(pk=self.season.pk).update(phase=Season.REGULAR)
        player = self._player("700027", "Midyear", team=self.durham, salaries=[1_870_000], salary_class="arbitration")
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.durham), 1_870_000)

    def test_release_with_no_dates_entered_uses_the_30_day_rate(self):
        player = self._player("700028", "Undated", team=self.durham, salaries=[1_870_000], salary_class="arbitration")
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.durham), 300_000)

    def test_carried_salary_pays_termination_pay_first_then_is_gone(self):
        # GmbH carries $200K of his $1.87M; 30 days' pay is $300K.
        player = self._player("700029", "Shared", team=self.durham, salaries=[1_870_000], salary_class="arbitration")
        self._carried(player, self.gmbh, self.durham, YEAR, 200_000)
        self._carried(player, self.gmbh, self.durham, YEAR + 1, 200_000)
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.gmbh), 200_000)
        self.assertEqual(self._payroll(self.durham), 100_000)
        self.assertEqual(self._payroll(self.gmbh, YEAR + 1), 0)
        self.assertFalse(ClubLedgerEntry.objects.filter(detail__startswith="Carried salary").exists())
        self._reload()
        self.assertEqual(self._payroll(self.gmbh), 200_000)
        self.assertEqual(self._payroll(self.durham), 100_000)

    def test_amnesty_wipes_carried_salary(self):
        player = self._player("700034", "Amnestied", team=self.durham, salaries=[9_000_000, 9_000_000])
        self._carried(player, self.gmbh, self.durham, YEAR, 1_000_000)
        self._carried(player, self.gmbh, self.durham, YEAR + 1, 1_000_000)
        self._post("contract_amnesty", self.durham, player)
        self.assertIsNone(player.team_id)
        self.assertEqual(self._payroll(self.gmbh), 0)
        self.assertEqual(self._payroll(self.gmbh, YEAR + 1), 0)
        self.assertEqual(self._payroll(self.durham), 0)

    def test_death_fee_covers_every_remaining_guaranteed_year(self):
        player = self._player("700035", "Insured", team=self.durham, salaries=[4_000_000, 4_000_000, 4_000_000])
        self._post("death", self.durham, player)
        for offset in range(3):
            self.assertEqual(self._payroll(self.durham, YEAR + offset), 1_000_000)

    def test_extension_starts_in_the_league_year_by_default(self):
        player = self._player("700036", "Locked", team=self.durham, salaries=[2_000_000], salary_class="arbitration")
        self._post("extension", self.durham, player, terms={"years": 2, "total": 10_000_000})
        self.assertEqual([row[0] for row in self._years(player, self.durham)], [YEAR, YEAR + 1])

    def test_a_tender_written_as_guaranteed_is_still_a_tender(self):
        # The salary file writes pre-arb and arbitration renewals as guaranteed.
        # A one-year league-year salary for a player under six years is his tender.
        player = self._player("700037", "Renewed", team=self.durham, salaries=[1_870_000], mls_time="2.100")
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.durham), 300_000)

    def test_a_veteran_one_year_guarantee_is_owed_in_full(self):
        player = self._player("700038", "Veteran", team=self.durham, salaries=[1_870_000], mls_time="8.050")
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.durham), 1_870_000)

    def test_release_of_a_minor_league_contract_costs_nothing(self):
        player = self._player(
            "700022", "Farmhand", team=self.durham, salaries=[780_000], roster_40man=False, roster_doubleA=True
        )
        self._post("release", self.durham, player)
        self.assertEqual(self._payroll(self.durham), 0)

    def _carried(self, player, payer, holder, year, amount):
        label = f"{player.last_name}, {player.first_name}"
        ClubLedgerEntry.objects.create(
            team=payer, year=year, book="payroll", label=label, detail="Carried salary by GmbH (proposal #1)", amount=amount
        )
        ClubLedgerEntry.objects.create(
            team=holder, year=year, book="payroll", label=label, detail="Paid by GmbH (proposal #1)", amount=-amount
        )
        refresh_books(payer)
        refresh_books(holder)

    def test_non_tender_wipes_carried_salary(self):
        player = self._player("700023", "Tendered", team=self.durham, salaries=[3_000_000], salary_class="arbitration")
        self._carried(player, self.gmbh, self.durham, YEAR, 1_000_000)
        self.assertEqual(self._payroll(self.gmbh), 1_000_000)
        self._post("non_tender", self.durham, player)
        self.assertEqual(self._payroll(self.gmbh), 0)
        self.assertEqual(self._payroll(self.durham), 0)
        self.assertFalse(ClubLedgerEntry.objects.filter(label="Tendered, Joe").exists())

    def test_declined_option_wipes_carried_salary(self):
        player = self._player("700024", "Optioned", team=self.durham, salaries=[5_000_000], salary_class="club_option")
        self._carried(player, self.gmbh, self.durham, YEAR, 2_000_000)
        self._post("decline_option", self.durham, player)
        self.assertIsNone(player.team_id)
        self.assertEqual(self._payroll(self.gmbh), 0)
        self.assertEqual(self._payroll(self.durham), 0)

    # --- waivers ----------------------------------------------------------

    def _waiver(self, player, team, **kwargs):
        request = TransactionProposal.objects.create(
            kind="waiver_request_outright", status=TransactionProposal.EXECUTED, originating_team=team
        )
        return Waiver.objects.create(proposal=request, player=player, placing_team=team, status=Waiver.OPEN, **kwargs)

    def test_cleared_outright_waivers_assigns_him_outright_and_he_is_still_paid(self):
        player = self._player("700030", "Outrighted", team=self.durham, salaries=[5_000_000])
        waiver = self._waiver(player, self.durham)
        self._post("waiver_cleared_outright", self.durham, player)
        self.assertEqual(player.team_id, self.durham.id)
        self.assertFalse(player.roster_40man)
        self.assertTrue(player.roster_outrighted)
        self.assertEqual(self._payroll(self.durham), 5_000_000)
        waiver.refresh_from_db()
        self.assertEqual(waiver.status, Waiver.CLEARED)

    def test_cleared_veteran_the_club_keeps_stays_on_the_40_man(self):
        player = self._player("700031", "Veteran", team=self.durham, salaries=[5_000_000])
        self._waiver(player, self.durham, veteran_disposition=Waiver.KEEP)
        self._post("waiver_cleared_outright", self.durham, player)
        self.assertTrue(player.roster_40man)
        self.assertTrue(player.roster_tripleA)

    def test_cleared_veteran_the_club_releases_is_released_and_owed(self):
        player = self._player("700032", "Gone", team=self.durham, salaries=[5_000_000])
        self._waiver(player, self.durham, veteran_disposition=Waiver.RELEASE)
        self._post("waiver_cleared_outright", self.durham, player)
        self.assertIsNone(player.team_id)
        self.assertEqual(self._payroll(self.durham), 5_000_000)

    def test_waiver_claim_moves_him_and_his_contract(self):
        player = self._player("700033", "Claimed", team=self.gmbh, salaries=[5_000_000, 5_000_000], roster_outrighted=True)
        waiver = self._waiver(player, self.gmbh)
        self._post("waiver_claimed", self.durham, player)
        self.assertEqual(player.team_id, self.durham.id)
        self.assertTrue(player.roster_40man)
        self.assertFalse(player.roster_outrighted)
        self.assertEqual(self._payroll(self.durham), 5_000_000)
        self.assertEqual(self._payroll(self.gmbh), 0)
        waiver.refresh_from_db()
        self.assertEqual(waiver.status, Waiver.CLAIMED)

    # --- drafts -----------------------------------------------------------

    def test_rule5_selection_moves_him_and_pays_the_fee(self):
        player = self._player("700040", "Rule5", team=self.gmbh, salaries=[780_000], roster_40man=False, roster_tripleA=True)
        self._post("rule5_draft", self.durham, player, from_team=self.gmbh, to_team=self.durham)
        self.assertEqual(player.team_id, self.durham.id)
        self.assertTrue(player.roster_40man)
        self.assertEqual(self._payroll(self.durham), 780_000)
        self.durham.refresh_from_db()
        self.gmbh.refresh_from_db()
        self.assertEqual(self.durham.cash, 4_900_000)
        self.assertEqual(self.gmbh.cash, 5_100_000)

    def test_rule5_return_sends_him_back_for_50k(self):
        player = self._player("700041", "Returned", team=self.gmbh, salaries=[780_000], roster_40man=False, roster_tripleA=True)
        self._post("rule5_draft", self.durham, player, from_team=self.gmbh, to_team=self.durham)
        self._post("waiver_returned_rule5", self.durham, player)
        self.assertEqual(player.team_id, self.gmbh.id)
        self.assertTrue(player.roster_nonroster)
        self.assertFalse(player.roster_40man)
        self.durham.refresh_from_db()
        self.gmbh.refresh_from_db()
        self.assertEqual(self.durham.cash, 4_950_000)
        self.assertEqual(self.gmbh.cash, 5_050_000)

    def test_rule5_return_declined_keeps_him_non_roster(self):
        player = self._player("700042", "Kept", team=self.gmbh, roster_40man=False, roster_tripleA=True)
        self._post("rule5_draft", self.durham, player, from_team=self.gmbh, to_team=self.durham)
        self._post("waiver_returned_rule5", self.durham, player, terms={"return_declined": True})
        self.assertEqual(player.team_id, self.durham.id)
        self.assertTrue(player.roster_nonroster)
        self.durham.refresh_from_db()
        self.assertEqual(self.durham.cash, 4_900_000)

    def test_rule4_selection_joins_single_a(self):
        player = self._player("700043", "Draftee")
        self._post("rule4_draft", self.durham, player, terms={"slot_year": YEAR})
        self.assertEqual(player.team_id, self.durham.id)
        self.assertTrue(player.roster_singleA)
        self.assertFalse(player.roster_40man)

    # --- old posts ----------------------------------------------------------

    def test_a_signing_posted_before_this_code_is_not_replayed(self):
        player = self._player("700050", "Old")
        proposal = TransactionProposal.objects.create(
            kind="mlb_signing",
            status=TransactionProposal.EXECUTED,
            executed_at=timezone.now(),
            originating_team=self.durham,
            contract_terms={"years": 1, "total": 1_000_000},
        )
        TransactionAsset.objects.create(proposal=proposal, asset_type="player", player=player)
        manifest_executed_moves()
        player.refresh_from_db()
        self.assertIsNone(player.team_id)


class AuctionCloseTests(TestCase):
    def setUp(self):
        self.season = Season.objects.create(year=YEAR, phase=Season.REGULAR, is_current=True)
        SalaryCap.objects.update_or_create(season=YEAR, defaults={"amount": CAP})
        self.durham = Team.objects.create(full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR")
        self.gmbh = Team.objects.create(full_name="Berlin GmbH", short_name="GmbH", abbreviation="GMB")
        self.player = Player.objects.create(mlb_id="800001", first_name="Free", last_name="Agent", name="Free Agent")

    def _auction(self, **kwargs):
        auction = Auction.objects.create(
            player=self.player, closes=timezone.now() + datetime.timedelta(hours=1), active=True, **kwargs
        )
        MLBAuctionBid.objects.create(auction=auction, team=self.durham, max_bid=1_500_000)
        MLBAuctionBid.objects.create(auction=auction, team=self.gmbh, max_bid=1_000_000)
        Auction.objects.filter(pk=auction.pk).update(closes=timezone.now() - datetime.timedelta(hours=1))
        auction.refresh_from_db()
        return auction

    def test_in_season_auction_signs_him_for_one_year(self):
        auction = self._auction(auction_kind=Auction.IN_SEASON, bid_unit=Auction.DOLLARS)
        call_command("process_expired_auctions")
        auction.refresh_from_db()
        self.player.refresh_from_db()
        self.assertFalse(auction.active)
        proposal = auction.resulting_proposal
        self.assertEqual(proposal.kind, "auction_result")
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertEqual(self.player.team_id, self.durham.id)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(
            list(ContractYear.objects.filter(contract__player=self.player).values_list("year", "amount")),
            [(YEAR, 1_000_001)],
        )
        self.assertTrue(Transaction.objects.filter(proposal=proposal).exists())

    def test_points_auction_waits_for_contract_terms(self):
        auction = self._auction(auction_kind=Auction.OFFSEASON, bid_unit=Auction.POINTS)
        call_command("process_expired_auctions")
        auction.refresh_from_db()
        self.player.refresh_from_db()
        proposal = auction.resulting_proposal
        self.assertEqual(proposal.status, TransactionProposal.PROPOSED)
        self.assertEqual(proposal.contract_terms["winning_amount"], 1_000_001)
        self.assertIsNone(self.player.team_id)
        # Points are not dollars: no ledger row until the league office posts terms.
        self.assertFalse(Transaction.objects.filter(player=self.player).exists())


class CorrectPostedDeparturesTests(TestCase):
    """Moves posted before the ledger fix are corrected once, and only with the command."""

    def setUp(self):
        self.season = Season.objects.create(year=YEAR, phase=Season.OFFSEASON, is_current=True)
        SalaryCap.objects.update_or_create(season=YEAR, defaults={"amount": CAP})
        self.durham = Team.objects.create(full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR", cash=5_000_000)
        self.gmbh = Team.objects.create(full_name="Berlin GmbH", short_name="GmbH", abbreviation="GMB", cash=5_000_000)

    def _old_post(self, kind, player, team):
        """A move posted the old way: he left the club and nothing else changed."""
        proposal = TransactionProposal.objects.create(
            kind=kind, status=TransactionProposal.EXECUTED, executed_at=timezone.now(), originating_team=team
        )
        TransactionAsset.objects.create(proposal=proposal, asset_type="player", player=player)
        Player.objects.filter(pk=player.pk).update(team=None, roster_40man=False)
        return proposal

    def _player(self, mlb_id, last, salaries, salary_class="guaranteed"):
        player = Player.objects.create(mlb_id=mlb_id, first_name="Joe", last_name=last, name=f"Joe {last}", team=self.durham, roster_40man=True)
        deal = Contract.objects.create(player=player, team=self.durham)
        for offset, amount in enumerate(salaries):
            ContractYear.objects.create(contract=deal, year=YEAR + offset, amount=amount, salary_class=salary_class)
        return player

    def test_dry_run_lists_and_writes_nothing_then_the_real_run_corrects_once(self):
        from io import StringIO

        released = self._player("710001", "Released", [6_000_000, 6_000_000])
        tendered = self._player("710002", "Tendered", [2_000_000], salary_class="arbitration")
        label = "Tendered, Joe"
        ClubLedgerEntry.objects.create(team=self.gmbh, year=YEAR, book="payroll", label=label, detail="Carried salary by GmbH", amount=500_000)
        ClubLedgerEntry.objects.create(team=self.durham, year=YEAR, book="payroll", label=label, detail="Paid by GmbH", amount=-500_000)
        self._old_post("release", released, self.durham)
        self._old_post("non_tender", tendered, self.durham)

        out = StringIO()
        call_command("correct_posted_departures", "--dry-run", stdout=out)
        text = out.getvalue()
        self.assertIn("Joe Released", text)
        self.assertIn("+$6,000,000 (Released: salary owed)", text)
        self.assertIn("Joe Tendered", text)
        self.assertIn("carried salary removed", text)
        self.assertIn("Would correct 2 posted moves.", text)
        self.assertEqual(club_books(self.durham, YEAR)["mlb_payroll"], -500_000)

        call_command("correct_posted_departures", stdout=StringIO())
        self.assertEqual(club_books(self.durham, YEAR)["mlb_payroll"], 6_000_000)
        self.assertEqual(club_books(self.durham, YEAR + 1)["mlb_payroll"], 6_000_000)
        self.assertEqual(club_books(self.gmbh, YEAR)["mlb_payroll"], 0)

        out = StringIO()
        call_command("correct_posted_departures", stdout=out)
        self.assertIn("Nothing to correct.", out.getvalue())
        # A reload replays the correction like any posted filing.
        ClubLedgerEntry.objects.all().delete()
        manifest_executed_moves()
        self.assertEqual(club_books(self.durham, YEAR)["mlb_payroll"], 6_000_000)

    def test_a_release_before_the_non_tender_deadline_owes_no_termination_pay(self):
        from io import StringIO

        Season.objects.filter(pk=self.season.pk).update(
            nontender_deadline=timezone.localdate() + datetime.timedelta(days=10),
            term_pay_1=timezone.localdate() + datetime.timedelta(days=60),
            term_pay_2=timezone.localdate() + datetime.timedelta(days=70),
        )
        cut = self._player("710003", "Early", [1_870_000], salary_class="pre_arb_1")
        self._old_post("release", cut, self.durham)
        out = StringIO()
        call_command("correct_posted_departures", "--dry-run", stdout=out)
        self.assertIn("Nothing to correct.", out.getvalue())
