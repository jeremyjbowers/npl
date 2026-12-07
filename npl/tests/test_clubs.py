from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from django.test import RequestFactory, TestCase

from npl.mcp_app.services import ClubDirectory
from npl.models import Contract, Owner, Player, Team, Transaction
from npl.transactions.catalog import KINDS
from npl.transactions.clubs import deal_label, franchise_number, retire_duplicate_franchises, tab_id_for, team_for_label
from npl.utils import build_context
from npl.views import team_detail
from npl.transactions.pending import DEPARTURE_KINDS, DEPARTURE_MARKS, FORTY_MAN_DROPS
from npl.management.commands.initial_load_transactions import parse_transaction_row


class FranchiseNumberTests(TestCase):
    def test_current_and_former_names_share_a_number(self):
        self.assertEqual(franchise_number("Lion King"), 6)
        self.assertEqual(franchise_number("King"), 6)
        self.assertEqual(franchise_number("Hyperjets"), 5)
        self.assertEqual(franchise_number("Dockhounds"), 5)
        self.assertEqual(franchise_number("Absolute Sickos"), 8)
        self.assertEqual(franchise_number("Rats"), 8)
        self.assertEqual(franchise_number("Ryne"), 11)
        self.assertEqual(franchise_number("Chicago Orphans"), 11)
        self.assertEqual(franchise_number("Defenestrations"), 13)
        self.assertEqual(franchise_number("Rabbits"), 13)
        self.assertEqual(franchise_number("Nuremberg, GmbH"), 13)
        self.assertEqual(franchise_number("Qualis"), 16)
        self.assertEqual(franchise_number("Rats #8"), 8)

    def test_blank_and_non_clubs_do_not_match(self):
        self.assertIsNone(franchise_number("-"))
        self.assertIsNone(franchise_number("PHI"))
        self.assertIsNone(franchise_number("Gatherers"))

    def test_tab_id_uses_the_current_nickname(self):
        self.assertEqual(tab_id_for(13), "GmbH #13")
        self.assertEqual(tab_id_for(8), "Rats #8")

    def test_deal_label_is_the_nickname_and_number(self):
        stored = Team(short_name="Tobacconists", full_name="Durham Tobacconists", tab_id="Tobacconists #15")
        self.assertEqual(deal_label(stored), "Tobacconists #15")
        bare = Team(short_name="Tobacconists", full_name="Durham Tobacconists", tab_id="")
        self.assertEqual(deal_label(bare), "Tobacconists #15")


class DuplicateFranchiseTests(TestCase):
    def test_sickos_is_retired_and_rats_keeps_the_number(self):
        rats = Team.objects.create(full_name="Rats", short_name="Rats", abbreviation="RAT", tab_id="Rats #8")
        sickos = Team.objects.create(
            full_name="Absolute Sickos", short_name="Sickos", abbreviation="SCK", tab_id="Rats #8"
        )
        bulldog = Team.objects.create(
            full_name="Los Angeles Bulldog", short_name="Bulldog", abbreviation="DOG", tab_id="Bulldog #18"
        )
        owner = Owner.objects.create(name="Rats Owner")
        sickos.owners.add(owner)
        player = Player.objects.create(mlb_id="800008", name="Petty, Chase", team=sickos)
        Contract.objects.create(player=player, team=sickos, total_years=1, total_amount=780000)

        retired = retire_duplicate_franchises()

        rats.refresh_from_db()
        sickos.refresh_from_db()
        bulldog.refresh_from_db()
        player.refresh_from_db()
        self.assertEqual([team.pk for team in retired], [sickos.pk])
        self.assertTrue(rats.active)
        self.assertEqual(rats.tab_id, "Rats #8")
        self.assertFalse(sickos.active)
        self.assertEqual(sickos.tab_id, "")
        self.assertTrue(bulldog.active)
        self.assertEqual(bulldog.tab_id, "Bulldog #18")
        self.assertEqual(player.team_id, rats.id)
        self.assertEqual(Contract.objects.get(player=player).team_id, rats.id)
        self.assertTrue(rats.owners.filter(pk=owner.pk).exists())
        self.assertFalse(sickos.owners.exists())
        self.assertEqual(team_for_label("Absolute Sickos").pk, rats.pk)
        self.assertEqual(team_for_label("Sickos").pk, rats.pk)
        directory = ClubDirectory()
        self.assertEqual(directory.resolve(None, "Sickos").pk, rats.pk)
        self.assertEqual(directory.resolve(None, "Bulldog #18").pk, bulldog.pk)

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        names = [team.short_name for team in build_context(request)["all_teams"]]
        self.assertIn("Rats", names)
        self.assertNotIn("Sickos", names)
        with self.assertRaises(Http404):
            team_detail(request, "Sickos")


class TransactionSheetRowTests(TestCase):
    def test_trade_row_keeps_cash_and_the_other_club(self):
        payload = parse_transaction_row(
            ["10/13/2025", "Valkyries", "Cash Reserves", "-", "-", "Trade", "Speedsters", "$750,000"]
        )
        self.assertEqual(payload["raw_team"], "Valkyries")
        self.assertEqual(payload["raw_acquiring_team"], "Speedsters")
        self.assertEqual(payload["cash_considerations"], 750000)
        self.assertIsNone(payload["mlb_id"])
        self.assertTrue(payload["is_archive_transaction"])

    def test_header_and_note_rows_are_skipped(self):
        self.assertIsNone(parse_transaction_row(["Date", "Club", "Player", "SSID", "MLBID", "Transaction"]))
        self.assertIsNone(parse_transaction_row(["Seasonal Transactions"]))

    def test_dash_acquiring_club_is_empty(self):
        payload = parse_transaction_row(
            ["1/6/2025", "Defenestrations", "Dahl, David", "-", "621311", "Release", "-", ""]
        )
        self.assertEqual(payload["raw_acquiring_team"], "")
        self.assertEqual(payload["mlb_id"], "621311")

    def test_historical_name_links_the_franchise(self):
        Team.objects.create(full_name="Nuremberg GmbH", short_name="GmbH", tab_id="GmbH #13")
        transaction = Transaction(
            raw_date="3/3/2025",
            raw_team="Rabbits",
            raw_player="Draft Pick",
            raw_transaction_type="Trade",
            raw_acquiring_team="Defenestrations",
        )
        transaction.save()
        transaction.refresh_from_db()
        self.assertEqual(transaction.team.tab_id, "GmbH #13")
        self.assertEqual(transaction.acquiring_team.tab_id, "GmbH #13")


class ContractAmnestyTests(TestCase):
    def test_amnesty_drops_the_player_and_voids_the_contract(self):
        self.assertIn("voided", KINDS["contract_amnesty"]["effect"].lower())
        self.assertIn("without penalty", KINDS["contract_amnesty"]["effect"].lower())
        self.assertIn("contract_amnesty", FORTY_MAN_DROPS)
        self.assertIn("contract_amnesty", DEPARTURE_KINDS)
        self.assertEqual(set(DEPARTURE_MARKS), set(DEPARTURE_KINDS))
        self.assertEqual(DEPARTURE_MARKS["non_tender"], "nt")
