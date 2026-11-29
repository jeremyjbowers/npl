"""Platoon splits: each hitter's line against each pitching hand, and each pitcher's against each batting side.

Ported from ULMG's cards (jeremyjbowers/ulmg, ulmg/cards.py). A split is
regressed toward the player's overall card moved by the league's edge in that
handedness cell, so a player with a thin split still gets the ordinary
platoon edge. When both the batter's and the pitcher's splits are used, each
carries the league edge, and log5 would count it twice, so the pitcher's split
gives its copy back.

NPL pools the splits from the three seasons before the current one with the
same weights as the card (0.8, 0.6, 0.4).
"""

SWITCH_HITTER = "S"
# FanGraphs writes a switch hitter as B. The MLB API writes S.
SWITCH_HITTERS = ("S", "B")

# How much each earlier season counts, by seasons before the current one.
SEASON_WEIGHTS = {1: 0.8, 2: 0.6, 3: 0.4}
SPLIT_KEYS = ("bat_vs_lhp", "bat_vs_rhp", "pit_vs_lhh", "pit_vs_rhh")
HITTER_SPLIT_COUNTS = ("pa", "so", "bb", "hbp", "1b", "2b", "3b", "hr")
PITCHER_SPLIT_COUNTS = ("tbf", "so", "bb", "hbp", "hr", "h")

# Plate appearances (hitters) or batters faced (pitchers) of overall card mixed into each platoon split.
PLATOON_REGRESSION_PA = 400

# League handedness cells, batter side then pitcher hand. Each split is regressed toward the card
# moved by its cell's league edge, so every split carries that edge once; the matchup takes it
# back out of the pitcher's split, so a plate appearance counts it once, not twice.
PLATOON_CELLS = ("LvL", "LvR", "RvL", "RvR")
# Below this many plate appearances in any cell, the season's league edge is left out.
PLATOON_CELL_MIN_PA = 1000
PLATOON_COUNT_STATS = ("pa", "so", "bb", "hbp", "1b", "2b", "3b", "hr")
HITTER_RATE_KEYS = ("k", "bb", "hbp", "single", "double", "triple", "hr", "bip_out")


