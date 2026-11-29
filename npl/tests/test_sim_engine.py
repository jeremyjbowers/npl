"""A full week against the real engine: cards, platoon splits, defense, rest and playing-time limits.

Skipped unless ENGINE_URL answers. Run the engine with
``cargo run --release --manifest-path engine/Cargo.toml --bin serve`` and set
ENGINE_URL=http://127.0.0.1:41731.
"""

import os
import unittest
from datetime import date

from django.test import TestCase, override_settings

from npl import engine_client
from npl.models import (
    BullpenSlot,
    Division,
    League,
    LineupSlot,
    Player,
    PlayerStatSeason,
    RotationSlot,
    ScheduleWeek,
    Season,
    Team,
    WeekGame,
    WeekSeries,
    WeeklyPlan,
)
from npl.sim_week import simulate_week
from npl.week_cards import refresh_cards

ENGINE_URL = os.environ.get("ENGINE_URL", "")
POSITIONS = ("C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH")


def _engine_up():
    if not ENGINE_URL:
        return False
    try:
        with override_settings(ENGINE_URL=ENGINE_URL):
            engine_client.health()
        return True
    except engine_client.EngineError:
        return False


def _hitter(prefix, index, team, position, pa_now):
    player = Player.objects.create(
        mlb_id=f"{prefix}-h{index}",
        team=team,
        first_name=f"{prefix}{index}",
        last_name="Engine",
        position=position,
        bats="L" if index % 3 == 0 else "R",
        throws="R",
        roster_40man=True,
    )
    line = {"pa": 600, "so": 130, "bb": 55, "hbp": 6, "h": 150, "2b": 30, "3b": 3, "hr": 20, "sb": 8, "cs": 3}
    split_r = {"pa": 450, "so": 95, "bb": 42, "hbp": 4, "1b": 75, "2b": 23, "3b": 2, "hr": 16}
    split_l = {"pa": 150, "so": 35, "bb": 13, "hbp": 2, "1b": 22, "2b": 7, "3b": 1, "hr": 4}
    PlayerStatSeason.objects.create(
        player=player,
        season=2025,
        classification="1-MLB",
        hit_stats=line,
        split_stats={"bat_vs_rhp": split_r, "bat_vs_lhp": split_l},
        fielding_stats={position: {"pos": position, "inn": "1100.0", "frp": 2}} if position != "DH" else None,
    )
    PlayerStatSeason.objects.create(
        player=player, season=2026, classification="1-MLB", hit_stats={"pa": pa_now, "so": pa_now // 5, "h": pa_now // 4}
    )
    return player


def _pitcher(prefix, index, team, starter):
    player = Player.objects.create(
        mlb_id=f"{prefix}-p{index}",
        team=team,
        first_name=f"{prefix}P{index}",
        last_name="Engine",
        position="P",
        bats="R",
        throws="L" if index % 4 == 0 else "R",
        roster_40man=True,
    )
    if starter:
        line = {"g": 30, "gs": 30, "ip": 180, "tbf": 760, "so": 180, "bb": 55, "hbp": 7, "h": 165, "hr": 22, "pitches": 2900}
        now = {"g": 2, "gs": 2, "ip": 11}
    else:
        line = {"g": 65, "gs": 0, "ip": 65, "tbf": 275, "so": 72, "bb": 24, "hbp": 3, "h": 55, "hr": 7, "pitches": 1100}
        now = {"g": 3, "gs": 0, "ip": 3}
    PlayerStatSeason.objects.create(player=player, season=2025, classification="1-MLB", pitch_stats=line)
    PlayerStatSeason.objects.create(player=player, season=2026, classification="1-MLB", pitch_stats=now)
    return player


@unittest.skipUnless(_engine_up(), "ENGINE_URL is not set or the engine is down.")
@override_settings(ENGINE_URL=ENGINE_URL)
class RealEngineWeekTests(TestCase):
    def setUp(self):
        self.season = Season.objects.create(year=2026, is_current=True)
        league = League.objects.create(name="NL")
        division = Division.objects.create(name="East", league=league)
        self.road = Team.objects.create(full_name="Road", short_name="Rovers", abbreviation="ROV", league=league, division=division)
        self.home = Team.objects.create(full_name="Home", short_name="Homers", abbreviation="HOM", league=league, division=division)
        self.week = ScheduleWeek.objects.create(
            season=self.season, number=2, kind="league", lineup_due=date(2026, 4, 13), simulated_on=date(2026, 4, 19), seed=7
        )
        self.series = WeekSeries.objects.create(week=self.week, home_team=self.home, road_team=self.road)
        for number in range(1, 7):
            WeekGame.objects.create(series=self.series, number=number)
        self.clubs = {}
        for prefix, team in (("r", self.road), ("h", self.home)):
            hitters = [_hitter(prefix, index, team, position, 18) for index, position in enumerate(POSITIONS, start=1)]
            bench = [_hitter(prefix, 10 + index, team, position, 25) for index, position in enumerate(("C", "SS", "CF"), start=1)]
            starters = [_pitcher(prefix, index, team, True) for index in range(1, 6)]
            relievers = [_pitcher(prefix, 10 + index, team, False) for index in range(1, 7)]
            self.clubs[team.id] = (hitters, bench, starters, relievers)
        players = list(Player.objects.prefetch_related("stat_seasons"))
        refresh_cards(self.season, 2, players)
        for team in (self.road, self.home):
            hitters, bench, starters, relievers = self.clubs[team.id]
            plan = WeeklyPlan.objects.create(
                team=team, series=self.series, lineup_saved=True, rotation_saved=True, bullpen_saved=True
            )
            for hand in ("R", "L"):
                for order, (player, position) in enumerate(zip(hitters, POSITIONS), start=1):
                    LineupSlot.objects.create(plan=plan, hand=hand, order=order, position=position, player=player)
            for number, player in enumerate(starters + [starters[0]], start=1):
                RotationSlot.objects.create(plan=plan, game_number=number, player=player)
            BullpenSlot.objects.create(plan=plan, role="closer", order=1, player=relievers[0])
            for order, player in enumerate(relievers[1:4], start=1):
                BullpenSlot.objects.create(plan=plan, role="sirp", order=order, player=player)
            for order, player in enumerate(relievers[4:], start=1):
                BullpenSlot.objects.create(plan=plan, role="mirp", order=order, player=player)

    def test_a_week_plays_with_rest_and_real_playing_time(self):
        result = simulate_week(self.season, self.week, engine_client)
        self.assertEqual(result["played"], 6)
        games = list(WeekGame.objects.filter(series=self.series).order_by("number"))
        starts = {}
        for game in games:
            for side in ("away", "home"):
                pitching = game.box_score[side]["pitching"]
                starts.setdefault(pitching[0]["player_id"], []).append(game.number)
        for player_id, numbers in starts.items():
            for first, second in zip(numbers, numbers[1:]):
                self.assertGreater(second - first, 4, f"{player_id} started {numbers}")
        # Each regular has 18 real PA (19.8 allowed): about four games, then the bench plays.
        notes = [note for game in games for note in game.box_score.get("notes", [])]
        self.assertTrue(any("sat (has used his real-MLB plate appearances)" in note for note in notes), notes)
