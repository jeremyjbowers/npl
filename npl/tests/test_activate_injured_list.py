"""Offseason activation clears injured-list flags without touching the sheet."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from npl.models import InjuredListStint, Player, Team


def _player(mlb_id, name, team, **flags):
    return Player.objects.create(
        mlb_id=mlb_id,
        name=name,
        first_name=name.split()[0],
        last_name=name.split()[-1],
        team=team,
        is_owned=True,
        **flags,
    )


class ActivateInjuredListTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(full_name="Injury Club", short_name="Injury", abbreviation="INJ")
        self.seven = _player("710001", "Seven Day", self.team, roster_7dayIL=True, roster_40man=True)
        self.long = _player("710002", "Long Stint", self.team, roster_56dayIL=True, roster_40man=True)
        self.eos = _player("710003", "Season End", self.team, roster_eosIL=True, roster_40man=True)
        self.healthy = _player("710004", "Still Active", self.team, roster_40man=True)
        self.both = _player(
            "710005",
            "Two Lists",
            self.team,
            roster_7dayIL=True,
            roster_eosIL=True,
            roster_40man=True,
        )
        InjuredListStint.objects.create(player=self.seven, team=self.team, length="7", active_stint=True)
        InjuredListStint.objects.create(player=self.long, team=self.team, length="56", active_stint=True)
        InjuredListStint.objects.create(player=self.long, team=self.team, length="7", active_stint=False)
        InjuredListStint.objects.create(player=self.healthy, team=self.team, length="7", active_stint=True)

    def test_without_confirm_the_list_is_printed_and_nothing_changes(self):
        out = StringIO()
        call_command("activate_injured_list", stdout=out)
        text = out.getvalue()
        self.assertIn("Seven Day (710001) — INJ — 7-DAY INJURED LIST", text)
        self.assertIn("Long Stint (710002) — INJ — 56-DAY INJURED LIST", text)
        self.assertIn("Season End (710003) — INJ — END OF SEASON INJURED LIST", text)
        self.assertIn("Two Lists (710005) — INJ — 7-DAY INJURED LIST, END OF SEASON INJURED LIST", text)
        self.assertNotIn("Still Active", text)
        self.assertIn("Pass --confirm", text)
        self.assertIn("The roster sheet still has these players", text)
        self.assertNotIn("reload_sheets", text)
        self.seven.refresh_from_db()
        self.assertTrue(self.seven.roster_7dayIL)
        self.assertTrue(InjuredListStint.objects.filter(player=self.seven, active_stint=True).exists())

    def test_confirm_clears_the_flags_and_closes_open_stints(self):
        out = StringIO()
        call_command("activate_injured_list", "--confirm", stdout=out)
        text = out.getvalue()
        self.assertIn("Cleared 4 players and closed 2 open injured-list stints.", text)
        for player, flag in (
            (self.seven, "roster_7dayIL"),
            (self.long, "roster_56dayIL"),
            (self.eos, "roster_eosIL"),
            (self.both, "roster_7dayIL"),
        ):
            player.refresh_from_db()
            self.assertFalse(getattr(player, flag))
            self.assertFalse(player.roster_eosIL)
            self.assertEqual(player.player_level, "MLB")
        self.healthy.refresh_from_db()
        self.assertTrue(InjuredListStint.objects.filter(player=self.healthy, active_stint=True).exists())
        self.assertFalse(InjuredListStint.objects.filter(player=self.seven, active_stint=True).exists())
        self.assertFalse(InjuredListStint.objects.filter(player=self.long, active_stint=True).exists())
        self.assertTrue(InjuredListStint.objects.filter(player=self.long, active_stint=False).exists())
