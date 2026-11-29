"""Defense ratings, slotted by position, from FanGraphs fielding runs.

Ported from ULMG's cards (jeremyjbowers/ulmg, ulmg/cards.py) so both leagues
rate fielders the same way. A rating is fielding runs over a full season at
that position, regressed toward average, with the defensive spectrum filling
the positions he did not play. A shortstop rated 0 is worth +18 runs at first
base and +13 in center, because those positions are easier.

NPL pools the three seasons before the current one, weighted 0.8, 0.6 and 0.4,
and does not use the current season. Ratings are fixed for the whole season,
and every number is shown on the player's card.

The engine adds the nine fielders' ratings and moves 0.002 of a plate
appearance from hits to outs per point, so the card hands it runs / 10.
"""

FULL_SEASON_INNINGS = 1300
DEFENSE_REGRESSION_INNINGS = 600

# How much each earlier season counts, by seasons before the current one.
SEASON_WEIGHTS = {1: 0.8, 2: 0.6, 3: 0.4}

# Runs added to a shortstop's rating when he is slotted at each position.
SPECTRUM_GAINS = {
    "SS": 0,
    "2B": 12,
    "CF": 13,
    "3B": 15,
    "RF": 16,
    "LF": 17,
    "1B": 18,
}

CATCHER = "C"
FIRST_BASE = "1B"
INFIELD_POSITIONS = ("1B", "2B", "3B", "SS")
OUTFIELD_POSITIONS = ("LF", "CF", "RF")

# An outfielder is listed at 2B, 3B, or SS when his rating there is better than this.
# First base stays listed either way. A rating of -1.0 is not better than -1.
OUTFIELDER_INFIELD_CUTOFF = -1

# Range at these positions can anchor the spectrum. Scooping and catching cannot:
# a 1B or C rating qualifies him only at that position unless he also played one of these.
# An outfield anchor fills the outfield and first base. It does not fill 2B, 3B, or SS.
SPECTRUM_POSITIONS = ("2B", "3B", "SS", "LF", "CF", "RF")

# The infield spots an outfielder is rated at only when he played one of them.
INFIELD_RANGE_POSITIONS = ("2B", "3B", "SS")

# A left-handed thrower can play first base and the outfield.
LEFTY_BLOCKED_POSITIONS = ("2B", "3B", "SS", "C")

# The spectrum already treats the outfield as easier than the infield.
# An infielder gives back this many runs on top of that when he is read out there.
INF_TO_OF_PENALTY = 5

# Display and tie-break order for card defense.
DEFENSE_POSITIONS = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"]


