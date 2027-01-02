"""The Stats tab: season tabs and a MLB / NPL sim / projections selector."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl import team_stats
from npl.models import LeagueSettings, Player, PlayerStatSeason, Team


class TeamStatsTabTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR")
        self.other = Team.objects.create(full_name="Boise Bears", short_name="Bears", abbreviation="BOI")
        self.bat = Player.objects.create(mlb_id="1001", team=self.team, first_name="Sam", last_name="Basallo", position="C")
        self.arm = Player.objects.create(mlb_id="1002", team=self.team, first_name="Ted", last_name="Taira", position="P")
        self.gone = Player.objects.create(mlb_id="1003", team=self.other, first_name="Ex", last_name="Durham", position="1B")
        user = get_user_model().objects.create_user(email="stats@example.com", password="secret")
        self.client.force_login(user)

    def hit(self, player, year, classification, pa, **extra):
        return PlayerStatSeason.objects.create(
            player=player, season=year, classification=classification,
            hit_stats={"pa": pa, "ab": pa - 10, "h": 40, "hr": 9, "avg": 0.251, "obp": 0.32, "slg": 0.44, "wrc_plus": 112, "war": 1.84, **extra},
        )

    def pitch(self, player, year, classification, ip, **extra):
        return PlayerStatSeason.objects.create(
            player=player, season=year, classification=classification,
            pitch_stats={"g": 30, "gs": 30, "ip": ip, "so": 180, "bb": 50, "era": 3.41, "fip": 3.6, "war": 3.2, **extra},
        )

    def test_mlb_is_the_default_and_opens_on_the_latest_season(self):
        self.hit(self.bat, 2025, "1-mlb", 300)
        self.hit(self.bat, 2026, "1-mlb", 512)
        self.pitch(self.arm, 2026, "1-mlb", "180.1")
        self.hit(self.gone, 2026, "1-mlb", 600)
        page = self.client.get("/teams/tobacconists/stats/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'aria-current="page">Stats</a>')
        self.assertEqual(page.context["stats_source"], "mlb")
        self.assertEqual(page.context["stats_years"], [2025, 2026])
        self.assertEqual(page.context["stats_year"], 2026)
        self.assertContains(page, "Sam Basallo")
        self.assertContains(page, "512")
        self.assertContains(page, "Ted Taira")
        self.assertContains(page, "180.1")
        self.assertContains(page, ">3.41<")
        self.assertNotContains(page, "Ex Durham")
        older = self.client.get("/teams/tobacconists/stats/?source=mlb&year=2025")
        self.assertContains(older, ">300<")

    def test_a_status_only_season_gets_no_tab(self):
        self.hit(self.bat, 2026, "1-mlb", 512)
        PlayerStatSeason.objects.create(player=self.bat, season=2027, classification="1-mlb", roster_status="MLB")
        page = self.client.get("/teams/tobacconists/stats/")
        self.assertEqual(page.context["stats_years"], [2026])
        self.assertEqual(page.context["stats_year"], 2026)

    def test_projections_pick_a_system_and_round_counting_stats(self):
        self.hit(self.bat, 2027, "7-steamer", 401.6, hr=17.4)
        self.hit(self.bat, 2027, "8-oopsy", 455.2)
        page = self.client.get("/teams/tobacconists/stats/?source=proj")
        self.assertEqual(page.context["stats_system"], "steamer")
        self.assertEqual([s["key"] for s in page.context["stats_systems"]], ["steamer", "oopsy"])
        self.assertContains(page, "Steamer projections")
        self.assertContains(page, ">402<")
        self.assertContains(page, ">17<")
        oopsy = self.client.get("/teams/tobacconists/stats/?source=proj&system=oopsy")
        self.assertContains(oopsy, ">455<")

    def test_ulmg_sim_lines_never_show(self):
        self.hit(self.bat, 2026, "6-ulmg", 999)
        page = self.client.get("/teams/tobacconists/stats/")
        self.assertNotContains(page, "999")
        self.assertContains(page, "No stat lines are loaded")

    def test_sim_tab_waits_for_the_league_year(self):
        page = self.client.get("/teams/tobacconists/stats/?source=sim")
        year = LeagueSettings.year()
        self.assertEqual(page.context["stats_year"], year)
        self.assertContains(page, f"NPL sim stats for {year} will show here once games are played.")

    def test_a_pitchers_stray_hitting_line_is_left_out(self):
        line = self.pitch(self.arm, 2026, "1-mlb", "50.0")
        line.hit_stats = {"pa": 3, "ab": 3, "h": 1}
        line.save()
        data = team_stats.build(self.team, "mlb")
        self.assertEqual(data["stats_hitters"]["rows"], [])
        self.assertEqual(len(data["stats_pitchers"]["rows"]), 1)

    def test_columns_nobody_fills_are_dropped(self):
        self.hit(self.bat, 2026, "1-mlb", 400)
        labels = [c["label"] for c in team_stats.build(self.team, "mlb")["stats_hitters"]["columns"]]
        self.assertIn("wRC+", labels)
        self.assertNotIn("xwOBA", labels)

    def test_format_cell(self):
        self.assertEqual(team_stats.format_cell(0.2514, "rate3")["text"], ".251")
        self.assertEqual(team_stats.format_cell(None, "rate3")["text"], "—")
        self.assertEqual(team_stats.format_cell("180.2", "ip")["sort"], 180 + 2 / 3)


class StatDisplayTests(TestCase):
    def test_filters(self):
        from npl.templatetags.npl_tags import innings, whole

        self.assertEqual(whole(42.4687), "42")
        self.assertEqual(whole(647.6), "648")
        self.assertEqual(whole(None), "—")
        self.assertEqual(innings(180.333), "180.3")
        self.assertEqual(innings("56.0"), "56.0")

    def test_player_page_rounds_projection_lines(self):
        player = Player.objects.create(mlb_id="2001", first_name="Pat", last_name="Proj", position="P")
        PlayerStatSeason.objects.create(
            player=player, season=2027, classification="7-steamer",
            hit_stats={"pa": 120.6, "ab": 110.2, "h": 30.1, "hr": 4.6, "sb": 1.2},
            pitch_stats={"g": 31.4, "gs": 30.6, "ip": 181.333, "so": 190.2, "bb": 50.5, "h": 160.1, "hr": 20.2, "era": 3.5},
        )
        user = get_user_model().objects.create_user(email="p@example.com", password="secret")
        self.client.force_login(user)
        page = self.client.get("/players/2001/")
        self.assertContains(page, "<td>121</td>")
        self.assertContains(page, "<td>5</td>")
        self.assertContains(page, "<td>31</td>")
        self.assertContains(page, "<td>181.3</td>")
        self.assertNotContains(page, "181.333")
        self.assertNotContains(page, "4.6<")

    def test_team_tab_ip_has_one_decimal(self):
        self.assertEqual(team_stats.format_cell(181.333, "ip")["text"], "181.3")
        self.assertEqual(team_stats.format_cell("7.2", "ip")["text"], "7.2")
        self.assertEqual(team_stats.format_cell(12.7, "count")["text"], "13")
