"""ULMG season rows land on the matching NPL player."""

import datetime
import os
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from npl.defense import card_defense
from npl.models import Player, PlayerStatSeason
from npl.ulmg_import import FETCH_SQL, apply_player, fetch_rows, import_rows, normalize_fielding, stat_lines


def _login(client):
    user = get_user_model().objects.create_user(
        email=f"viewer-{get_user_model().objects.count()}@example.com",
        password="secret",
    )
    client.force_login(user)
    return user


def _row(**overrides):
    base = {
        "player_id": 1,
        "mlbam_id": "592450",
        "fg_id": "15640",
        "current_mlb_org": "NYY",
        "bats": "R",
        "throws": "R",
        "season": 2024,
        "classification": "1-mlb",
        "level": "MLB",
        "hit_stats": None,
        "pitch_stats": None,
        "roster_status": "MLB",
        "role": "Lineup",
        "role_type": "mlb-sl",
        "mlb_org": "NYY",
        "is_mlb40man": True,
        "is_injured": False,
        "is_starter": False,
        "is_bench": False,
        "injury_description": "",
    }
    base.update(overrides)
    return base


class StatLineTests(TestCase):
    def test_hitting_line_uses_npl_keys_and_percent_scale(self):
        lines = stat_lines([
            _row(hit_stats={"pa": 675, "hr": 8, "k_pct": 0.031111111, "bb_pct": 0.05037, "wrc_plus": 104.03, "avg": 0.292}),
        ])
        line = lines["2024_majors_hit"]
        self.assertEqual(line["plate_appearances"], 675)
        self.assertEqual(line["hr"], 8)
        self.assertEqual(line["wrc_plus"], 104)
        self.assertEqual(line["k_pct"], 3.111)
        self.assertEqual(line["level"], "MLB")
        self.assertEqual(line["side"], "hit")

    def test_raw_fangraphs_keys_and_minor_league_level(self):
        lines = stat_lines([
            _row(
                season=2023,
                classification="2-milb",
                level="AAA",
                roster_status="MINORS",
                hit_stats={"PA": 214, "HR": 4, "K%": 0.261, "aLevel": "AAA"},
            ),
        ])
        line = lines["2023_minors_hit"]
        self.assertEqual(line["plate_appearances"], 214)
        self.assertEqual(line["level"], "AAA")
        self.assertEqual(line["k_pct"], 26.1)

    def test_pitching_keeps_innings_and_xera(self):
        lines = stat_lines([
            _row(hit_stats=None, pitch_stats={"g": 32, "ip": 205.1, "so": 255, "xera": 2.88, "k_9": 11.18, "era": 2.59}),
        ])
        line = lines["2024_majors_pitch"]
        self.assertEqual(line["ip"], 205.1)
        self.assertEqual(line["k"], 255)
        self.assertEqual(line["xERA"], 2.88)
        self.assertEqual(line["g"], 32)

    def test_empty_hitting_line_is_skipped(self):
        self.assertEqual(stat_lines([_row(hit_stats={"pa": 0, "hr": 0})]), {})


