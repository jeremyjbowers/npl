"""The Free Agents page lists unowned players on a 40-man or who have debuted in MLB."""

import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.free_agent_pool import (
    free_agent_players,
    free_agent_sections,
    last_completed_season,
    milb_sections,
    minor_league_players,
    tab_counts,
    window_start,
)
from npl.models import LeagueSettings, Player, PlayerStatSeason, Season, Team, Transaction, TransactionType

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

    def test_mlb_sections_split_on_recent_npl_transactions(self):
        turner = _player(
            "607208", "Trea Turner", service_time=Decimal("9.159"), mls_time="9.159",
            options=99, sta="QO", mlb_org="PHI", position="SS", birthdate=datetime.date(1993, 6, 30),
        )
        _line(turner, self.last)
        kind = TransactionType.objects.create(transaction_type="Release")
        Transaction.objects.create(date=datetime.date(2026, 12, 28), player=turner, team=self.club, transaction_type=kind)
        old = _player("700002", "Old Move", fg_is_mlb40man=True)
        Transaction.objects.create(date=datetime.date(2024, 7, 1), player=old, team=self.club)
        _player("700001", "Forty Man", fg_is_mlb40man=True)
        recent, quiet = free_agent_sections()
        self.assertEqual([row["mlb_id"] for row in recent["players"]], ["607208"])
        self.assertEqual([row["mlb_id"] for row in quiet["players"]], ["700001", "700002"])
        row = recent["players"][0]
        cells = {column["label"]: cell for column, cell in zip(recent["columns"], row["cells"])}
        self.assertEqual(cells["Player"]["href"], "/players/607208/")
        self.assertEqual(cells["MLS"]["text"], "9.159")
        self.assertTrue(cells["OPT"]["red"])
        self.assertEqual(cells["STA"]["text"], "QO")
        self.assertEqual(cells["Last MLB"]["text"], "2026")
        self.assertEqual(cells["Former Team"]["text"], "Outkasts")
        self.assertEqual(cells["Former Team"]["href"], "/teams/outkasts/")
        self.assertEqual(cells["Last NPL move"]["text"], "12/28/26 Release (Outkasts)")
        self.assertEqual(cells["Last NPL move"]["sort"], "2026-12-28")
        self.assertEqual(row["club"], "Outkasts")
        self.assertEqual(row["pos"], "SS")
        self.assertEqual(row["org"], "PHI")
        self.assertTrue(row["age"].isdigit())
        old_cells = {column["label"]: cell for column, cell in zip(quiet["columns"], quiet["players"][1]["cells"])}
        self.assertEqual(old_cells["40"]["text"], "Y")
        self.assertEqual(old_cells["Former Team"]["text"], "Outkasts")

    def test_the_window_starts_with_the_previous_league_year(self):
        self.assertEqual(window_start(), datetime.date(2025, 10, 1))
        Season.objects.create(year=2026, year_start=datetime.date(2025, 11, 16))
        self.assertEqual(window_start(), datetime.date(2025, 11, 16))

    def test_npl_service_time_alone_puts_a_player_on_the_mlb_tab(self):
        npl_only = _player("700040", "Npl Service", mls_time="0.045")
        _line(npl_only, self.last, classification="2-milb")
        zero = _player("700041", "Zero Service", mls_time="0.000", service_time=Decimal("0"))
        _line(zero, self.last, classification="2-milb")
        self.assertEqual(self._ids(), {"700040"})
        self.assertEqual(set(minor_league_players().values_list("mlb_id", flat=True)), {"700041"})

    def test_the_milb_tab_lists_draftable_unowned_players(self):
        prospect = _player("700050", "Never Debuted", mlb_org="SEA", position="SS")
        _line(prospect, self.last, classification="2-milb")
        released = _player("700051", "Released Prospect", mlb_org="NYY")
        _line(released, self.last, classification="2-milb")
        Transaction.objects.create(date=datetime.date(2026, 12, 7), player=released, team=self.club)
        stale = _player("700052", "Long Gone")
        _line(stale, self.last - 4, classification="2-milb")
        forty = _player("700053", "Forty Prospect", fg_is_mlb40man=True)
        _line(forty, self.last, classification="2-milb")
        debuted = _player("700054", "Cup Of Coffee", has_appeared_in_majors=True)
        _line(debuted, self.last, classification="2-milb")
        owned = _player("700055", "Owned Prospect", is_owned=True, team=self.club)
        _line(owned, self.last, classification="2-milb")
        self.assertEqual(
            set(minor_league_players().values_list("mlb_id", flat=True)), {"700050", "700051"}
        )
        recent, quiet = milb_sections()
        self.assertEqual([row["mlb_id"] for row in recent["players"]], ["700051"])
        self.assertEqual([row["mlb_id"] for row in quiet["players"]], ["700050"])
        cells = {column["label"]: cell for column, cell in zip(quiet["columns"], quiet["players"][0]["cells"])}
        self.assertEqual(cells["Org"]["text"], "SEA")
        self.assertEqual(cells["Last season"]["text"], "2026")
        self.assertEqual(tab_counts(), {"mlb": 2, "milb": 2})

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
        self.assertContains(response, "MLB (1)")
        self.assertContains(response, "MiLB (0)")
        self.assertContains(response, "No NPL transactions since 10/1/25 (<span class=\"fa-shown\">1</span>", html=False)
        self.assertContains(response, 'href="/players/673357/"')
        self.assertContains(response, "Luis Robert")
        self.assertContains(response, "2024 to 2026")
        self.assertContains(response, "scroll-margin-top: 8rem")

    def test_the_milb_tab_has_its_own_pool_and_filters(self):
        prospect = _player("700060", "Some Prospect", mlb_org="SEA", position="SS/2B")
        _line(prospect, 2026, classification="2-milb")
        response = self.client.get("/free-agents/?tab=milb")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-current="page">MiLB (1)')
        self.assertContains(response, 'href="/players/700060/"')
        self.assertNotContains(response, 'href="/players/673357/"')
        self.assertContains(response, '<option value="SEA">SEA</option>', html=True)
        self.assertContains(response, '<option value="2B">2B</option>', html=True)
        self.assertNotContains(response, 'name="forty"')
        self.assertContains(response, 'data-type="date"')

    def test_an_unknown_tab_falls_back_to_mlb(self):
        response = self.client.get("/free-agents/?tab=nope")
        self.assertContains(response, 'aria-current="page">MLB (1)')
        self.assertContains(response, 'name="forty"')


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
