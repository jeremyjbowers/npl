"""Who may play in a simulated game: real major-league playing time, rest, and the injured list.

NPL values players on what they do in the majors, so a player can only play
about as much in the sim as he does in real life. The limits are season-long
budgets instead of Scoresheet's week-by-week ones, so a club whose starters
happened to pitch once this week is not short of starts, and a club whose
aces all pitched twice cannot use them more than real life allows.

- Plate appearances: a hitter may use up to 110% of his real MLB plate
  appearances to date. He starts a game only with at least three left.
- Innings: a pitcher may use up to 110% of his real MLB outs to date.
- Starts: a pitcher may make one more start than his real MLB starts to date,
  at most two a week, with four games between them (games 1 and 6).
- Relievers: no third game in a row, and a day off after 30 or more pitches.
  A pitcher who started is not used in relief again that week.
- The injured list: a player on the MLB injured list sits.

When a lineup spot cannot be filled from the roster, a generic AAA player
fills it, as in Scoresheet. Those fill-ins count against a club's AAA usage.
"""

from dataclasses import dataclass, field

from npl.cards import majors_line
from npl.sim_cards import is_replacement

PLAYING_TIME_SHARE = 1.10
START_CUSHION = 1
MAX_STARTS_PER_WEEK = 2
STARTER_REST_GAMES = 4
RELIEVER_CONSECUTIVE_GAMES = 2
RELIEVER_HEAVY_PITCHES = 30
HITTER_MIN_PA = 3
RELIEVER_MIN_OUTS = 3