class ApplyTests(TestCase):
    def setUp(self):
        self.player = Player.objects.create(
            mlb_id="592450",
            name="Aaron Judge",
            first_name="Aaron",
            last_name="Judge",
            fg_id="15640",
            bats="R",
            throws="R",
            stats={"2019_majors_hit": {"year": 2019, "side": "hit", "slug": "2019_majors_hit", "plate_appearances": 1}},
        )

    def test_latest_roster_row_sets_status_and_keeps_older_stats(self):
        rows = [
            _row(
                season=2023,
                classification="2-milb",
                level="AA",
                roster_status="MINORS",
                mlb_org="NYY",
                hit_stats={"pa": 400, "hr": 20, "k_pct": 0.2},
            ),
            _row(
                season=2025,
                level="MLB",
                roster_status="IL-7",
                role="IL",
                role_type="mlb-il",
                is_injured=True,
                is_mlb40man=True,
                injury_description="oblique",
                hit_stats={"pa": 10, "hr": 2, "k_pct": 0.25},
            ),
        ]
        changed = apply_player(self.player, rows, {"15640"})
        self.assertNotIn("stats", changed)
        self.assertEqual(self.player.roster_status, "IL-7")
        self.assertEqual(self.player.fg_role, "MLB")
        self.assertEqual(self.player.fg_role_type, "mlb-il")
        self.assertTrue(self.player.fg_is_injured)
        self.assertTrue(self.player.fg_is_mlb40man)
        self.assertEqual(self.player.fg_injury_description, "oblique")
        self.assertEqual(self.player.mlb_org, "NYY")
        self.assertEqual(self.player.stats["2019_majors_hit"]["plate_appearances"], 1)
        self.assertNotIn("2025_majors_hit", self.player.stats)
        self.assertTrue(self.player.has_appeared_in_majors)
        self.assertEqual(self.player.fg_id, "15640")
        self.assertEqual(self.player.bats, "R")

        summary = import_rows(rows)
        self.assertEqual(summary["seasons_created"], 2)
        self.player.refresh_from_db()
        seasons = {row.season: row for row in self.player.stat_seasons.all()}
        self.assertEqual(seasons[2023].level, "AA")
        self.assertEqual(seasons[2023].hit_stats["hr"], 20)
        self.assertEqual(seasons[2025].roster_status, "IL-7")
        shown = {line["year"]: line for line in self.player.hit_stats()}
        self.assertEqual(shown[2019]["plate_appearances"], 1)
        self.assertEqual(shown[2023]["level"], "AA")
        self.assertEqual(shown[2025]["hr"], 2)

    def test_level_fills_roster_status_when_ulmg_left_it_blank(self):
        player = Player.objects.create(mlb_id="1", name="Minors Only", first_name="Minors", last_name="Only")
        apply_player(
            player,
            [_row(player_id=2, mlbam_id="1", fg_id="99", roster_status="", level="AAA", classification="2-milb", hit_stats={"pa": 50, "hr": 1})],
            set(),
        )
        self.assertEqual(player.roster_status, "MINORS")
        self.assertEqual(player.fg_role, "AAA")
        self.assertEqual(player.fg_id, "99")

    def test_list_stats_stay_put_and_the_season_is_separate(self):
        self.player.stats = [{"season": 2020, "plateAppearances": 10}]
        self.player.save(update_fields=["stats"])
        import_rows([_row(hit_stats={"pa": 10, "hr": 1})])
        self.player.refresh_from_db()
        self.assertEqual(self.player.stats, [{"season": 2020, "plateAppearances": 10}])
        season = PlayerStatSeason.objects.get(player=self.player, season=2024)
        self.assertEqual(season.hit_stats["hr"], 1)
        self.assertEqual(self.player.hit_stats()[0]["hr"], 1)

    def test_import_matches_on_mlb_id_and_can_dry_run(self):
        rows = [_row(hit_stats={"pa": 20, "hr": 3, "k_pct": 0.1})]
        summary = import_rows(rows, dry_run=True)
        self.player.refresh_from_db()
        self.assertFalse(PlayerStatSeason.objects.exists())
        self.assertEqual(summary["matched"], 1)
        self.assertEqual(summary["seasons_created"], 1)
        self.assertEqual(summary["updated"], 1)

        written = import_rows(rows, dry_run=False)
        self.player.refresh_from_db()
        self.assertEqual(self.player.stats["2019_majors_hit"]["plate_appearances"], 1)
        season = PlayerStatSeason.objects.get(player=self.player)
        self.assertEqual(season.hit_stats["hr"], 3)
        self.assertEqual(season.level, "MLB")
        self.assertEqual(self.player.roster_status, "MLB")
        self.assertEqual(self.player.fg_role, "MLB")
        self.assertEqual(written["seasons_created"], 1)

        again = import_rows([_row(hit_stats={"pa": 22, "hr": 9})])
        season.refresh_from_db()
        self.assertEqual(PlayerStatSeason.objects.count(), 1)
        self.assertEqual(season.hit_stats["hr"], 9)
        self.assertEqual(again["seasons_created"], 0)
        self.assertEqual(again["seasons_refreshed"], 1)

    def test_player_page_shows_affiliate_level_beside_roster_status(self):
        self.player.roster_status = "MINORS"
        self.player.fg_role = "AAA"
        self.player.stats = {
            "2024_minors_hit": {
                "year": 2024,
                "type": "minors",
                "level": "AAA",
                "side": "hit",
                "slug": "2024_minors_hit",
                "plate_appearances": 80,
                "hr": 6,
                "wrc_plus": 110,
            }
        }
        self.player.save()
        _login(self.client)
        response = self.client.get("/players/592450/")
        self.assertContains(response, "Minors")
        self.assertContains(response, "AAA")
        self.assertContains(response, "2024")

    def test_rhp_page_leads_with_pitching_and_keeps_batting(self):
        self.player.position = "RHP"
        self.player.stats = None
        self.player.save()
        PlayerStatSeason.objects.create(
            player=self.player,
            season=2024,
            classification="1-mlb",
            level="MLB",
            hit_stats={"pa": 4, "hr": 0, "avg": 0.25},
            pitch_stats={"g": 17, "gs": 17, "ip": 94.1, "so": 89, "era": 3.64, "k_9": 8.5},
        )
        _login(self.client)
        response = self.client.get("/players/592450/")
        body = response.content.decode()
        self.assertContains(response, "Pitching Stats")
        self.assertContains(response, "94.1")
        self.assertContains(response, "Hitting Stats")
        self.assertLess(body.find("Pitching Stats"), body.find("Hitting Stats"))


