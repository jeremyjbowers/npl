"""Weekly cards: a player's true talent from his major-league history, updated each week.

A card is what the Sunday sim hands the engine, and what a manager reads
during the week.

True talent is one pool of evidence. The current season counts in full.
The three seasons before it count 0.8, 0.6 and 0.4 of their playing time.
Each rate is then pulled toward the league by a fixed amount of league-average
playing time, sized to how fast that rate becomes reliable: strikeouts settle
in about 60 plate appearances, a hitter's BABIP takes hundreds, and a
pitcher's BABIP is mostly noise. The pull never shrinks, so a hot month moves
a card only as far as the evidence supports, and a rookie with no history
starts at league average.

Week 1 folds nothing in from the current season, because none has been played.
Each later card uses the season through the previous card, so this week's
games never come from this week's box scores.
"""

WEEKS = 27

# How much each season counts, by seasons before the current one.
SEASON_WEIGHTS = (1.0, 0.8, 0.6, 0.4)

# League rates per plate appearance. These match the engine's log5 baseline.
LEAGUE_K = 0.226
LEAGUE_BB = 0.084
LEAGUE_HBP = 0.011
LEAGUE_HR = 0.031
LEAGUE_NON_HR_HITS = 0.192
LEAGUE_BIP = 1 - (LEAGUE_K + LEAGUE_BB + LEAGUE_HBP + LEAGUE_HR)
LEAGUE_BABIP = LEAGUE_NON_HR_HITS / LEAGUE_BIP
LEAGUE_DOUBLE_SHARE = 0.22
LEAGUE_TRIPLE_SHARE = 0.025
LEAGUE_GB = 0.43
LEAGUE_FB = 0.36
LEAGUE_LD = 0.21
LEAGUE_HR_PER_FB = 0.11
FIP_CONSTANT = 3.10

# League-average playing time mixed into each rate. Hitters in plate appearances,
# pitchers in batters faced, BABIP in balls in play, the extra-base mix in hits.
HITTER_REGRESSION = {
    "k": 60,
    "bb": 120,
    "hbp": 240,
    "hr": 170,
    "babip": 400,
    "double": 150,
    "triple": 300,
}
PITCHER_REGRESSION = {
    "k": 70,
    "bb": 170,
    "hbp": 400,
    "hr": 600,
    "babip": 800,
}
BATTED_BALL_REGRESSION = 150

# A pitcher's home runs move this far toward league HR/FB on his own fly balls,
# the xFIP idea, before the regression above.
PITCHER_HR_PER_FB_WEIGHT = 0.5

# Steal success is regressed toward a league-average base stealer.
STEAL_PRIOR_ATTEMPTS = 10
STEAL_PRIOR_SUCCESS_RATE = 0.72

HITTER_KEYS = ("pa", "k", "bb", "hbp", "hr", "single", "double", "triple", "gb", "fb", "ld", "sb", "cs")
PITCHER_KEYS = ("bf", "ip", "k", "bb", "hbp", "hr", "h", "gb", "fb", "ld", "g", "gs", "pitches")
HITTER_RATE_KEYS = ("k", "bb", "hbp", "single", "double", "triple", "hr", "bip_out")
PITCHER_RATE_KEYS = ("k", "bb", "hbp", "hr", "h")


def _number(line, *keys):
    for key in keys:
        value = (line or {}).get(key)
        if value in (None, ""):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _percent(value):
    """Accept 22.5 or 0.225 and return a fraction."""
    if value is None:
        return None
    number = float(value)
    return number / 100.0 if abs(number) > 1 else number


def empty_hitter():
    return {key: 0.0 for key in HITTER_KEYS}


def empty_pitcher():
    return {key: 0.0 for key in PITCHER_KEYS}


def _add(left, right, keys):
    return {key: float(left.get(key, 0) or 0) + float(right.get(key, 0) or 0) for key in keys}


