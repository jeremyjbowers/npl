"""Rest, real-MLB playing time, defense slotting, platoon splits, and the run-environment page."""

from datetime import date
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from npl import defense, platoon
from npl.models import Season, ScheduleWeek, Team, WeekGame, WeekSeries
from npl.usage import Allowance, Ledger, allowance
from npl.weekly_plan import rotation_problems


def _player(mlb_id, **extra):
    fields = {
        "mlb_id": mlb_id,
        "name": mlb_id,
        "first_name": mlb_id,
        "last_name": "Rules",
        "throws": "R",
        "bats": "R",
        "position": "P",
        "simple_position": "P",
    }
    fields.update(extra)
    return SimpleNamespace(**fields)


def _box(starter, relievers=(), batters=()):
    pitching = [{"player_id": starter, "outs": 18, "pitches": 95}]
    pitching += [{"player_id": pid, "outs": outs, "pitches": pitches} for pid, outs, pitches in relievers]
    return {"away": {"pitching": pitching, "batting": [{"player_id": pid, "pa": pa} for pid, pa in batters]}}


class LedgerTests(SimpleTestCase):
    def ledger(self, **allowances):
        return Ledger(allowances={key: value for key, value in allowances.items()})

    def test_a_starter_rests_four_games_and_starts_twice_at_most(self):
        ace = _player("ace")
        ledger = self.ledger(ace=Allowance(pa=0, outs=600, starts=10))
        self.assertIsNone(ledger.starter_problem(ace, 1))
        ledger.record(_box("ace"), "away", 1)
        self.assertIn("needs 4 games of rest", ledger.starter_problem(ace, 5))
        self.assertIsNone(ledger.starter_problem(ace, 6))

    def test_a_starter_out_of_real_starts_does_not_start(self):
        arm = _player("arm")
        ledger = self.ledger(arm=Allowance(pa=0, outs=600, starts=0.0))
        self.assertIn("no real-MLB starts", ledger.starter_problem(arm, 1))

    def test_relievers_rest_after_two_straight_games_or_a_long_outing(self):
        closer = _player("closer")
        long_man = _player("long")
        ledger = self.ledger(closer=Allowance(0, 300, 0), long=Allowance(0, 300, 0))
        ledger.record(_box("s1", [("closer", 3, 15)]), "away", 1)
        ledger.record(_box("s2", [("closer", 3, 15), ("long", 9, 40)]), "away", 2)
        self.assertIn("pitched the last 2 games", ledger.reliever_problem(closer, 3))
        self.assertIn("30 or more pitches", ledger.reliever_problem(long_man, 3))
        self.assertIsNone(ledger.reliever_problem(closer, 4))
        self.assertIn("started this week", ledger.reliever_problem(_player("s1"), 3))

    def test_playing_time_runs_out_at_his_real_share(self):
        regular = _player("regular")
        ledger = self.ledger(regular=allowance({"pa": 20, "outs": 0, "gs": 0, "g": 0}, {"pa": 10}))
        self.assertIsNone(ledger.hitter_problem(regular))
        ledger.record(_box("s", batters=[("regular", 10)]), "away", 1)
        self.assertIn("plate appearances", ledger.hitter_problem(regular))

    def test_the_injured_list_sits_him_and_a_test_week_can_skip_the_limits(self):
        hurt = _player("hurt", fg_is_injured=True)
        ledger = self.ledger(hurt=Allowance(600, 0, 0))
        self.assertIn("injured list", ledger.hitter_problem(hurt))
        relaxed = Ledger(allowances={}, enforce=False)
        self.assertIsNone(relaxed.hitter_problem(hurt))
        self.assertIsNone(relaxed.starter_problem(_player("nobody"), 1))


class RotationTests(SimpleTestCase):
    def test_games_one_and_six_are_the_only_double_start(self):
        a, b, c, d, e = (_player(name) for name in "abcde")
        self.assertEqual(rotation_problems([a, b, c, d, e, a]), [])
        self.assertTrue(rotation_problems([a, b, c, d, a, e]))
        self.assertTrue(rotation_problems([a, a, a, b, c, d]))