class MlbIdOnlyTests(TestCase):
    def setUp(self):
        self.player = Player.objects.create(
            mlb_id="592450",
            name="Aaron Judge",
            first_name="Aaron",
            last_name="Judge",
            fg_id="15640",
        )

    def test_open_universe_players_without_an_mlb_id_are_not_imported(self):
        before = Player.objects.count()
        rows = [
            _row(player_id=10, mlbam_id="", fg_id="15640", classification="5-college", level="NCAA", hit_stats={"pa": 100, "hr": 5}),
            _row(player_id=11, mlbam_id=None, fg_id="hs-1", classification="5-college", level="US HS", hit_stats={"pa": 80, "hr": 2}),
            _row(player_id=12, mlbam_id="", fg_id="npb-1", classification="3-npb", level="NPB", hit_stats={"pa": 400, "hr": 20}),
            _row(player_id=13, mlbam_id="   ", fg_id="kbo-1", classification="4-kbo", level="KBO", hit_stats={"pa": 400, "hr": 15}),
            _row(player_id=14, mlbam_id="000999", fg_id="npb-2", classification="3-npb", level="NPB", hit_stats={"pa": 300, "hr": 12}),
        ]
        summary = import_rows(rows)
        self.assertEqual(Player.objects.count(), before)
        self.assertFalse(Player.objects.filter(mlb_id="000999").exists())
        self.assertEqual(summary["matched"], 0)
        self.assertEqual(summary["skipped"], 5)
        self.assertEqual(summary["updated"], 0)
        self.assertFalse(PlayerStatSeason.objects.exists())
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_status)

    def test_a_known_mlb_id_still_keeps_an_npb_season(self):
        summary = import_rows([
            _row(classification="3-npb", season=2022, level="NPB", roster_status="", hit_stats={"pa": 500, "hr": 30}),
        ])
        self.assertEqual(summary["matched"], 1)
        season = PlayerStatSeason.objects.get(player=self.player, classification="3-npb")
        self.assertEqual(season.hit_stats["hr"], 30)
        shown = {line["slug"]: line for line in self.player.hit_stats()}
        self.assertEqual(shown["2022_npb_hit"]["level"], "NPB")

    def test_query_matches_mlb_id_only(self):
        where = FETCH_SQL.split("WHERE", 1)[1].split("ORDER BY", 1)[0]
        self.assertIn("TRIM(p.mlbam_id) = ANY(%s)", where)
        self.assertNotIn("fg_id", where)
        self.assertNotIn(" OR ", where)
        self.assertIn("6-ulmg", where)


class EmptyLeagueTests(TestCase):
    def test_fetch_does_not_connect_when_npl_has_no_mlb_ids(self):
        self.assertEqual(fetch_rows("postgres://nowhere"), [])