def _scale(counts, weight, keys):
    return {key: float(counts.get(key, 0) or 0) * weight for key in keys}


def _delta(current, previous, keys):
    return {key: max(0.0, float(current.get(key, 0) or 0) - float(previous.get(key, 0) or 0)) for key in keys}


def hitter_counts(line):
    """Plate-appearance evidence from one season line. A missing count uses the league rate."""
    if not line:
        return empty_hitter()
    pa = _number(line, "plate_appearances", "pa") or 0.0
    if pa <= 0:
        return empty_hitter()
    k = _number(line, "so")
    if k is None:
        k_pct = _percent(_number(line, "k_pct"))
        k = (LEAGUE_K if k_pct is None else k_pct) * pa
    bb = _number(line, "bb")
    if bb is None:
        bb_pct = _percent(_number(line, "bb_pct"))
        bb = (LEAGUE_BB if bb_pct is None else bb_pct) * pa
    hbp = _number(line, "hbp")
    if hbp is None:
        hbp = LEAGUE_HBP * pa
    hr = _number(line, "hr") or 0.0
    bip = max(pa - k - bb - hbp - hr, 0.0)
    hits = _number(line, "hits", "h")
    doubles = _number(line, "2b")
    triples = _number(line, "3b")
    if hits is not None and doubles is not None and triples is not None:
        non_hr = max(hits - hr, 0.0)
        single = max(non_hr - doubles - triples, 0.0)
    else:
        babip = _number(line, "babip")
        non_hr = (LEAGUE_BABIP if babip is None else babip) * bip
        doubles = non_hr * LEAGUE_DOUBLE_SHARE
        triples = non_hr * LEAGUE_TRIPLE_SHARE
        single = non_hr - doubles - triples
    return {
        "pa": pa,
        "k": k,
        "bb": bb,
        "hbp": hbp,
        "hr": hr,
        "single": single,
        "double": doubles,
        "triple": triples,
        "gb": _number(line, "gb") or 0.0,
        "fb": _number(line, "fb") or 0.0,
        "ld": _number(line, "ld") or 0.0,
        "sb": _number(line, "sb") or 0.0,
        "cs": _number(line, "cs") or 0.0,
    }


def pitcher_counts(line):
    """Batters-faced evidence from one season line."""
    if not line:
        return empty_pitcher()
    ip = _number(line, "ip") or 0.0
    if ip <= 0:
        return empty_pitcher()
    k = _number(line, "k", "so")
    if k is None:
        k = (_number(line, "k_9") or 0.0) * ip / 9.0
    bb = _number(line, "bb")
    if bb is None:
        bb = (_number(line, "bb_9") or 0.0) * ip / 9.0
    hr = _number(line, "hra", "hr")
    if hr is None:
        hr = (_number(line, "hr_9") or 0.0) * ip / 9.0
    hits = _number(line, "ha", "h") or 0.0
    hbp = _number(line, "hbp")
    if hbp is None:
        hbp = 0.3 * ip / 9.0
    bf = _number(line, "tbf", "bf")
    if not bf:
        bf = 3 * ip + hits + bb + hbp
    return {
        "bf": bf,
        "ip": ip,
        "k": k,
        "bb": bb,
        "hbp": hbp,
        "hr": hr,
        "h": max(hits - hr, 0.0),
        "gb": _number(line, "gb") or 0.0,
        "fb": _number(line, "fb") or 0.0,
        "ld": _number(line, "ld") or 0.0,
        "g": _number(line, "g") or 0.0,
        "gs": _number(line, "gs") or 0.0,
        "pitches": _number(line, "pitches") or 0.0,
    }


def pooled(lines, counter, keys):
    """
    ``lines`` is a list of (line, seasons back). The current season is 0 back.
    Returns the weighted counts and the weighted playing time before the current season.
    """
    total = {key: 0.0 for key in keys}
    for line, back in lines:
        if back >= len(SEASON_WEIGHTS):
            continue
        total = _add(total, _scale(counter(line), SEASON_WEIGHTS[back], keys), keys)
    return total


