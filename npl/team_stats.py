"""The Stats tab on a team page.

One season at a time, from one source:

* ``mlb``: real major-league lines (ULMG classification ``1-...``) for the
  players on the club now.
* ``sim``: the NPL sim's own lines for the club that season (classification
  ``npl``, with the club on the line), so a player who has since left still
  shows for the year he played here.
* ``proj``: a projection system's line (Steamer or OOPSY, copied from ULMG)
  for the players on the club now.

The ULMG league's own sim (``6-ulmg``) is never imported, so it can't show.
"""

from django.db.models import Q

from npl import models
from npl.game_models import NPL_SIM
from npl.ulmg_import import PROJECTION_LEVELS, PROJECTION_TYPES, hitting_line, pitching_line

SOURCES = (
    ("mlb", "MLB"),
    ("sim", "NPL sim"),
    ("proj", "Projections"),
)

# Projection system key -> ULMG classification, in the order the tabs show.
SYSTEMS = {kind: classification for classification, kind in PROJECTION_TYPES.items()}

# Hitting columns: (label, key, kind). Kinds: count, pct, rate3, rate2, war, ip.
MLB_HITTING = (
    ("PA", "plate_appearances", "count"),
    ("R", "runs", "count"),
    ("HR", "hr", "count"),
    ("RBI", "rbi", "count"),
    ("SB", "sb", "count"),
    ("BB%", "bb_pct", "pct"),
    ("K%", "k_pct", "pct"),
    ("AVG", "avg", "rate3"),
    ("OBP", "obp", "rate3"),
    ("SLG", "slg", "rate3"),
    ("ISO", "iso", "rate3"),
    ("wOBA", "woba", "rate3"),
    ("xwOBA", "xwoba", "rate3"),
    ("wRC+", "wrc_plus", "count"),
    ("WAR", "war", "war"),
)

MLB_PITCHING = (
    ("G", "g", "count"),
    ("GS", "gs", "count"),
    ("IP", "ip", "ip"),
    ("W", "w", "count"),
    ("L", "l", "count"),
    ("SV", "sv", "count"),
    ("K/9", "k_9", "rate2"),
    ("BB/9", "bb_9", "rate2"),
    ("HR/9", "hr_9", "rate2"),
    ("GB%", "gb_pct", "pct"),
    ("ERA", "era", "rate2"),
    ("FIP", "fip", "rate2"),
    ("xFIP", "xfip", "rate2"),
    ("SIERA", "siera", "rate2"),
    ("WHIP", "whip", "rate2"),
    ("WAR", "war", "war"),
)

SIM_HITTING = (
    ("G", "g", "count"),
    ("PA", "pa", "count"),
    ("AB", "ab", "count"),
    ("R", "r", "count"),
    ("H", "h", "count"),
    ("2B", "2b", "count"),
    ("3B", "3b", "count"),
    ("HR", "hr", "count"),
    ("RBI", "rbi", "count"),
    ("BB", "bb", "count"),
    ("K", "k", "count"),
    ("AVG", "avg", "rate3"),
    ("OBP", "obp", "rate3"),
    ("SLG", "slg", "rate3"),
)

SIM_PITCHING = (
    ("W", "w", "count"),
    ("L", "l", "count"),
    ("SV", "sv", "count"),
    ("G", "g", "count"),
    ("GS", "gs", "count"),
    ("IP", "ip_display", "ip"),
    ("H", "h", "count"),
    ("ER", "er", "count"),
    ("BB", "bb", "count"),
    ("K", "k", "count"),
    ("ERA", "era", "rate2"),
    ("WHIP", "whip", "rate2"),
    ("K/9", "k_9", "rate2"),
)

# A pitcher's stray plate appearances aren't a hitting line worth listing.
PITCHER_MIN_PA = 50