class ProjectionAndStatusTests(TestCase):
    def setUp(self):
        self.player = Player.objects.create(
            mlb_id="592450",
            name="Aaron Judge",
            first_name="Aaron",
            last_name="Judge",
        )

    def test_2027_projections_do_not_replace_the_roster_line(self):
        summary = import_rows([
            _row(season=2026, hit_stats={"pa": 600, "hr": 40, "k_pct": 0.25}),
            _row(
                season=2027,
                classification="7-steamer",
                level="",
                roster_status="",
                role="",
                hit_stats={"pa": 650.4, "hr": 33.2, "k_pct": 0.244, "bb_pct": 0.089, "wrc_plus": 127, "war": 6.4, "avg": 0.265},
            ),
            _row(
                season=2027,
                classification="8-oopsy",
                level="",
                roster_status="",
                role="",
                hit_stats={"pa": 679, "hr": 31.5, "war": 6.8},
            ),
            _row(season=2026, classification="6-ulmg", hit_stats={"pa": 50, "hr": 9}),
        ])
        self.assertEqual(summary["projections"], 2)
        self.assertFalse(PlayerStatSeason.objects.filter(classification="6-ulmg").exists())
        self.player.refresh_from_db()
        self.assertEqual(self.player.roster_status, "MLB")
        steamer = PlayerStatSeason.objects.get(player=self.player, classification="7-steamer")
        self.assertEqual(steamer.season, 2027)
        self.assertEqual(steamer.hit_stats["pa"], 650.4)
        self.assertFalse(steamer.is_mlb)
        self.assertFalse(steamer.minors)
        oopsy = PlayerStatSeason.objects.get(player=self.player, classification="8-oopsy")
        self.assertEqual(oopsy.hit_stats["war"], 6.8)
        shown = {line["slug"]: line for line in self.player.hit_stats()}
        self.assertEqual(shown["2026_majors_hit"]["hr"], 40)
        self.assertEqual(shown["2027_steamer_hit"]["plate_appearances"], 650.4)
        self.assertEqual(shown["2027_steamer_hit"]["hr"], 33.2)
        self.assertEqual(shown["2027_steamer_hit"]["level"], "Steamer")
        self.assertEqual(shown["2027_steamer_hit"]["k_pct"], 24.4)
        self.assertEqual(shown["2027_steamer_hit"]["war"], 6.4)
        self.assertEqual(shown["2027_oopsy_hit"]["level"], "OOPSY")
        self.assertEqual(shown["2027_oopsy_hit"]["plate_appearances"], 679)

    def test_a_projection_alone_does_not_count_as_a_major_league_appearance(self):
        player = Player.objects.create(mlb_id="3", name="Pro Spect", first_name="Pro", last_name="Spect")
        import_rows([
            _row(
                player_id=3,
                mlbam_id="3",
                fg_id="3",
                classification="7-steamer",
                season=2027,
                roster_status="",
                level="",
                role="",
                hit_stats={"pa": 400.2, "hr": 15.1},
            ),
        ])
        player.refresh_from_db()
        self.assertIsNot(player.has_appeared_in_majors, True)
        self.assertFalse(player.roster_status)
        self.assertEqual(PlayerStatSeason.objects.get(player=player).classification, "7-steamer")

    def test_depth_chart_status_updates_the_player_and_an_injured_list_flags_him(self):
        import_rows([
            _row(roster_status="MLB", current_mlb_roster_status="IL-60", is_injured=False, is_bullpen=False),
        ])
        self.player.refresh_from_db()
        self.assertEqual(self.player.roster_status, "IL-60")
        self.assertTrue(self.player.fg_is_injured)
        season = PlayerStatSeason.objects.get(player=self.player)
        self.assertEqual(season.roster_status, "MLB")
        self.assertEqual(season.current_mlb_roster_status, "IL-60")

    def test_bullpen_flag_fills_the_role_when_ulmg_left_the_role_blank(self):
        import_rows([
            _row(level="", role="", roster_status="MLB", is_bullpen=True),
        ])
        self.player.refresh_from_db()
        self.assertEqual(self.player.fg_role, "Bullpen")
        self.assertEqual(self.player.roster_status, "MLB")


