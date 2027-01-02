"""NPL service time for unowned players: the sheet import and the page's MLS cell."""

import datetime
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from npl import free_agent_mls
from npl.free_agent_pool import free_agent_sections
from npl.free_agents import parse_free_agent_sheet
from npl.models import LeagueSettings, Player, PlayerStatSeason, Team, Transaction

ROWS = [
    ["NPL FREE AGENTS"],
    ["2027 MLB FA"],
    ["(players who entered FA in 2027)"],
    ["Player", "SS#", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", "Former Team"],
    ["Wilson, Justin", "1", "458677", "LHP", "BOS", "9.007", "99", "", ""],
    ["Pannone, Thomas", "2", "623381", "LHP", "MIL", "2021", "3", "", ""],
    ["Krook, Matt", "3", "640454", "LHP", "WSH", "2020.000", "3", "", ""],
    ["Flores, Wilmer", "4", "527038", "1B", "SF", "11.113", "99", "", ""],
    ["Old, Owned", "5", "700100", "P", "SF", "3.000", "3", "", ""],
    ["Ozuna, Marcell", "6", "542303", "DH", "PIT", "12.075", "99", "", ""],
]


def _player(mlb_id, name, **fields):
    first, last = name.split(" ", 1)
    return Player.objects.create(mlb_id=mlb_id, name=name, first_name=first, last_name=last, **fields)


class ParseMlsTests(TestCase):
    def test_decimals_years_and_junk(self):
        self.assertEqual(free_agent_mls.parse_mls("9.007"), ("mls", "9.007"))
        self.assertEqual(free_agent_mls.parse_mls("0.000"), ("mls", "0.000"))
        self.assertEqual(free_agent_mls.parse_mls("8.04"), ("mls", "8.040"))
        self.assertEqual(free_agent_mls.parse_mls("2021"), ("year", "2021"))
        self.assertEqual(free_agent_mls.parse_mls("2020.000"), ("year", "2020"))
        self.assertEqual(free_agent_mls.parse_mls(""), (None, ""))
        self.assertEqual(free_agent_mls.parse_mls("x.y"), (None, ""))


class FormatMlsTests(TestCase):
    def test_days_always_have_three_digits(self):
        from npl.service_time import format_mls

        self.assertEqual(format_mls("9.09"), "9.090")
        self.assertEqual(format_mls("16.1"), "16.100")
        self.assertEqual(format_mls("0.001"), "0.001")
        self.assertEqual(format_mls("8.040"), "8.040")
        self.assertEqual(format_mls("2027"), "2027")
        self.assertEqual(format_mls(""), "")


class ImportTests(TestCase):
    def setUp(self):
        LeagueSettings.objects.update_or_create(pk=1, defaults={"league_year": 2027})
        self.club = Team.objects.create(full_name="The Outkasts", short_name="Outkasts", abbreviation="OUT")
        self.payload = parse_free_agent_sheet(ROWS)
        self.wilson = _player("458677", "Justin Wilson", has_appeared_in_majors=True)
        self.pannone = _player("623381", "Thomas Pannone", has_appeared_in_majors=True)
        self.krook = _player("640454", "Matt Krook", has_appeared_in_majors=True)
        self.flores = _player("527038", "Wilmer Flores", mls_time="11.100", service_time=Decimal("11.100"))
        self.ozuna = _player("542303", "Marcell Ozuna", mls_time="11.1", service_time=Decimal("11.100"))
        self.owned = _player("700100", "Owned Old", is_owned=True, team=self.club)
        self.marte = _player("516782", "Starling Marte", has_appeared_in_majors=True)
        Transaction.objects.create(date=datetime.date(2025, 2, 3), player=self.marte, acquiring_team=self.club)
        self.irvin = _player("608344", "Cole Irvin", has_appeared_in_majors=True)
        for player in (self.marte, self.irvin):
            PlayerStatSeason.objects.create(
                player=player, season=2026, classification="1-mlb", hit_stats={"pa": 10}
            )
        # Off the MLB tab (no recent line): not reported.
        _player("600001", "Long Gone", has_appeared_in_majors=True)

    def test_plan_fills_blanks_only_and_splits_the_rest(self):
        result = free_agent_mls.plan(self.payload)
        self.assertEqual([(p.mlb_id, v) for p, v in result["fills"]], [("458677", "9.007")])
        self.assertEqual(
            sorted((p.mlb_id, v) for p, v in result["years"]), [("623381", "2021"), ("640454", "2020")]
        )
        self.assertEqual([p.mlb_id for p in result["leftovers"]], ["516782"])
        self.assertEqual([p.mlb_id for p in result["never_npl"]], ["608344"])
        self.assertNotIn("527038", [p.mlb_id for p in result["never_npl"]])

    def test_apply_writes_service_and_years(self):
        free_agent_mls.apply(free_agent_mls.plan(self.payload))
        self.wilson.refresh_from_db()
        self.assertEqual(self.wilson.mls_time, "9.007")
        self.assertEqual(self.wilson.service_time, Decimal("9.007"))
        self.assertTrue(self.wilson.five_plus_service)
        self.pannone.refresh_from_db()
        self.assertEqual(self.pannone.mls_year, "2021")
        self.assertIsNone(self.pannone.mls_time)
        self.owned.refresh_from_db()
        self.assertIsNone(self.owned.mls_time)
        self.ozuna.refresh_from_db()
        self.assertEqual(self.ozuna.mls_time, "12.075")
        self.assertEqual(self.ozuna.service_time, Decimal("12.075"))
        # The sheet has Flores at 11.113, more than the site's 11.100, so it wins.
        self.flores.refresh_from_db()
        self.assertEqual(self.flores.mls_time, "11.113")

    def test_the_command_is_a_dry_run_without_confirm(self):
        out = StringIO()
        with patch("npl.free_agents.load_free_agent_sheet", return_value=self.payload):
            call_command("import_free_agent_mls", stdout=out)
        self.wilson.refresh_from_db()
        self.assertIsNone(self.wilson.mls_time)
        text = out.getvalue()
        self.assertIn("Starling Marte (516782)", text)
        self.assertTrue(text.rstrip().splitlines()[-1].startswith("Would fill: MLS 1, MLS year 2, x.xxx format 0, raised to the sheet 2."))
        with patch("npl.free_agents.load_free_agent_sheet", return_value=self.payload):
            call_command("import_free_agent_mls", "--confirm", stdout=StringIO())
        self.wilson.refresh_from_db()
        self.assertEqual(self.wilson.mls_time, "9.007")


class MlsCellTests(TestCase):
    def setUp(self):
        LeagueSettings.objects.update_or_create(pk=1, defaults={"league_year": 2027})
        self.club = Team.objects.create(full_name="The Outkasts", short_name="Outkasts", abbreviation="OUT")

    def _mls(self):
        cells = {}
        for section in free_agent_sections():
            labels = [column["label"] for column in section["columns"]]
            for row in section["players"]:
                cells[row["mlb_id"]] = row["cells"][labels.index("MLS")]["text"]
        return cells

    def test_blank_mls_shows_zero_only_without_an_npl_history(self):
        _player("800001", "Has Mls", fg_is_mlb40man=True, mls_time="4.050")
        _player("800002", "Has Year", fg_is_mlb40man=True, mls_year="2024")
        _player("800003", "Never Npl", fg_is_mlb40man=True)
        vet = _player("800004", "Npl Vet", fg_is_mlb40man=True)
        Transaction.objects.create(date=datetime.date(2025, 2, 3), player=vet, acquiring_team=self.club)
        _player("800005", "Rostered Once", fg_is_mlb40man=True, has_been_rostered=True)
        _player("800006", "Short Days", fg_is_mlb40man=True, mls_time="9.09")
        self.assertEqual(
            self._mls(),
            {"800001": "4.050", "800002": "0.000", "800003": "0.000", "800004": "", "800005": "", "800006": "9.090"},
        )


class RaiseTests(TestCase):
    def test_only_a_larger_sheet_figure_wins_and_short_ones_are_padded(self):
        LeagueSettings.objects.update_or_create(pk=1, defaults={"league_year": 2027})
        rows = ROWS[:4] + [
            ["Up, Goes", "1", "900001", "P", "SF", "17.082", "99", "", ""],
            ["Down, Never", "2", "900002", "P", "SF", "3.010", "99", "", ""],
        ]
        up = _player("900001", "Goes Up", mls_time="16.1")
        down = _player("900002", "Never Down", mls_time="3.5")
        short = _player("900003", "Short Only", mls_time="2.02")
        free_agent_mls.apply(free_agent_mls.plan(parse_free_agent_sheet(rows)))
        for player, value in ((up, "17.082"), (down, "3.500"), (short, "2.020")):
            player.refresh_from_db()
            self.assertEqual(player.mls_time, value)
        self.assertEqual(free_agent_mls.mls_key("9.09"), (9, 90))
