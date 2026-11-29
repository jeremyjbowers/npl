"""Weekly cards: true talent from three earlier seasons and this one, regressed to the league."""

from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from npl.cards import (
    HITTER_REGRESSION,
    LEAGUE_BABIP,
    LEAGUE_K,
    build_card,
    fatigue_profile,
    hitter_counts,
    hitter_talent_rates,
    pitcher_counts,
    pitcher_talent_rates,
    pooled,
    HITTER_KEYS,
)
from npl.models import Player, PlayerStatSeason, PlayerWeekCard, Season, Team
from npl.week_cards import refresh_cards


PRIOR = {"plate_appearances": 600, "hr": 18, "k_pct": 30.0, "bb_pct": 8.0, "babip": 0.300}
WILD = {"plate_appearances": 80, "hr": 8, "k_pct": 40.0, "bb_pct": 2.0, "babip": 0.450}


class CardMathTests(SimpleTestCase):
    def test_week_one_ignores_a_wild_live_line(self):
        card = build_card([(PRIOR, 1)], WILD, None, None, None, None, 1)
        alone = build_card([(PRIOR, 1)], None, None, None, None, None, 1)
        self.assertEqual(card["hitting"]["talent"]["babip"], alone["hitting"]["talent"]["babip"])
        self.assertEqual(card["hitting"]["week"]["pa"], 0.0)
        self.assertTrue(card["hitting"]["usage_known"])
        self.assertEqual(card["prior_weight"], 1.0)

    def test_a_later_week_sits_between_the_history_and_the_live_line(self):
        live = {"plate_appearances": 400, "hr": 30, "k_pct": 30.0, "bb_pct": 8.0, "babip": 0.360}
        before = build_card([(PRIOR, 1)], None, None, None, None, None, 1)["hitting"]["talent"]["babip"]
        card = build_card([(PRIOR, 1)], live, hitter_counts(live), None, None, None, 4)
        babip = card["hitting"]["talent"]["babip"]
        self.assertGreater(babip, before)
        self.assertLess(babip, 0.360)

    def test_the_pull_toward_the_league_does_not_shrink_with_the_week(self):
        """A rookie with only a hot April is still pulled toward the league in September."""
        hot = {"plate_appearances": 100, "hr": 10, "k_pct": 15.0, "bb_pct": 10.0, "babip": 0.400}
        early = build_card([], hot, None, None, None, None, 5)["hitting"]["talent"]
        late = build_card([], hot, None, None, None, None, 26)["hitting"]["talent"]
        self.assertEqual(early["babip"], late["babip"])
        self.assertLess(early["babip"], 0.400)
        self.assertGreater(early["babip"], LEAGUE_BABIP)

    def test_strikeouts_settle_faster_than_babip(self):
        counts = hitter_counts(PRIOR)
        rates = hitter_talent_rates(counts)
        k_moved = abs(rates["k"] - 0.30) / abs(LEAGUE_K - 0.30)
        self.assertLess(k_moved, 0.15)
        self.assertLess(HITTER_REGRESSION["k"], HITTER_REGRESSION["babip"])

    def test_hitter_rates_sum_to_one_and_keep_his_own_extra_base_mix(self):
        gap = {"plate_appearances": 600, "hits": 150, "2b": 45, "3b": 8, "hr": 10, "k_pct": 15.0, "bb_pct": 8.0}
        slap = {"plate_appearances": 600, "hits": 150, "2b": 15, "3b": 1, "hr": 10, "k_pct": 15.0, "bb_pct": 8.0}
        gap_rates = hitter_talent_rates(hitter_counts(gap))
        slap_rates = hitter_talent_rates(hitter_counts(slap))
        for rates in (gap_rates, slap_rates):
            self.assertAlmostEqual(sum(rates.values()), 1.0, places=3)
        self.assertGreater(gap_rates["double"], slap_rates["double"] * 1.5)

    def test_earlier_seasons_count_less(self):
        old = {"plate_appearances": 600, "hr": 40, "k_pct": 22.0, "bb_pct": 8.0, "babip": 0.300}
        recent = {"plate_appearances": 600, "hr": 10, "k_pct": 22.0, "bb_pct": 8.0, "babip": 0.300}
        pooled_counts = pooled([(recent, 1), (old, 3)], hitter_counts, HITTER_KEYS)
        self.assertAlmostEqual(pooled_counts["pa"], 600 * 0.8 + 600 * 0.4)
        self.assertLess(pooled_counts["hr"] / pooled_counts["pa"], 25 / 600)

    def test_pitcher_home_runs_move_toward_his_fly_balls(self):
        unlucky = {"ip": 150, "k": 150, "bb": 45, "hra": 30, "ha": 140, "fb": 180, "tbf": 630}
        rates = pitcher_talent_rates(pitcher_counts(unlucky))
        self.assertLess(rates["hr"], 30 / 630)

    def test_week_usage_is_the_delta_and_unknown_without_a_previous_card(self):
        previous = hitter_counts({"plate_appearances": 100, "hr": 2, "k_pct": 20, "bb_pct": 8, "babip": 0.300})
        live = {"plate_appearances": 140, "hr": 5, "k_pct": 20, "bb_pct": 8, "babip": 0.300}
        known = build_card([(PRIOR, 1)], live, previous, None, None, None, 2)
        self.assertEqual(known["hitting"]["week"]["pa"], 40.0)
        self.assertTrue(known["hitting"]["usage_known"])
        unknown = build_card([(PRIOR, 1)], live, None, None, None, None, 2)
        self.assertFalse(unknown["hitting"]["usage_known"])
        self.assertEqual(unknown["hitting"]["week"]["pa"], 0.0)

    def test_fatigue_reads_his_real_pitch_counts(self):
        current = {"g": 20, "gs": 20, "pitches": 2100}
        history = {"g": 60, "gs": 60, "pitches": 5700}
        profile = fatigue_profile(current, history, 31)
        self.assertEqual(profile["role"], "starter")
        self.assertEqual(profile["season_pitches_per_appearance"], 105.0)
        self.assertEqual(profile["career_pitches_per_appearance"], 95.0)
        opener = fatigue_profile({"g": 30, "gs": 2, "pitches": 600}, {}, 27)
        self.assertEqual(opener["role"], "reliever")
        self.assertEqual(opener["season_pitches_per_appearance"], 20.0)