class DefenseTests(SimpleTestCase):
    def block(self, fielding):
        fielding = {pos: (innings, runs) for pos, (innings, runs) in fielding.items()}
        return {"rated": True, "primary": defense.primary_position(fielding), "ratings": defense.defense_ratings(fielding)}

    def test_a_shortstop_is_worth_more_at_first_and_a_first_baseman_cannot_play_short(self):
        shortstop = self.block({"SS": (1200, 5)})
        self.assertGreater(defense.engine_rating(shortstop, "1B"), defense.engine_rating(shortstop, "SS"))
        first = self.block({"1B": (1200, 2)})
        player = _player("first")
        self.assertIsNotNone(defense.position_problem(player, "SS", first))
        self.assertIsNone(defense.position_problem(player, "1B", first))
        self.assertIsNone(defense.position_problem(player, "DH", first))

    def test_a_catcher_needs_catching_innings_and_a_lefty_cannot_play_short(self):
        outfielder = self.block({"CF": (1000, 3)})
        self.assertIn("cannot play C", defense.position_problem(_player("of"), "C", outfielder))
        self.assertIn("throws left", defense.position_problem(_player("lefty", throws="L"), "SS", None))

    def test_no_fielding_rows_refuses_nothing_and_rates_zero(self):
        unrated = {"rated": False, "primary": "CF", "ratings": None}
        self.assertIsNone(defense.position_problem(_player("new"), "SS", unrated))
        self.assertEqual(defense.engine_rating(unrated, "SS"), 0.0)

    def test_pooling_weights_earlier_seasons(self):
        pooled = defense.pooled_fielding([
            ({"SS": {"inn": "1000.0", "frp": 10}}, 1),
            ({"SS": {"inn": "1000.0", "frp": -10}}, 3),
        ])
        innings, runs = pooled["SS"]
        self.assertAlmostEqual(innings, 1200)
        self.assertAlmostEqual(runs, 4)


class PlatoonTests(SimpleTestCase):
    LINE = {"k": 0.22, "bb": 0.08, "hbp": 0.01, "single": 0.14, "double": 0.045, "triple": 0.004, "hr": 0.03, "bip_out": 0.471}

    def cells(self):
        edge = dict(self.LINE, hr=0.036, bip_out=0.465)
        weak = dict(self.LINE, hr=0.024, bip_out=0.477)
        return {
            "LvR": dict(edge, pa=50000),
            "RvL": dict(edge, pa=30000),
            "LvL": dict(weak, pa=20000),
            "RvR": dict(weak, pa=90000),
        }

    def test_a_thin_split_still_carries_the_league_edge(self):
        baselines = platoon.platoon_baselines(self.cells())
        splits = platoon.hitter_splits(self.LINE, {}, "L", baselines)
        self.assertGreater(splits["vs_rhp"]["hr"], splits["vs_lhp"]["hr"])
        self.assertAlmostEqual(sum(splits["vs_rhp"].values()), 1.0, places=9)

    def test_the_edge_counts_once_when_both_splits_are_used(self):
        baselines = platoon.platoon_baselines(self.cells())
        batter = {"rates": self.LINE, **platoon.hitter_splits(self.LINE, {}, "L", baselines)}
        pitcher_line = {"k": 0.22, "bb": 0.08, "hbp": 0.01, "hr": 0.03, "h": 0.189}
        pitcher = {"rates": pitcher_line, **platoon.pitcher_splits(pitcher_line, {}, "R", baselines)}
        rates = platoon.plate_appearance_rates(batter, pitcher, "L", "R", baselines)
        self.assertAlmostEqual(rates["pitcher_rates"]["hr"], pitcher_line["hr"], places=4)
        self.assertGreater(rates["hitter_rates"]["hr"], self.LINE["hr"])

    def test_a_switch_hitter_bats_from_the_other_side(self):
        self.assertEqual(platoon.batting_side("S", "R"), "L")
        self.assertEqual(platoon.batting_side("B", "L"), "R")


class RunEnvironmentPageTests(TestCase):
    def test_the_page_compares_final_games_with_the_engine(self):
        season = Season.objects.create(year=2026, is_current=True)
        home = Team.objects.create(full_name="Home", short_name="Homers", abbreviation="HOM")
        road = Team.objects.create(full_name="Road", short_name="Rovers", abbreviation="ROV")
        week = ScheduleWeek.objects.create(
            season=season, number=1, kind="league", lineup_due=date(2026, 4, 6), simulated_on=date(2026, 4, 12)
        )
        series = WeekSeries.objects.create(week=week, home_team=home, road_team=road)
        batting = [{"player_id": "x", "h": 9, "hr": 1, "bb": 3, "k": 8}]
        WeekGame.objects.create(
            series=series,
            number=1,
            home_score=5,
            road_score=3,
            box_score={"away": {"batting": batting}, "home": {"batting": batting}},
        )
        self.client.force_login(get_user_model().objects.create_user(email="runs@example.com", password="secret"))
        page = self.client.get(reverse("run_environment_year", args=[2026]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "run environment")
        self.assertContains(page, "4.00")


class HowTheSimWorksPageTests(TestCase):
    def test_the_page_reads_its_numbers_from_the_code(self):
        self.client.force_login(get_user_model().objects.create_user(email="how@example.com", password="secret"))
        page = self.client.get(reverse("how_the_sim_works"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "CF +13")
        self.assertContains(page, "games 1 and 6")
        self.assertContains(page, "runner on second")