def _regressed(count, sample, league, amount):
    return (count + league * amount) / (sample + amount)


def batted_ball_rates(counts):
    """Ground-ball, fly-ball and line-drive shares, regressed toward the league."""
    total = counts.get("gb", 0) + counts.get("fb", 0) + counts.get("ld", 0)
    amount = BATTED_BALL_REGRESSION
    shares = {
        "gb": _regressed(counts.get("gb", 0), total, LEAGUE_GB, amount),
        "fb": _regressed(counts.get("fb", 0), total, LEAGUE_FB, amount),
        "ld": _regressed(counts.get("ld", 0), total, LEAGUE_LD, amount),
    }
    scale = sum(shares.values())
    gb = round(shares["gb"] / scale, 6)
    fb = round(shares["fb"] / scale, 6)
    return {"gb": gb, "fb": fb, "ld": 1.0 - gb - fb}


def hitter_talent_rates(counts):
    """The eight engine rates per plate appearance. They sum to 1."""
    pa = counts.get("pa", 0)
    r = HITTER_REGRESSION
    k = _regressed(counts["k"], pa, LEAGUE_K, r["k"])
    bb = _regressed(counts["bb"], pa, LEAGUE_BB, r["bb"])
    hbp = _regressed(counts["hbp"], pa, LEAGUE_HBP, r["hbp"])
    hr = _regressed(counts["hr"], pa, LEAGUE_HR, r["hr"])
    bip_rate = max(1.0 - (k + bb + hbp + hr), 0.0)
    hits = counts["single"] + counts["double"] + counts["triple"]
    bip = max(pa - counts["k"] - counts["bb"] - counts["hbp"] - counts["hr"], 0.0)
    babip = _regressed(hits, bip, LEAGUE_BABIP, r["babip"])
    non_hr = babip * bip_rate
    double_share = _regressed(counts["double"], hits, LEAGUE_DOUBLE_SHARE, r["double"])
    triple_share = _regressed(counts["triple"], hits, LEAGUE_TRIPLE_SHARE, r["triple"])
    rates = {
        "k": k,
        "bb": bb,
        "hbp": hbp,
        "single": non_hr * max(1.0 - double_share - triple_share, 0.0),
        "double": non_hr * double_share,
        "triple": non_hr * triple_share,
        "hr": hr,
    }
    return closed_hitter_rates(rates)


def closed_hitter_rates(rates):
    """Rounded event rates, with outs in play the exact remainder so the eight sum to 1."""
    events = {key: round(value, 6) for key, value in rates.items() if key != "bip_out"}
    events["bip_out"] = max(1.0 - sum(events.values()), 0.0)
    return events


def pitcher_talent_rates(counts):
    """The five engine rates per batter faced. ``h`` is hits that are not home runs."""
    bf = counts.get("bf", 0)
    r = PITCHER_REGRESSION
    k = _regressed(counts["k"], bf, LEAGUE_K, r["k"])
    bb = _regressed(counts["bb"], bf, LEAGUE_BB, r["bb"])
    hbp = _regressed(counts["hbp"], bf, LEAGUE_HBP, r["hbp"])
    home_runs = counts["hr"]
    if counts.get("fb", 0) > 0:
        expected = counts["fb"] * LEAGUE_HR_PER_FB
        home_runs = home_runs + PITCHER_HR_PER_FB_WEIGHT * (expected - home_runs)
    hr = _regressed(home_runs, bf, LEAGUE_HR, r["hr"])
    bip_rate = max(1.0 - (k + bb + hbp + hr), 0.0)
    bip = max(bf - counts["k"] - counts["bb"] - counts["hbp"] - counts["hr"], 0.0)
    babip = _regressed(counts["h"], bip, LEAGUE_BABIP, r["babip"])
    rates = {"k": k, "bb": bb, "hbp": hbp, "hr": hr, "h": babip * bip_rate}
    return {key: round(value, 5) for key, value in rates.items()}