def _whole(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _outs(innings):
    """Baseball innings to outs: 6.2 is 20."""
    value = _whole(innings)
    whole = int(value)
    return whole * 3 + round((value - whole) * 10)


def real_usage(player, year):
    """The player's MLB plate appearances, outs, starts and games this season, or None without a line."""
    hit = majors_line(player, year, "hit") or {}
    pitch = majors_line(player, year, "pitch") or {}
    if not hit and not pitch:
        return None
    return {
        "pa": _whole(hit.get("plate_appearances") or hit.get("pa")),
        "outs": _outs(pitch.get("ip")),
        "gs": _whole(pitch.get("gs")),
        "g": _whole(pitch.get("g")),
    }


def sim_usage(season, before_week):
    """What each player has already used in the sim this season, from the box scores of earlier weeks."""
    from npl import models

    used = {}
    games = models.WeekGame.objects.filter(
        series__week__season=season,
        series__week__number__lt=before_week,
        home_score__isnull=False,
        road_score__isnull=False,
    )
    for game in games:
        box = game.box_score or {}
        for side in ("away", "home"):
            block = box.get(side) or {}
            for row in block.get("batting") or []:
                entry = used.setdefault(row.get("player_id"), {"pa": 0, "outs": 0, "gs": 0, "g": 0})
                entry["pa"] += int(row.get("pa") or 0)
            for index, row in enumerate(block.get("pitching") or []):
                entry = used.setdefault(row.get("player_id"), {"pa": 0, "outs": 0, "gs": 0, "g": 0})
                entry["outs"] += int(row.get("outs") or 0)
                entry["g"] += 1
                if index == 0:
                    entry["gs"] += 1
    return used


@dataclass
class Allowance:
    pa: float
    outs: float
    starts: float


def allowance(real, used):
    """What is left of a player's season budget before this week."""
    if real is None:
        return Allowance(0.0, 0.0, 0.0)
    used = used or {}
    return Allowance(
        pa=real["pa"] * PLAYING_TIME_SHARE - used.get("pa", 0),
        outs=real["outs"] * PLAYING_TIME_SHARE - used.get("outs", 0),
        starts=real["gs"] + START_CUSHION - used.get("gs", 0),
    )


@dataclass
class Ledger:
    """One club's limits through one week's series. Games are numbered from 1."""

    allowances: dict
    enforce: bool = True
    year: int = None
    used: dict = field(default_factory=dict)
    starts: dict = field(default_factory=dict)
    relief: dict = field(default_factory=dict)
    pitches: dict = field(default_factory=dict)
    pa: dict = field(default_factory=dict)
    outs: dict = field(default_factory=dict)

    def _left(self, player):
        if player.mlb_id not in self.allowances:
            real = real_usage(player, self.year) if self.year is not None else None
            self.allowances[player.mlb_id] = allowance(real, self.used.get(player.mlb_id))
        return self.allowances[player.mlb_id]

    def injured(self, player):
        return bool(getattr(player, "fg_is_injured", False))

    def hitter_problem(self, player):
        if not self.enforce:
            return None
        if self.injured(player):
            return "is on the MLB injured list"
        left = self._left(player).pa - self.pa.get(player.mlb_id, 0)
        if left < HITTER_MIN_PA:
            return "has used his real-MLB plate appearances"
        return None

    def starter_problem(self, player, game):
        """Why he cannot start game ``game``, or None."""
        if self.injured(player) and self.enforce:
            return "is on the MLB injured list"
        made = self.starts.get(player.mlb_id, [])
        if made and game - made[-1] <= STARTER_REST_GAMES:
            return f"started game {made[-1]} and needs {STARTER_REST_GAMES} games of rest"
        if len(made) >= MAX_STARTS_PER_WEEK:
            return f"has made {MAX_STARTS_PER_WEEK} starts this week"
        if self.relief.get(player.mlb_id) and game - self.relief[player.mlb_id][-1] <= 1:
            return "pitched in relief yesterday"
        if not self.enforce:
            return None
        if self._left(player).starts - len(made) < 1:
            return "has no real-MLB starts left to use"
        return None

    def reliever_problem(self, player, game):
        """Why he cannot pitch in relief in game ``game``, or None."""
        if self.injured(player) and self.enforce:
            return "is on the MLB injured list"
        if self.starts.get(player.mlb_id):
            return "started this week"
        games = self.relief.get(player.mlb_id, [])
        recent = [number for number in games if game - RELIEVER_CONSECUTIVE_GAMES <= number < game]
        if len(recent) >= RELIEVER_CONSECUTIVE_GAMES:
            return f"pitched the last {RELIEVER_CONSECUTIVE_GAMES} games"
        if games and games[-1] == game - 1 and self.pitches.get((player.mlb_id, game - 1), 0) >= RELIEVER_HEAVY_PITCHES:
            return f"threw {RELIEVER_HEAVY_PITCHES} or more pitches yesterday"
        if not self.enforce:
            return None
        left = self._left(player).outs - self.outs.get(player.mlb_id, 0)
        if left < RELIEVER_MIN_OUTS:
            return "has used his real-MLB innings"
        return None

    def record(self, box, side, game):
        """Fold one played game's box score into the week."""
        block = (box or {}).get(side) or {}
        for row in block.get("batting") or []:
            player_id = row.get("player_id")
            if is_replacement(player_id):
                continue
            self.pa[player_id] = self.pa.get(player_id, 0) + int(row.get("pa") or 0)
        for index, row in enumerate(block.get("pitching") or []):
            player_id = row.get("player_id")
            if is_replacement(player_id):
                continue
            self.outs[player_id] = self.outs.get(player_id, 0) + int(row.get("outs") or 0)
            self.pitches[(player_id, game)] = int(row.get("pitches") or 0)
            if index == 0:
                self.starts.setdefault(player_id, []).append(game)
            else:
                self.relief.setdefault(player_id, []).append(game)


def ledger_for(players, season, week_number, used=None, enforce=True):
    """A ledger for one club's week. ``players`` is everyone the club might use."""
    used = sim_usage(season, week_number) if used is None else used
    allowances = {}
    for player in players:
        allowances[player.mlb_id] = allowance(real_usage(player, season.year), used.get(player.mlb_id))
    return Ledger(allowances=allowances, enforce=enforce, year=season.year, used=used)