def _number(stats, key):
    try:
        return float(stats.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def hitter_rates(hit_stats):
    """Eight outcome rates per plate appearance, summing to 1. None without plate appearances."""
    if not hit_stats:
        return None
    pa = _number(hit_stats, "pa")
    if pa <= 0:
        return None

    rates = {
        "k": _number(hit_stats, "so") / pa,
        "bb": _number(hit_stats, "bb") / pa,
        "hbp": _number(hit_stats, "hbp") / pa,
        "single": _number(hit_stats, "1b") / pa,
        "double": _number(hit_stats, "2b") / pa,
        "triple": _number(hit_stats, "3b") / pa,
        "hr": _number(hit_stats, "hr") / pa,
    }
    rates["bip_out"] = 1 - sum(rates.values())
    return rates


def pitcher_rates(pitch_stats):
    """Outcome rates per batter faced; h is hits that are not home runs. None without batters faced."""
    if not pitch_stats:
        return None
    tbf = _number(pitch_stats, "tbf")
    if tbf <= 0:
        return None

    hr = _number(pitch_stats, "hr")
    return {
        "k": _number(pitch_stats, "so") / tbf,
        "bb": _number(pitch_stats, "bb") / tbf,
        "hbp": _number(pitch_stats, "hbp") / tbf,
        "hr": hr / tbf,
        "h": (_number(pitch_stats, "h") - hr) / tbf,
    }


def regress_split(split_rates, overall_rates, n):
    """
    One platoon split regressed toward the overall card:
    regressed = (n * split + PLATOON_REGRESSION_PA * overall) / (n + PLATOON_REGRESSION_PA),
    then renormalized so the rates sum to 1. n is the split's PA or BF.
    Pitcher rates leave out the outs in play, so that remainder is regressed the same way
    and counts toward the sum. A split with no PA or BF is the overall card.
    """
    if overall_rates is None:
        return None
    if not split_rates or n <= 0:
        return dict(overall_rates)

    r = PLATOON_REGRESSION_PA
    regressed = {key: (n * split_rates[key] + r * overall) / (n + r) for key, overall in overall_rates.items()}
    remainder = (n * (1 - sum(split_rates.values())) + r * (1 - sum(overall_rates.values()))) / (n + r)
    total = sum(regressed.values()) + max(remainder, 0.0)
    return {key: rate / total for key, rate in regressed.items()}


def split_count(split_stats, key):
    """The split's PA or BF, 0 when the split is missing."""
    return int(_number(split_stats or {}, key))


def hitter_split_rates(split_stats, overall_rates):
    """Hitter rates versus one pitcher hand, regressed by the split's plate appearances."""
    return regress_split(hitter_rates(split_stats), overall_rates, split_count(split_stats, "pa"))


def pitcher_split_rates(split_stats, overall_rates):
    """Pitcher rates versus one batter side, regressed by the split's batters faced."""
    return regress_split(pitcher_rates(split_stats), overall_rates, split_count(split_stats, "tbf"))


def platoon_cell(batter_side, pitcher_hand):
    """The league handedness cell for a batter hitting from batter_side against a pitcher throwing pitcher_hand, as LvR."""
    if batter_side not in ("L", "R") or pitcher_hand not in ("L", "R"):
        return None
    return f"{batter_side}v{pitcher_hand}"


def league_platoon_cells(rows):
    """
    The season's league line in each handedness cell, from every hitter's splits.
    rows are (Player.bats, PlayerStatSeason.split_stats). A batter counts on the side he
    hits from, so a switch hitter's line against left-handers is in the right-handed cell.
    Each cell is {"pa": its plate appearances, and the eight hitter rates}; a cell nobody hit in is left out.
    """
    totals = {}
    for bats, split_stats in rows:
        for hand, key in (("L", "bat_vs_lhp"), ("R", "bat_vs_rhp")):
            split = (split_stats or {}).get(key)
            cell = platoon_cell(batting_side(bats, hand), hand)
            if not split or cell is None:
                continue
            summed = totals.setdefault(cell, {})
            for stat in PLATOON_COUNT_STATS:
                summed[stat] = summed.get(stat, 0.0) + _number(split, stat)
    cells = {}
    for cell, summed in sorted(totals.items()):
        rates = hitter_rates(summed)
        if rates is not None:
            cells[cell] = dict(rates, pa=int(summed["pa"]))
    return cells


def platoon_baselines(cells):
    """
    {"overall": the league line, "cells": {cell: its line}} from stored league_platoon_cells,
    with the overall line the PA-weighted mean of the four cells. None unless all four
    cells have PLATOON_CELL_MIN_PA, so a thin season leaves the league edge out.
    """
    if not cells or any((cells.get(cell) or {}).get("pa", 0) < PLATOON_CELL_MIN_PA for cell in PLATOON_CELLS):
        return None
    total = sum(cells[cell]["pa"] for cell in PLATOON_CELLS)
    lines = {cell: {key: cells[cell][key] for key in HITTER_RATE_KEYS} for cell in PLATOON_CELLS}
    overall = {key: sum(cells[cell]["pa"] * lines[cell][key] for cell in PLATOON_CELLS) / total for key in HITTER_RATE_KEYS}
    return {"overall": overall, "cells": lines}


def pitcher_view(hitter_shaped):
    """A hitter-keyed line in the pitcher card's keys: h is the hits that are not home runs."""
    return {
        "k": hitter_shaped["k"],
        "bb": hitter_shaped["bb"],
        "hbp": hitter_shaped["hbp"],
        "hr": hitter_shaped["hr"],
        "h": hitter_shaped["single"] + hitter_shaped["double"] + hitter_shaped["triple"],
    }


def _odds(rate):
    return rate / (1 - rate)


def _from_odds(odds):
    return odds / (1 + odds)


def _shift(rates, toward, away):
    """
    Each rate's odds times odds(toward) / odds(away), the way log5 moves a rate.
    Hitter rates keep bip_out as the remainder; either kind is scaled down if the events pass 1.
    """
    events = [key for key in rates if key != "bip_out"]
    shifted = {}
    for key in events:
        rate = rates[key]
        if rate <= 0 or rate >= 1 or not 0 < toward[key] < 1 or not 0 < away[key] < 1:
            shifted[key] = rate
        else:
            shifted[key] = _from_odds(_odds(rate) * _odds(toward[key]) / _odds(away[key]))
    total = sum(shifted.values())
    if total > 1:
        shifted = {key: rate / total for key, rate in shifted.items()}
        total = 1.0
    if "bip_out" in rates:
        shifted["bip_out"] = 1 - total
    return shifted


def _cell_lines(rates, baselines, cell):
    """The overall and cell lines in the keys `rates` uses."""
    overall, line = baselines["overall"], baselines["cells"][cell]
    if "bip_out" in rates or "single" in rates:
        return overall, line
    return pitcher_view(overall), pitcher_view(line)


def add_platoon_edge(rates, baselines, cell):
    """Rates moved by the league's edge in this handedness cell. Hitter or pitcher rates."""
    overall, line = _cell_lines(rates, baselines, cell)
    return _shift(rates, line, overall)


def remove_platoon_edge(rates, baselines, cell):
    """Rates with the league's edge in this handedness cell taken back out. Undoes add_platoon_edge."""
    overall, line = _cell_lines(rates, baselines, cell)
    return _shift(rates, overall, line)


def batting_side(bats, throws):
    """
    The side a batter hits from against a pitcher who throws `throws`.
    A switch hitter bats from the side opposite the pitcher's arm. None when it cannot be known.
    """
    bats = (bats or "").upper()[:1]
    throws = (throws or "").upper()[:1]
    if bats in SWITCH_HITTERS:
        return {"L": "R", "R": "L"}.get(throws)
    if bats in ("L", "R"):
        return bats
    return None


def plate_appearance_rates(batter, pitcher, bats, throws, platoon=None):
    """
    The rates for one plate appearance:
    {"hitter_rates": the batter's split versus the pitcher's throwing hand,
     "pitcher_rates": the pitcher's split versus the side the batter hits from}.
    ``batter`` is a hitting talent block (``rates``, ``vs_lhp``, ``vs_rhp``) and
    ``pitcher`` a pitching one (``rates``, ``vs_lhh``, ``vs_rhh``). ``bats`` is L, R,
    or S for a switch hitter. When a hand is unknown, or the card has no split,
    the overall card is used. ``platoon`` is the season's platoon_baselines.
    When both splits are used the pitcher's split gives back the league edge,
    so the edge counts once.
    """
    throws = (throws or "").upper()[:1]
    side = batting_side(bats, throws)
    hitter_split = {"L": batter.get("vs_lhp"), "R": batter.get("vs_rhp")}.get(throws)
    pitcher_split = {"L": pitcher.get("vs_lhh"), "R": pitcher.get("vs_rhh")}.get(side)
    if platoon and hitter_split and pitcher_split:
        pitcher_split = remove_platoon_edge(pitcher_split, platoon, platoon_cell(side, throws))
    return {
        "hitter_rates": hitter_split or batter["rates"],
        "pitcher_rates": pitcher_split or pitcher["rates"],
    }


def pooled_splits(player, year):
    """Each split's counts summed over the three seasons before ``year``, weighted."""
    pooled = {}
    for row in player.stat_seasons.all():
        if row.is_career or not (row.classification or "").lower().startswith("1-"):
            continue
        weight = SEASON_WEIGHTS.get(year - row.season)
        if not weight or not row.split_stats:
            continue
        for key in SPLIT_KEYS:
            split = row.split_stats.get(key)
            if not split:
                continue
            counts = HITTER_SPLIT_COUNTS if key.startswith("bat") else PITCHER_SPLIT_COUNTS
            held = pooled.setdefault(key, {stat: 0.0 for stat in counts})
            for stat in counts:
                held[stat] += weight * _number(split, stat)
    return pooled


def _prior(overall, platoon, cell):
    if overall is None or platoon is None or cell is None:
        return overall
    return add_platoon_edge(overall, platoon, cell)


def _rounded(rates):
    if rates is None:
        return None
    if "bip_out" in rates:
        from npl.cards import closed_hitter_rates

        return closed_hitter_rates(rates)
    return {key: round(value, 6) for key, value in rates.items()}


def hitter_splits(overall, splits, bats, platoon):
    """``vs_lhp`` and ``vs_rhp`` for a hitting talent block."""
    out = {}
    for hand in ("lhp", "rhp"):
        pitcher_hand = hand[0].upper()
        cell = platoon_cell(batting_side(bats, pitcher_hand), pitcher_hand)
        split = splits.get(f"bat_vs_{hand}")
        out[f"vs_{hand}"] = _rounded(hitter_split_rates(split, _prior(overall, platoon, cell)))
        out[f"pa_vs_{hand}"] = round(split_count(split, "pa"), 1)
    return out


def pitcher_splits(overall, splits, throws, platoon):
    """``vs_lhh`` and ``vs_rhh`` for a pitching talent block."""
    out = {}
    throws = (throws or "").upper()[:1]
    for side in ("lhh", "rhh"):
        cell = platoon_cell(side[0].upper(), throws)
        split = splits.get(f"pit_vs_{side}")
        out[f"vs_{side}"] = _rounded(pitcher_split_rates(split, _prior(overall, platoon, cell)))
        out[f"bf_vs_{side}"] = round(split_count(split, "tbf"), 1)
    return out


def season_baselines(year):
    """platoon_baselines from the newest stored league line before ``year``, or None."""
    from npl.models import LeaguePlatoonLine

    for line in LeaguePlatoonLine.objects.filter(season__lt=year).order_by("-season")[:3]:
        baselines = platoon_baselines(line.cells)
        if baselines:
            return baselines
    return None


def store_league_line(season):
    """Sum every hitter's ``season`` splits into the league line and save it. Returns the cells."""
    from npl.models import LeaguePlatoonLine, PlayerStatSeason

    rows = (
        PlayerStatSeason.objects.filter(season=season, is_career=False, classification__istartswith="1-")
        .exclude(split_stats__isnull=True)
        .select_related("player")
    )
    cells = league_platoon_cells((row.player.bats, row.split_stats) for row in rows)
    if cells:
        LeaguePlatoonLine.objects.update_or_create(season=season, defaults={"cells": cells})
    return cells