def hitter_display(rates, sample):
    """What a manager reads: the rates above as a slash line."""
    ab_share = max(1.0 - rates["bb"] - rates["hbp"], 1e-9)
    hits = rates["single"] + rates["double"] + rates["triple"] + rates["hr"]
    bases = rates["single"] + 2 * rates["double"] + 3 * rates["triple"] + 4 * rates["hr"]
    bip = max(1.0 - rates["k"] - rates["bb"] - rates["hbp"] - rates["hr"], 1e-9)
    return {
        "pa": round(sample, 1),
        "k_pct": round(100.0 * rates["k"], 1),
        "bb_pct": round(100.0 * rates["bb"], 1),
        "hr_pa": round(rates["hr"], 4),
        "babip": round((hits - rates["hr"]) / bip, 3),
        "avg": round(hits / ab_share, 3),
        "obp": round(hits + rates["bb"] + rates["hbp"], 3),
        "slg": round(bases / ab_share, 3),
    }


def pitcher_display(rates, sample_ip):
    """Per-nine numbers and FIP from per-batter rates."""
    on_base = rates["bb"] + rates["hbp"] + rates["hr"] + rates["h"]
    out_rate = max(1.0 - on_base, 1e-9)
    per_nine = 27.0 / out_rate
    k9 = rates["k"] * per_nine
    bb9 = rates["bb"] * per_nine
    hbp9 = rates["hbp"] * per_nine
    hr9 = rates["hr"] * per_nine
    h9 = (rates["h"] + rates["hr"]) * per_nine
    fip = (13 * hr9 + 3 * (bb9 + hbp9) - 2 * k9) / 9.0 + FIP_CONSTANT
    return {
        "ip": round(sample_ip, 1),
        "k_9": round(k9, 2),
        "bb_9": round(bb9, 2),
        "hr_9": round(hr9, 2),
        "h_9": round(h9, 2),
        "fip": round(fip, 2),
    }


def running(counts, spd=None):
    attempts = counts.get("sb", 0) + counts.get("cs", 0)
    success = (counts.get("sb", 0) + STEAL_PRIOR_ATTEMPTS * STEAL_PRIOR_SUCCESS_RATE) / (attempts + STEAL_PRIOR_ATTEMPTS)
    on_first = counts.get("single", 0) + counts.get("bb", 0) + counts.get("hbp", 0)
    return {
        "steal_success": round(success, 3),
        "steal_attempt_rate": round(attempts / on_first, 3) if on_first > 0 else None,
        "spd": spd,
    }


def fatigue_profile(current, history, age):
    """
    The sample the engine draws a pitcher's leash from.
    The current season and the history are pitch counts per appearance.
    A pitcher who started at least half his games is a starter.
    """
    games = current.get("g", 0) + history.get("g", 0)
    starts = current.get("gs", 0) + history.get("gs", 0)
    role = "starter" if games > 0 and starts * 2 >= games else "reliever"
    default = 95.0 if role == "starter" else 18.0

    def per_appearance(counts):
        if counts.get("g", 0) <= 0 or counts.get("pitches", 0) <= 0:
            return None
        return counts["pitches"] / counts["g"]

    season = per_appearance(current)
    career = per_appearance(history)
    return {
        "role": role,
        "age": int(age or 28),
        "season_pitches_per_appearance": round(season if season is not None else (career or default), 1),
        "career_pitches_per_appearance": round(career if career is not None else (season or default), 1),
        "season_appearances": int(current.get("g", 0)),
    }


def prior_weight(history_sample, season_sample):
    """Share of the card's evidence that comes from seasons before this one."""
    total = history_sample + season_sample
    if total <= 0:
        return 1.0
    return round(history_sample / total, 3)