def _number(stats, key):
    try:
        return float(stats.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def fg_innings(value):
    """FanGraphs writes innings as whole.outs, so 300.1 is 300 and one third."""
    if value in (None, ""):
        return 0.0
    value = float(value)
    whole = int(value)
    outs = round((value - whole) * 10)
    return whole + outs / 3


def fielding_from_stats(fielding_stats):
    """Map stored FanGraphs fielding rows to {position: (innings, fielding runs)} for fielding positions."""
    fielding = {}
    for position, row in (fielding_stats or {}).items():
        if position not in DEFENSE_POSITIONS:
            continue
        innings = fg_innings(row.get("inn"))
        if innings <= 0:
            continue
        fielding[position] = (innings, _number(row, "frp"))
    return fielding


def position_rating(runs, innings):
    """Fielding runs per inning, scaled to a full season and regressed toward average."""
    return runs * FULL_SEASON_INNINGS / (innings + DEFENSE_REGRESSION_INNINGS)


def primary_position(fielding):
    """The position with the most innings, or None for a player with no fielding row."""
    if not fielding:
        return None
    return max(DEFENSE_POSITIONS, key=lambda pos: (fielding.get(pos, (0, 0))[0], -DEFENSE_POSITIONS.index(pos)))


def spectrum_anchor(fielding):
    """The spectrum position he played the most, or None when he only played 1B and/or C."""
    played = [position for position in SPECTRUM_POSITIONS if position in (fielding or {})]
    if not played:
        return None
    return max(played, key=lambda position: (fielding[position][0], -SPECTRUM_POSITIONS.index(position)))


def infield_anchor(fielding):
    """The 2B, 3B, or SS he played the most, or None when he never played them."""
    played = [position for position in INFIELD_RANGE_POSITIONS if position in (fielding or {})]
    if not played:
        return None
    return max(played, key=lambda position: (fielding[position][0], -INFIELD_RANGE_POSITIONS.index(position)))


def _spectrum_ratings(anchor, base_rating, fielding):
    """Slotted runs from one anchor. Catcher is left unset."""
    ratings = {}
    for slot in DEFENSE_POSITIONS:
        if slot == CATCHER:
            continue
        spectrum = base_rating + SPECTRUM_GAINS[slot] - SPECTRUM_GAINS[anchor]
        if slot == anchor:
            rating = base_rating
        elif slot in fielding:
            innings, runs = fielding[slot]
            rating = (runs * FULL_SEASON_INNINGS + DEFENSE_REGRESSION_INNINGS * spectrum) / (
                innings + DEFENSE_REGRESSION_INNINGS
            )
        else:
            rating = spectrum
        ratings[slot] = _one_decimal(rating)
    return ratings


def _infield_ratings_from_play(fielding):
    """2B, 3B, and SS from innings actually played there.

    The most-played of those is rated from its own innings, and the other two
    slide from that rating. All three are None when he never played them.
    An outfield rating is not mixed in.
    """
    blank = {position: None for position in INFIELD_RANGE_POSITIONS}
    anchor = infield_anchor(fielding)
    if anchor is None:
        return blank
    base = position_rating(fielding[anchor][1], fielding[anchor][0])
    rated = _spectrum_ratings(anchor, base, fielding)
    return {position: rated[position] for position in INFIELD_RANGE_POSITIONS}


def defense_ratings(fielding):
    """
    Slotted defense runs at every position, to one decimal.
    Catcher is rated only from catcher innings and is None for a player who never caught.
    First base and catcher do not anchor the spectrum. A player who only played those
    is rated only there. Innings at 2B, 3B, SS, LF, CF, or RF anchor the spectrum.
    An outfield anchor fills the outfield and first base only. 2B, 3B, and SS stay
    empty unless he played one of them; the most-played of those then anchors the
    other two. When his most-played position is 1B or C, first-base innings stay his
    scooping rating instead of being blended into the anchor.
    A player with no fielding row is a 0 first baseman.
    """
    if not fielding:
        ratings = _spectrum_ratings(FIRST_BASE, 0.0, {})
        ratings[CATCHER] = None
        return ratings

    ratings = {position: None for position in DEFENSE_POSITIONS}
    if CATCHER in fielding:
        innings, runs = fielding[CATCHER]
        ratings[CATCHER] = _one_decimal(position_rating(runs, innings))

    anchor = spectrum_anchor(fielding)
    primary = primary_position(fielding)
    if anchor is None:
        if FIRST_BASE in fielding:
            innings, runs = fielding[FIRST_BASE]
            ratings[FIRST_BASE] = _one_decimal(position_rating(runs, innings))
        return ratings

    base_rating = position_rating(fielding[anchor][1], fielding[anchor][0])
    ratings.update(_spectrum_ratings(anchor, base_rating, fielding))
    if FIRST_BASE in fielding and primary in (FIRST_BASE, CATCHER):
        innings, runs = fielding[FIRST_BASE]
        ratings[FIRST_BASE] = _one_decimal(position_rating(runs, innings))
    if anchor in OUTFIELD_POSITIONS:
        ratings.update(_infield_ratings_from_play(fielding))
    return ratings


def _one_decimal(value):
    # Adding 0.0 turns a rounded -0.0 into 0.0 so the card never prints "-0.0".
    return round(value, 1) + 0.0


def sim_defense(card_runs):
    """The engine sums nine fielders and moves 0.002 of a plate appearance per point, so it takes runs / 10."""
    return card_runs / 10


def eligible_positions(primary, defense, throws=None):
    """
    Defensive positions a manager may slot him at. DH is always added by the lineup.
    An outfielder is always listed at first base and the outfield, and at 2B, 3B, or SS
    when his rating there is better than OUTFIELDER_INFIELD_CUTOFF.
    A primary first baseman or catcher is listed only where he has a rating, so scooping
    and catching do not qualify him elsewhere. A left-handed thrower is never listed at
    2B, 3B, SS, or C.
    """
    defense = defense or {}
    if primary in (CATCHER, FIRST_BASE):
        listed = [position for position in DEFENSE_POSITIONS if defense.get(position) is not None]
        if primary == FIRST_BASE and FIRST_BASE not in listed:
            listed = [position for position in DEFENSE_POSITIONS if position == FIRST_BASE or position in listed]
    elif primary in OUTFIELD_POSITIONS:
        listed = []
        for position in DEFENSE_POSITIONS:
            if position in OUTFIELD_POSITIONS or position == FIRST_BASE:
                listed.append(position)
                continue
            if position == CATCHER:
                continue
            runs = slotted_runs(defense, primary, position)
            if runs is not None and runs > OUTFIELDER_INFIELD_CUTOFF:
                listed.append(position)
    elif primary in INFIELD_POSITIONS:
        listed = ["1B", "2B", "3B", "SS", "LF", "CF", "RF"]
        if defense.get(CATCHER) is not None:
            listed = [CATCHER, *listed]
    else:
        listed = [position for position in DEFENSE_POSITIONS if defense.get(position) is not None]
        listed = listed or ["1B", "2B", "3B", "SS", "LF", "CF", "RF"]
    if throws == "L":
        listed = [position for position in listed if position not in LEFTY_BLOCKED_POSITIONS]
    return listed


def slotted_runs(defense, primary, position):
    """Stored spectrum runs at a position, with the infielder-to-outfield penalty applied once."""
    if not defense or defense.get(position) is None:
        return None
    penalty = INF_TO_OF_PENALTY if primary in INFIELD_POSITIONS and position in OUTFIELD_POSITIONS else 0
    return round(defense[position] - penalty, 1) + 0.0


def shown_defense(defense, primary, throws=None):
    """Eligible positions that have a rating, in display order, after the outfield penalty."""
    rows = []
    for position in eligible_positions(primary, defense, throws):
        runs = slotted_runs(defense, primary, position)
        if runs is None:
            continue
        rows.append((position, runs))
    return rows


def pooled_fielding(seasons):
    """
    ``seasons`` is a list of (fielding_stats, seasons back). Returns
    {position: (innings, fielding runs)} with each earlier season weighted.
    """
    pooled = {}
    for fielding_stats, back in seasons:
        weight = SEASON_WEIGHTS.get(back)
        if not weight:
            continue
        for position, (innings, runs) in fielding_from_stats(fielding_stats).items():
            held_innings, held_runs = pooled.get(position, (0.0, 0.0))
            pooled[position] = (held_innings + weight * innings, held_runs + weight * runs)
    return pooled


def listed_primary(position):
    """The position a player with no fielding rows is treated as."""
    raw = (position or "").upper()
    if raw in ("C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"):
        return raw
    if raw in ("OF", "OF-P"):
        return "CF"
    if raw in ("IF", "IF-P", "IF-OF"):
        return "SS"
    if raw.startswith("DH"):
        return "DH"
    return None


def card_defense(player, year):
    """
    The card's defense block: the seasons it used, the primary position, and
    slotted runs at each position. ``rated`` is False when no fielding rows were
    found, so the lineup does not refuse a position on missing data.
    """
    seasons = []
    used = []
    for row in player.stat_seasons.all():
        if row.is_career or not (row.classification or "").lower().startswith("1-"):
            continue
        back = year - row.season
        if back in SEASON_WEIGHTS and row.fielding_stats:
            seasons.append((row.fielding_stats, back))
            used.append(row.season)
    fielding = pooled_fielding(seasons)
    if not fielding:
        primary = listed_primary(getattr(player, "simple_position", None) or player.position)
        return {
            "rated": False,
            "seasons": [],
            "primary": primary,
            "ratings": None,
            "innings": {},
        }
    return {
        "rated": True,
        "seasons": sorted(set(used)),
        "primary": primary_position(fielding),
        "ratings": defense_ratings(fielding),
        "innings": {position: round(innings, 1) for position, (innings, _runs) in fielding.items()},
    }


def position_problem(player, position, block):
    """Why he cannot be filed at ``position``, or None. DH is always allowed."""
    if position in (None, "", "DH"):
        return None
    name = f"{player.first_name} {player.last_name}".strip() or str(player)
    throws = getattr(player, "throws", None)
    if throws == "L" and position in LEFTY_BLOCKED_POSITIONS:
        return f"{name} throws left and cannot play {position}."
    if not block or not block.get("rated"):
        return None
    ratings = block.get("ratings") or {}
    if position == CATCHER and ratings.get(CATCHER) is None:
        return f"{name} has not caught in the majors in the last three seasons and cannot play C."
    if position not in eligible_positions(block.get("primary"), ratings, throws):
        return f"{name} cannot play {position}."
    return None


def engine_rating(block, position):
    """What the engine reads for one fielder at one position: slotted runs / 10. A DH is 0."""
    if position in (None, "", "DH") or not block or not block.get("rated"):
        return 0.0
    runs = slotted_runs(block.get("ratings") or {}, block.get("primary"), position)
    if runs is None:
        return 0.0
    return sim_defense(runs)
