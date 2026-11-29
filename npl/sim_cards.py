"""The engine cards for one game, read off the weekly true-talent cards."""

from npl import defense
from npl.cards import LEAGUE_BABIP, LEAGUE_DOUBLE_SHARE, LEAGUE_TRIPLE_SHARE

HBP_PER_PA = 0.011
HBP_PER_9 = 0.3
LEAGUE_K9 = 8.8
LEAGUE_BB9 = 3.2
LEAGUE_HR9 = 1.2
LEAGUE_H9 = 8.3

# The fill-in players a club gets when nobody on its roster can play, at
# about the level Scoresheet's AAA fill-ins hit and pitch: a .185 hitter
# with no power, and a pitcher with an ERA near twice the league's.
REPLACEMENT_ID_PREFIX = "aaa-"
REPLACEMENT_HITTER_RATES = {
    "k": 0.30,
    "bb": 0.05,
    "hbp": 0.008,
    "single": 0.125,
    "double": 0.025,
    "triple": 0.002,
    "hr": 0.006,
    "bip_out": 0.484,
}
REPLACEMENT_PITCHER_RATES = {"k": 0.15, "bb": 0.12, "hbp": 0.015, "hr": 0.05, "h": 0.24}
REPLACEMENT_DEFENSE_RUNS = -10.0


class SimError(Exception):
    def __init__(self, reasons):
        if isinstance(reasons, str):
            reasons = [reasons]
        self.reasons = list(reasons)
        super().__init__(" ".join(self.reasons))


def engine_hitter_rates(talent):
    """Eight outcome rates per plate appearance. They sum to 1."""
    if talent.get("rates"):
        return dict(talent["rates"])
    k = float(talent.get("k_pct") or 0) / 100.0
    bb = float(talent.get("bb_pct") or 0) / 100.0
    hr = float(talent.get("hr_pa") or 0)
    hbp = HBP_PER_PA
    babip = LEAGUE_BABIP if talent.get("babip") is None else float(talent["babip"])
    k, bb, hbp, hr = _cap(k, bb, hbp, hr)
    bip = max(0.0, 1.0 - (k + bb + hbp + hr))
    hits = min(bip, max(0.0, babip) * bip)
    double = hits * LEAGUE_DOUBLE_SHARE
    triple = hits * LEAGUE_TRIPLE_SHARE
    single = hits - double - triple
    rates = {
        "k": k,
        "bb": bb,
        "hbp": hbp,
        "single": single,
        "double": double,
        "triple": triple,
        "hr": hr,
        "bip_out": max(0.0, bip - hits),
    }
    rates["bip_out"] += 1.0 - sum(rates.values())
    return rates


def engine_pitcher_rates(talent):
    """Outcome rates per batter faced. ``h`` is hits that are not home runs."""
    if talent.get("rates"):
        return dict(talent["rates"])
    k9 = _or(talent.get("k_9"), LEAGUE_K9)
    bb9 = _or(talent.get("bb_9"), LEAGUE_BB9)
    hr9 = _or(talent.get("hr_9"), LEAGUE_HR9)
    h9 = _or(talent.get("h_9"), LEAGUE_H9)
    non_hr = max(0.0, h9 - hr9)
    faced = 27.0 + h9 + bb9 + HBP_PER_9
    rates = {
        "k": k9 / faced,
        "bb": bb9 / faced,
        "hbp": HBP_PER_9 / faced,
        "hr": hr9 / faced,
        "h": non_hr / faced,
    }
    total = sum(rates.values())
    if total >= 1:
        rates = {key: value * 0.95 / total for key, value in rates.items()}
    return {key: min(value, 0.99) for key, value in rates.items()}


def hitter_card(player, talent, position, defense_block=None):
    card = {
        "id": player.mlb_id,
        "name": player.name,
        "position": position,
        "defense": {"rating": defense.engine_rating(defense_block, position), "measured_at": position},
        "wrc_plus": float(talent.get("wrc_plus") or 100.0),
        "rates": engine_hitter_rates(talent),
    }
    if talent.get("batted_balls"):
        card["batted_balls"] = talent["batted_balls"]
    return card


def pitcher_card(player, talent, year, starter):
    fatigue = dict(talent.get("fatigue") or {})
    if not fatigue:
        age = 28
        if player.birthdate:
            age = max(1, year - player.birthdate.year)
        pitches = 95.0 if starter else 18.0
        fatigue = {
            "role": "starter" if starter else "reliever",
            "age": age,
            "season_pitches_per_appearance": pitches,
            "career_pitches_per_appearance": pitches,
            "season_appearances": 10,
        }
    card = {
        "id": player.mlb_id,
        "name": player.name,
        "defense": {"rating": 0.0, "measured_at": "P"},
        "rates": engine_pitcher_rates(talent),
        "fatigue": fatigue,
    }
    if talent.get("batted_balls"):
        card["batted_balls"] = talent["batted_balls"]
    return card


def replacement_id(team, role, number):
    return f"{REPLACEMENT_ID_PREFIX}{team.abbreviation.lower()}-{role}-{number}"


def is_replacement(player_id):
    return str(player_id or "").startswith(REPLACEMENT_ID_PREFIX)


def replacement_hitter_card(team, position, number):
    label = "Catcher" if position == "C" else ("Inf" if position in ("2B", "3B", "SS") else "OF-1B")
    return {
        "id": replacement_id(team, "bat", number),
        "name": f"{label}, AAA",
        "position": position,
        "defense": {"rating": defense.sim_defense(REPLACEMENT_DEFENSE_RUNS) if position != "DH" else 0.0, "measured_at": position},
        "wrc_plus": 45.0,
        "rates": dict(REPLACEMENT_HITTER_RATES),
    }


def replacement_pitcher_card(team, number, starter):
    return {
        "id": replacement_id(team, "arm", number),
        "name": "Pitcher, AAA",
        "defense": {"rating": 0.0, "measured_at": "P"},
        "rates": dict(REPLACEMENT_PITCHER_RATES),
        "fatigue": {
            "role": "starter" if starter else "reliever",
            "age": 28,
            "season_pitches_per_appearance": 85.0 if starter else 25.0,
            "career_pitches_per_appearance": 85.0 if starter else 25.0,
            "season_appearances": 10,
        },
    }


def _or(value, fallback):
    return fallback if value is None else float(value)


def _cap(k, bb, hbp, hr):
    parts = [max(0.0, k), max(0.0, bb), max(0.0, hbp), max(0.0, hr)]
    total = sum(parts)
    if total >= 1:
        parts = [part * 0.95 / total for part in parts]
    return parts