def blend_sentence(share, week):
    percent = round(share * 100)
    if week <= 1:
        return "Week 1 has no current season yet, so the card is the seasons before it, regressed to the league."
    return (
        f"This card is {percent}% earlier seasons and {100 - percent}% this season "
        "through the previous card, regressed to the league."
    )


def _history(lines):
    return [(line, back) for line, back in lines if back >= 1]


def build_side(history_lines, live_line, previous_counts, week, *, kind, age=None, spd=None):
    """
    One side of a card. ``history_lines`` is a list of (line, seasons back), 1 to 3.
    ``previous_counts`` is last week's observed season line. Without it, a later
    week can still publish talent, but it cannot say what was new this week.
    """
    if kind == "hit":
        counter, keys, sample_key = hitter_counts, HITTER_KEYS, "pa"
    else:
        counter, keys, sample_key = pitcher_counts, PITCHER_KEYS, "bf"
    history = pooled(_history(history_lines), counter, keys)
    season = counter(live_line)
    has_history = history.get(sample_key, 0) > 0
    has_season = season.get(sample_key, 0) > 0
    if not has_history and not has_season:
        return None
    live = season if week > 1 else (empty_hitter() if kind == "hit" else empty_pitcher())
    evidence = _add(history, live, keys)
    usage_known = week <= 1 or previous_counts is not None
    if week <= 1 or previous_counts is None:
        week_counts = empty_hitter() if kind == "hit" else empty_pitcher()
    else:
        week_counts = _delta(season, previous_counts, keys)

    if kind == "hit":
        rates = hitter_talent_rates(evidence)
        talent = hitter_display(rates, evidence["pa"])
        talent["running"] = running(evidence, spd)
        prior = hitter_display(hitter_talent_rates(history), history["pa"]) if has_history else None
    else:
        rates = pitcher_talent_rates(evidence)
        talent = pitcher_display(rates, evidence["ip"])
        talent["fatigue"] = fatigue_profile(season, history, age)
        prior = pitcher_display(pitcher_talent_rates(history), history["ip"]) if has_history else None
    talent["rates"] = rates
    talent["batted_balls"] = batted_ball_rates(evidence)
    return {
        "talent": talent,
        "prior": prior,
        "prior_weight": prior_weight(history.get(sample_key, 0), live.get(sample_key, 0)),
        "week": {key: round(value, 3) for key, value in week_counts.items()},
        "season": {key: round(value, 3) for key, value in season.items()},
        "usage_known": usage_known,
    }


def build_card(hit_history, live_hit, previous_hit, pitch_history, live_pitch, previous_pitch, week, *, age=None, spd=None):
    """The stored card for one player and one week. Histories are lists of (line, seasons back)."""
    hitting = build_side(hit_history or [], live_hit, previous_hit, week, kind="hit", spd=spd)
    pitching = build_side(pitch_history or [], live_pitch, previous_pitch, week, kind="pitch", age=age)
    main = pitching if (pitching and not hitting) else hitting
    share = main["prior_weight"] if main else 1.0
    if hitting and pitching and pitching["season"].get("bf", 0) > hitting["season"].get("pa", 0):
        share = pitching["prior_weight"]
    return {
        "week": week,
        "prior_weight": share,
        "prior_percent": round(share * 100),
        "summary": blend_sentence(share, week),
        "hitting": hitting,
        "pitching": pitching,
    }


def majors_line(player, year, side):
    """The majors line already stored on the player, or None."""
    lines = player.hit_stats() if side == "hit" else player.pit_stats()
    chosen = None
    for line in lines:
        if int(line.get("year") or 0) != int(year):
            continue
        if line.get("type") not in (None, "", "majors"):
            continue
        chosen = line
    return chosen


def history_lines(player, year, side):
    """(line, seasons back) for the three seasons before ``year``."""
    found = []
    for back in range(1, len(SEASON_WEIGHTS)):
        line = majors_line(player, year - back, side)
        if line:
            found.append((line, back))
    return found
