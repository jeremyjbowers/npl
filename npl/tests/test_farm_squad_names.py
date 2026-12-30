"""Harvest farm squad names and show them on the club roster."""

from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from npl.models import Player, Team


GUYS_TAB = [
    ["", "TRIPLE-A JANET'S VOID"],
    ["1", "Avila, Luinder"],
    ["", "DOUBLE-A MINDY ST. CLAIRE'S BACKGROUND"],
    ["", "SINGLE-A MUSEUM OF HUMAN MISERY"],
    ["", "FINANCIALS"],
    ["", "AAA AB/IP Penalty"],
]

ROPES_TAB = [
    ["", "TRIPLE-A"],
    ["", "DOUBLE-A"],
    ["", "SINGLE-A"],
]


class HarvestFarmSquadNamesTests(TestCase):
    def setUp(self):
        self.guys = Team.objects.create(
            full_name="Bad Guys",
            short_name="Guys",
            abbreviation="GUY",
            tab_id="Guys #21",
            cash=1_000_000,
        )
        self.ropes = Team.objects.create(
            full_name="Frozen Ropes",
            short_name="Ropes",
            abbreviation="ROP",
            tab_id="Ropes #19",
        )
        self.player = Player.objects.create(
            mlb_id="679883",
            name="Luinder Avila",
            last_name="Avila",
            team=self.guys,
            roster_doubleA=True,
        )

    def _sheet(self, _sheet_id, sheet_range, value_cutoff=None):
        if sheet_range.startswith("Guys #21"):
            return GUYS_TAB
        if sheet_range.startswith("Ropes #19"):
            return ROPES_TAB
        return None

    def test_preview_does_not_write_and_confirm_stores_only_the_names(self):
        with patch("npl.management.commands.harvest_farm_squad_names.utils.get_sheet", self._sheet):
            preview = StringIO()
            call_command("harvest_farm_squad_names", stdout=preview)
            self.guys.refresh_from_db()
            self.assertIsNone(self.guys.triple_a_name)
            self.assertIn("JANET'S VOID", preview.getvalue())
            self.assertIn("Missing: AAA, AA, A", preview.getvalue())
            self.assertIn("Pass --confirm", preview.getvalue())

            out = StringIO()
            call_command("harvest_farm_squad_names", "--confirm", stdout=out)

        self.guys.refresh_from_db()
        self.ropes.refresh_from_db()
        self.player.refresh_from_db()
        self.assertEqual(self.guys.triple_a_name, "JANET'S VOID")
        self.assertEqual(self.guys.double_a_name, "MINDY ST. CLAIRE'S BACKGROUND")
        self.assertEqual(self.guys.single_a_name, "MUSEUM OF HUMAN MISERY")
        self.assertIsNone(self.ropes.triple_a_name)
        self.assertIsNone(self.ropes.double_a_name)
        self.assertIsNone(self.ropes.single_a_name)
        self.assertEqual(self.guys.cash, 1_000_000)
        self.assertEqual(self.player.team_id, self.guys.id)
        self.assertTrue(self.player.roster_doubleA)
        self.assertIn("Wrote names for 1 clubs.", out.getvalue())

    def test_confirm_does_not_overwrite_a_name_already_stored(self):
        self.guys.triple_a_name = "Peachtree Piners"
        self.guys.save(update_fields=["triple_a_name"])
        with patch("npl.management.commands.harvest_farm_squad_names.utils.get_sheet", self._sheet):
            call_command("harvest_farm_squad_names", "--confirm", stdout=StringIO())
        self.guys.refresh_from_db()
        self.assertEqual(self.guys.triple_a_name, "Peachtree Piners")
        self.assertEqual(self.guys.double_a_name, "MINDY ST. CLAIRE'S BACKGROUND")

    def test_from_dir_reads_a_local_csv_and_does_not_touch_players(self):
        with TemporaryDirectory() as tmp:
            Path(tmp, "Guys #21.csv").write_text(
                "\n".join(",".join(row) for row in GUYS_TAB),
                encoding="utf-8",
            )
            call_command(
                "harvest_farm_squad_names",
                "--from-dir",
                tmp,
                "--confirm",
                stdout=StringIO(),
            )
        self.guys.refresh_from_db()
        self.player.refresh_from_db()
        self.assertEqual(self.guys.triple_a_name, "JANET'S VOID")
        self.assertEqual(self.player.team_id, self.guys.id)

    def test_an_old_tab_id_falls_back_to_the_current_franchise_tab(self):
        prague = Team.objects.create(
            full_name="Defenestrations of Prague",
            short_name="Prague",
            abbreviation="PRG",
            tab_id="Defenestrations #13",
        )

        def sheet(_sheet_id, sheet_range, value_cutoff=None):
            if sheet_range.startswith("GmbH #13"):
                return [
                    ["", "TRIPLE-A Neckarsulm Vorsprung"],
                    ["", "DOUBLE-A Nürburgring Silver Arrows"],
                    ["", "SINGLE-A Heilsbronn Clockwork Knights"],
                ]
            return None

        with patch("npl.management.commands.harvest_farm_squad_names.utils.get_sheet", sheet):
            call_command("harvest_farm_squad_names", "--confirm", stdout=StringIO())
        prague.refresh_from_db()
        self.assertEqual(prague.triple_a_name, "Neckarsulm Vorsprung")
        self.assertEqual(prague.tab_id, "Defenestrations #13")


class FarmSquadNamePageTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(
            full_name="Bad Guys",
            short_name="Guys",
            abbreviation="GUY",
            triple_a_name="Janet's Void",
            double_a_name="Mindy St. Claire's Background",
            single_a_name="Museum of Human Misery",
        )
        Player.objects.create(
            mlb_id="1",
            name="Young Catcher",
            last_name="Young",
            simple_position="C",
            team=self.team,
            roster_tripleA=True,
        )
        Player.objects.create(
            mlb_id="2",
            name="Optioned Pitcher",
            last_name="Adams",
            simple_position="P",
            team=self.team,
            roster_40man=True,
            roster_tripleA=True,
            roster_tripleA_option=True,
        )
        Player.objects.create(
            mlb_id="3",
            name="Jesus Baez",
            last_name="Baez",
            simple_position="SS",
            team=self.team,
            roster_doubleA=True,
        )
        Player.objects.create(
            mlb_id="4",
            name="Franklin Arias",
            last_name="Arias",
            simple_position="SS",
            team=self.team,
            roster_singleA=True,
        )
        user = get_user_model().objects.create_user(
            email="reader@example.com", password="secret"
        )
        self.client.force_login(user)

    def test_roster_sections_show_the_squad_names_and_the_level(self):
        page = self.client.get("/teams/guys/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Janet&#x27;s Void (AAA)")
        self.assertContains(page, "Janet&#x27;s Void (AAA, on option)")
        self.assertContains(page, "Mindy St. Claire&#x27;s Background (AA)")
        self.assertContains(page, "Museum of Human Misery (A)")
        self.assertContains(page, "Young Catcher")
        self.assertNotContains(page, "harvest")
        self.assertNotContains(page, "roster sheet")

    def test_a_club_without_stored_names_keeps_the_level_titles(self):
        self.team.triple_a_name = None
        self.team.double_a_name = None
        self.team.single_a_name = None
        self.team.save()
        page = self.client.get("/teams/guys/")
        self.assertContains(page, "AAA Roster")
        self.assertContains(page, "AA Roster")
        self.assertContains(page, "A Roster")
        self.assertNotContains(page, "Janet&#x27;s Void")


class FarmSquadNameAdminTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(
            full_name="Atlanta Outkasts",
            short_name="Outkasts",
            abbreviation="ATL",
            triple_a_name="Janet's Void",
            double_a_name="Mindy St. Claire's Background",
            single_a_name="Museum of Human Misery",
        )
        Player.objects.create(
            mlb_id="9",
            name="Jesus Baez",
            last_name="Baez",
            simple_position="SS",
            team=self.team,
            roster_doubleA=True,
        )
        self.staff = get_user_model().objects.create_user(
            email="staff-farm@example.com",
            password="secret",
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(self.staff)

    def test_team_admin_lists_and_edits_the_farm_names(self):
        listing = self.client.get("/admin/npl/team/")
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "Janet")
        change = self.client.get(f"/admin/npl/team/{self.team.pk}/change/")
        self.assertEqual(change.status_code, 200)
        self.assertContains(change, "Farm clubs")
        self.assertContains(change, 'name="triple_a_name"')
        self.assertContains(change, 'name="double_a_name"')
        self.assertContains(change, 'name="single_a_name"')

        saved = self.client.post(
            f"/admin/npl/team/{self.team.pk}/change/",
            {
                "active": "on",
                "full_name": "Atlanta Outkasts",
                "short_name": "Outkasts",
                "abbreviation": "ATL",
                "triple_a_name": "Peachtree Piners",
                "double_a_name": "Decatur Drifters",
                "single_a_name": "East Point Express",
                "can_transact": "on",
                "_save": "Save",
            },
        )
        self.assertEqual(saved.status_code, 302)
        self.team.refresh_from_db()
        self.assertEqual(self.team.triple_a_name, "Peachtree Piners")
        self.assertEqual(self.team.double_a_name, "Decatur Drifters")
        self.assertEqual(self.team.single_a_name, "East Point Express")

        reader = get_user_model().objects.create_user(
            email="reader-farm@example.com", password="secret"
        )
        self.client.force_login(reader)
        page = self.client.get("/teams/outkasts/")
        self.assertContains(page, "Decatur Drifters (AA)")
        self.assertNotContains(page, "Mindy St. Claire")