class WeekCardCommandTests(TestCase):
    def test_refresh_folds_the_new_plate_appearances_into_the_next_card(self):
        season = Season.objects.create(year=2026, is_current=True)
        team = Team.objects.create(full_name="Card Club", short_name="Cards", abbreviation="CRD")
        player = Player.objects.create(
            mlb_id="card-1",
            team=team,
            first_name="Ada",
            last_name="Zzyzx",
            position="CF",
            roster_40man=True,
        )
        PlayerStatSeason.objects.create(
            player=player,
            season=2025,
            classification="1-MLB",
            hit_stats={"pa": 600, "hr": 18, "k_pct": 22.0, "bb_pct": 8.0, "babip": 0.290},
            fielding_stats={"CF": {"pos": "CF", "inn": "1200.0", "frp": 6}},
        )
        live = PlayerStatSeason.objects.create(
            player=player,
            season=2026,
            classification="1-MLB",
            hit_stats={"pa": 40, "hr": 1, "k_pct": 20.0, "bb_pct": 10.0, "babip": 0.320},
        )
        refresh_cards(season, 1, [player])
        first = PlayerWeekCard.objects.get(player=player, week=1)
        self.assertEqual(first.prior_weight, 1.0)
        self.assertEqual(first.week_usage["hitting"]["pa"], 0.0)
        defense = first.true_talent["defense"]
        self.assertTrue(defense["rated"])
        self.assertEqual(defense["primary"], "CF")
        self.assertGreater(defense["ratings"]["CF"], 0)

        live.hit_stats = {"pa": 70, "hr": 3, "k_pct": 20.0, "bb_pct": 10.0, "babip": 0.320}
        live.save()
        fresh = Player.objects.prefetch_related("stat_seasons").get(pk=player.pk)
        refresh_cards(season, 2, [fresh])
        second = PlayerWeekCard.objects.get(player=player, week=2)
        self.assertEqual(second.week_usage["hitting"]["pa"], 30.0)
        self.assertTrue(second.week_usage["hitting_known"])
        self.assertLess(second.prior_weight, 1.0)
        self.assertIn("rates", second.true_talent["hitting"]["talent"])

        out = StringIO()
        call_command("build_week_cards", season=2026, week=3, team="CRD", stdout=out)
        self.assertIn("Wrote 1", out.getvalue())
        self.assertTrue(PlayerWeekCard.objects.filter(player=player, week=3).exists())
