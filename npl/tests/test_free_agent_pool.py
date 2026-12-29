"""The Free Agents page lists unowned players on a 40-man or who have debuted in MLB."""

import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.free_agent_pool import free_agent_players, free_agent_sections, last_completed_season
from npl.models import LeagueSettings, Player, PlayerStatSeason, Team, Transaction

User = get_user_model()


def _player(mlb_id, name, **fields):
    first, last = name.split(" ", 1)
    return Player.objects.create(mlb_id=mlb_id, name=name, first_name=first, last_name=last, **fields)


def _line(player, season, classification="1-mlb", **stats):
    return PlayerStatSeason.objects.create(
        player=player,
        season=season,
        classification=classification,
        hit_stats=stats.get("hit", {"plate_appearances": 100}),
        pitch_stats=stats.get("pitch"),
    )


class FreeAgentPoolTests(TestCase):
    def setUp(self):
        LeagueSettings.objects.update_or_create(pk=1, defaults={"league_year": 2027})
        self.last = last_completed_season()
        self.club = Team.objects.create(full_name="The Outkasts", short_name="Outkasts", abbreviation="OUT")

    def _ids(self):
        return set(free_agent_players().values_list("mlb_id", flat=True))

    def test_the_last_season_follows_the_league_year(self):
        self.assertEqual(self.last, 2026)

    def test_unowned_debuted_and_forty_man_players_are_listed(self):
        turner = _player("607208", "Trea Turner", service_time=Decimal("9.159"), has_appeared_in_majors=True)
        _line(turner, self.last)
        forty = _player("700001", "Forty Man", fg_is_mlb40man=True)
        stats_only = _player("700002", "Stats Only")
        _line(stats_only, self.last)
        self.assertEqual(self._ids(), {"607208", "700001", "700002"})

    def test_owned_undebuted_retired_and_stale_players_are_left_out(self):
        owned = _player("700010", "Owned Guy", is_owned=True, team=self.club, fg_is_mlb40man=True)
        prospect = _player("700011", "Never Debuted")
        _line(prospect, self.last, classification="2-milb")
        old = _player("700012", "Long Retired", has_appeared_in_majors=True, service_time=Decimal("7.030"))
        _line(old, self.last - 5)
        roster_row = _player("700013", "Roster Row Only", has_appeared_in_majors=True)
        PlayerStatSeason.objects.create(player=roster_row, season=self.last, classification="1-mlb")
        retired_flag = _player("700014", "Retired Flag", fg_is_mlb40man=True, roster_retired=True)
        self.assertEqual(self._ids(), set())

    def test_a_debuted_player_with_a_recent_minors_line_is_listed(self):
        hurt = _player("700020", "Back From Surgery", service_time=Decimal("3.100"))
        _line(hurt, self.last - 3)
        _line(hurt, self.last - 1, classification="2-milb")
        self.assertEqual(self._ids(), {"700020"})

    def test_sections_split_on_the_forty_man_and_show_the_former_club(self):
        turner = _player(
            "607208", "Trea Turner", service_time=Decimal("9.159"), mls_time="9.159",
            options=99, sta="QO", mlb_org="PHI", position="SS",
        )
        _line(turner, self.last)
        Transaction.objects.create(date=datetime.date(2026, 12, 28), player=turner, team=self.club)
        _player("700001", "Forty Man", fg_is_mlb40man=True)
        forty, others = free_agent_sections()
        self.assertEqual([row["mlb_id"] for row in forty["players"]], ["700001"])
        row = others["players"][0]
        cells = {column["label"]: cell for column, cell in zip(others["columns"], row["cells"])}
        self.assertEqual(cells["Player"]["href"], "/players/607208/")
        self.assertEqual(cells["MLS"]["text"], "9.159")
        self.assertTrue(cells["OPT"]["red"])
        self.assertEqual(cells["STA"]["text"], "QO")
        self.assertEqual(cells["Last MLB"]["text"], "2026")
        self.assertEqual(cells["Former Team"]["text"], "Outkasts")
        self.assertEqual(cells["Former Team"]["href"], "/teams/outkasts/")

    def test_a_signed_player_drops_off(self):
        player = _player("700030", "Just Signed", fg_is_mlb40man=True)
        self.assertEqual(self._ids(), {"700030"})
        player.is_owned = True
        player.team = self.club
        player.save()
        self.assertEqual(self._ids(), set())


class FreeAgentPageTests(TestCase):
    def setUp(self):
        LeagueSettings.objects.update_or_create(pk=1, defaults={"league_year": 2027})
        self.user = User.objects.create_user(email="fa@example.com", password="secret")
        self.client.force_login(self.user)
        robert = _player("673357", "Luis Robert", service_time=Decimal("5.130"), mls_time="5.130")
        _line(robert, 2026)

    def test_anonymous_visitors_are_sent_to_login(self):
        self.client.logout()
        response = self.client.get("/free-agents/")
        self.assertRedirects(response, "/accounts/login/?next=/free-agents/", fetch_redirect_response=False)

    def test_the_page_lists_site_free_agents_without_the_sheet(self):
        from unittest.mock import patch

        with patch("npl.utils.get_sheet", side_effect=AssertionError("sheet")):
            response = self.client.get("/free-agents/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "On an MLB 40-man (0)")
        self.assertContains(response, "Off the 40-man (1)")
        self.assertContains(response, 'href="/players/673357/"')
        self.assertContains(response, "Luis Robert")
        self.assertContains(response, "2024 to 2026")
        self.assertContains(response, "scroll-margin-top: 8rem")


class CompareFreeAgentSheetTests(TestCase):
    def test_the_report_names_added_and_dropped_players(self):
        from io import StringIO
        from unittest.mock import patch

        from django.core.management import call_command

        from npl.free_agents import parse_free_agent_sheet

        LeagueSettings.objects.update_or_create(pk=1, defaults={"league_year": 2027})
        rows = [
            ["NPL FREE AGENTS"],
            ["2027 MLB FA"],
            ["Player", "SS#", "MLB#", "POS"],
            ["Prospect, Never", "-", "700011", "SS"],
        ]
        _player("700011", "Never Prospect")
        turner = _player("607208", "Trea Turner", service_time=Decimal("9.159"))
        _line(turner, 2026)
        out = StringIO()
        with patch("npl.free_agents.load_free_agent_sheet", return_value=parse_free_agent_sheet(rows)):
            call_command("compare_free_agent_sheet", stdout=out)
        text = out.getvalue()
        self.assertIn("ADDED by the site (not on the sheet): 1", text)
        self.assertIn("Trea Turner (607208", text)
        self.assertIn("2027 MLB FA | has not debuted in MLB: 1", text)