class MissingDetailTests(TestCase):
    def test_blank_fields_are_filled_and_existing_values_stay(self):
        player = Player.objects.create(
            mlb_id="2",
            name="Sparse Guy",
            position="SS",
            last_name="Guy",
            bref_id="already",
        )
        Player.objects.filter(mlb_id="2").update(birthdate=None, bp_id="", first_name="", raw_age=None)
        player.refresh_from_db()
        import_rows([
            _row(
                player_id=9,
                mlbam_id="2",
                fg_id="88",
                birthdate="1998-03-04",
                player_position="OF",
                bp_id="bp-1",
                bref_id="should-not-replace",
                first_name="Sparse",
                last_name="Other",
                raw_age=27,
                hit_stats={"pa": 10, "hr": 1},
            ),
        ])
        player.refresh_from_db()
        self.assertEqual(player.birthdate, datetime.date(1998, 3, 4))
        self.assertEqual(player.position, "SS")
        self.assertEqual(player.bref_id, "already")
        self.assertEqual(player.bp_id, "bp-1")
        self.assertEqual(player.first_name, "Sparse")
        self.assertEqual(player.last_name, "Guy")
        self.assertEqual(player.raw_age, 27)
        self.assertEqual(player.fg_id, "88")

        import_rows([
            _row(
                player_id=9,
                mlbam_id="2",
                fg_id="88",
                birthdate="2000-01-01",
                player_position="OF",
                bp_id="bp-2",
                hit_stats={"pa": 10, "hr": 1},
            ),
        ])
        player.refresh_from_db()
        self.assertEqual(player.birthdate, datetime.date(1998, 3, 4))
        self.assertEqual(player.bp_id, "bp-1")
        self.assertEqual(player.position, "SS")

        blank = Player.objects.create(mlb_id="4", name="No Pos", first_name="No", last_name="Pos")
        Player.objects.filter(mlb_id="4").update(position=None, simple_position=None)
        import_rows([
            _row(player_id=4, mlbam_id="4", fg_id="44", player_position="OF", hit_stats={"pa": 5, "hr": 1}),
        ])
        blank.refresh_from_db()
        self.assertEqual(blank.position, "OF")
        self.assertEqual(blank.simple_position, "OF")


class FieldingTests(TestCase):
    def test_fangraphs_fielding_is_stored_for_defensive_ratings(self):
        player = Player.objects.create(
            mlb_id="592450",
            name="Aaron Judge",
            first_name="Aaron",
            last_name="Judge",
            position="CF",
        )
        import_rows([
            _row(
                season=2025,
                fielding_stats={"ss": {"Inn": "900.0", "FRP": 12, "Pos": "SS", "DRS": 8}},
                hit_stats={"pa": 500, "hr": 20},
            ),
        ])
        season = PlayerStatSeason.objects.get(player=player, season=2025)
        self.assertEqual(season.fielding_stats["SS"]["inn"], "900.0")
        self.assertEqual(season.fielding_stats["SS"]["frp"], 12)
        self.assertEqual(season.fielding_stats["SS"]["drs"], 8)
        block = card_defense(player, 2026)
        self.assertTrue(block["rated"])
        self.assertEqual(block["primary"], "SS")
        self.assertEqual(block["seasons"], [2025])
        self.assertGreater(block["ratings"]["SS"], 0)

        listed = normalize_fielding([{"Pos": "CF", "Inn": "1100.1", "FRP": -2}])
        self.assertEqual(listed["CF"]["inn"], "1100.1")
        self.assertEqual(listed["CF"]["frp"], -2)


class CommandTests(TestCase):
    def test_missing_url_refuses_to_run(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ULMG_DATABASE_URL", None)
            with self.assertRaises(CommandError):
                call_command("import_ulmg")

    def test_command_writes_matched_players(self):
        Player.objects.create(mlb_id="592450", name="Aaron Judge", first_name="Aaron", last_name="Judge")
        rows = [_row(hit_stats={"pa": 12, "hr": 4})]
        with patch.dict(os.environ, {"ULMG_DATABASE_URL": "postgres://ulmg"}):
            with patch("npl.management.commands.import_ulmg.fetch_rows", return_value=rows):
                call_command("import_ulmg")
        player = Player.objects.get(mlb_id="592450")
        season = PlayerStatSeason.objects.get(player=player, season=2024)
        self.assertEqual(season.hit_stats["hr"], 4)
        self.assertEqual(player.mlb_org, "NYY")
        self.assertEqual(player.hit_stats()[0]["plate_appearances"], 12)


class HeadshotTests(TestCase):
    def test_url_is_the_mlb_headshot_for_that_id(self):
        player = Player(mlb_id="605397", name="Kirby Yates")
        self.assertEqual(
            player.mlb_image_url,
            "https://img.mlbstatic.com/mlb-photos/image/upload/"
            "d_people:generic:headshot:67:current.png/w_213,q_auto:best/"
            "v1/people/605397/headshot/67/current",
        )
    def test_player_page_shows_the_headshot(self):
        Player.objects.create(
            mlb_id="605397",
            name="Kirby Yates",
            first_name="Kirby",
            last_name="Yates",
            position="RHP",
        )
        _login(self.client)
        page = self.client.get("/players/605397/")
        self.assertContains(page, 'class="headshot"')
        self.assertContains(page, "people/605397/headshot/67/current")