def _number(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def format_cell(value, kind):
    """Display text and a numeric sort key. Missing values show a dash and sort last."""
    if kind == "ip" and isinstance(value, str) and value:
        # The sim's own "outs.thirds" display, e.g. "7.2": already one decimal.
        whole, _, part = value.partition(".")
        if whole.isdigit() and part in ("", "0", "1", "2"):
            return {"text": value, "sort": int(whole) + int(part or 0) / 3}
    number = _number(value)
    if number is None:
        return {"text": "—", "sort": ""}
    if kind == "count":
        text = f"{round(number):,}"
    elif kind == "pct":
        text = f"{number:.1f}%"
    elif kind == "rate2":
        text = f"{number:.2f}"
    elif kind == "war":
        text = f"{number:.1f}"
    elif kind == "ip":
        text = f"{number:.1f}"
    else:
        text = f"{number:.3f}"
        if text.startswith("0."):
            text = text[1:]
        elif text.startswith("-0."):
            text = "-" + text[2:]
    return {"text": text, "sort": number}


def _is_pitcher(player):
    return (player.simple_position or player.position or "").upper() in {"P", "SP", "RP"}


def _table(rows, columns, count_key):
    """Rows sorted by playing time; columns no row fills are left out."""
    used = [column for column in columns if any(_number(row["stats"].get(column[1])) is not None
                                                or (column[2] == "ip" and row["stats"].get(column[1]))
                                                for row in rows)]
    rows = sorted(rows, key=lambda row: (-(_number(row["stats"].get(count_key)) or 0), row["player"].name or ""))
    body = []
    for row in rows:
        player = row["player"]
        body.append({
            "player": player,
            "pos": player.simple_position or player.position or "",
            "cells": [format_cell(row["stats"].get(key), kind) for _, key, kind in used],
        })
    return {"columns": [{"label": label, "kind": kind} for label, _, kind in used], "rows": body}


def _roster_players(team):
    return list(models.Player.objects.filter(team=team).defer("stats", "scoresheet_defense", "scoresheet_offense"))


def _classification_filter(source, system):
    if source == "mlb":
        return {"classification__istartswith": "1-"}
    return {"classification__iexact": SYSTEMS[system]}


def available_systems(team):
    """Projection systems with at least one line for a player on the club, in tab order."""
    players = models.Player.objects.filter(team=team)
    found = set(
        models.PlayerStatSeason.objects.filter(
            player__in=players, is_career=False, classification__in=list(PROJECTION_TYPES)
        ).values_list("classification", flat=True).distinct()
    )
    return [kind for kind, classification in SYSTEMS.items() if classification in found]


def _years(team, source, system):
    if source == "sim":
        years = set(
            models.PlayerStatSeason.objects.filter(team=team, classification=NPL_SIM, is_career=False)
            .values_list("season", flat=True).distinct()
        )
        years.add(models.LeagueSettings.year())
        return sorted(years)
    if source == "proj" and not system:
        return []
    # ULMG writes a roster-status row for the new season before any games,
    # with no stats on it. Only seasons with a stat line get a tab.
    return sorted(set(
        models.PlayerStatSeason.objects.filter(
            player__team=team, is_career=False, team__isnull=True, **_classification_filter(source, system)
        ).filter(Q(hit_stats__isnull=False) | Q(pitch_stats__isnull=False))
        .values_list("season", flat=True).distinct()
    ))


def _real_tables(team, year, source, system):
    players = {player.pk: player for player in _roster_players(team)}
    seasons = models.PlayerStatSeason.objects.filter(
        player_id__in=list(players), season=year, is_career=False, team__isnull=True,
        **_classification_filter(source, system),
    )
    best_hit = {}
    best_pitch = {}
    for season in seasons:
        player = players[season.player_id]
        row = season.as_import_row()
        hit = hitting_line(row)
        if hit and not (_is_pitcher(player) and (hit.get("plate_appearances") or 0) < PITCHER_MIN_PA):
            current = best_hit.get(player.pk)
            if current is None or hit["plate_appearances"] > current["plate_appearances"]:
                best_hit[player.pk] = hit
        pitch = pitching_line(row)
        if pitch and (pitch.get("ip") or 0) > 0:
            current = best_pitch.get(player.pk)
            if current is None or pitch["ip"] > current["ip"]:
                best_pitch[player.pk] = pitch
    hitters = [{"player": players[pk], "stats": stats} for pk, stats in best_hit.items()]
    pitchers = [{"player": players[pk], "stats": stats} for pk, stats in best_pitch.items()]
    return (
        _table(hitters, MLB_HITTING, "plate_appearances"),
        _table(pitchers, MLB_PITCHING, "ip"),
    )


def _sim_tables(team, year):
    from npl import league

    data = league.team_stats(team, year)
    for row in data["pitchers"]:
        outs = row["stats"].get("outs") or 0
        row["stats"]["era"] = (row["stats"].get("er") or 0) * 27 / outs if outs else None
        row["stats"]["k_9"] = (row["stats"].get("k") or 0) * 27 / outs if outs else None
    hitters = _table(data["hitters"], SIM_HITTING, "pa")
    pitchers = _table(data["pitchers"], SIM_PITCHING, "outs")
    return hitters, pitchers, data.get("record")


def build(team, source=None, year=None, system=None):
    """Everything the Stats tab needs for one source and season."""
    source = source if source in dict(SOURCES) else "mlb"
    systems = available_systems(team)
    if source == "proj":
        system = system if system in systems else (systems[0] if systems else None)
    else:
        system = None
    years = _years(team, source, system)
    if source == "sim":
        default_year = models.LeagueSettings.year()
    else:
        default_year = years[-1] if years else None
    try:
        year = int(year) if year not in (None, "") else default_year
    except (TypeError, ValueError):
        year = default_year
    if year not in years:
        year = default_year

    record = None
    hitters = pitchers = {"columns": [], "rows": []}
    if year is not None:
        if source == "sim":
            hitters, pitchers, record = _sim_tables(team, year)
        else:
            hitters, pitchers = _real_tables(team, year, source, system)

    return {
        "stats_source": source,
        "stats_sources": [{"key": key, "label": label} for key, label in SOURCES],
        "stats_system": system,
        "stats_systems": [{"key": key, "label": PROJECTION_LEVELS[key]} for key in systems],
        "stats_year": year,
        "stats_years": years,
        "stats_hitters": hitters,
        "stats_pitchers": pitchers,
        "stats_record": record,
    }
