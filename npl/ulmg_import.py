"""Copy MLB status, projections, fielding, and season stats from ULMG into NPL.

Players match on MLB id only. ULMG is an open universe, so a college, high
school, NPB, or KBO player with no MLB id is not created and is not written
onto anyone here. Steamer and OOPSY rows (ULMG classifications 7-steamer and
8-oopsy) become their own seasons. FanGraphs fielding rows stay on the MLB
season so NPL can build defensive ratings. Blank player details are filled
when ULMG has them. This module reads ULMG once. It does not query ULMG while
a page is rendering.
"""

import datetime
import json
import os

from django.db import connections

from npl import models, utils

STATUS_FIELDS = (
    "roster_status",
    "mlb_org",
    "fg_role",
    "fg_role_type",
    "fg_injury_description",
    "fg_is_mlb40man",
    "fg_is_injured",
    "fg_is_starter",
    "fg_is_bench",
    "fg_id",
    "bats",
    "throws",
    "has_appeared_in_majors",
)

# Filled only when the NPL player is blank and the ULMG player has a value.
BLANK_TEXT_FIELDS = (
    ("first_name", "first_name", 255),
    ("last_name", "last_name", 255),
    ("bp_id", "bp_id", 255),
    ("bref_id", "bref_id", 255),
)

MINORS_LEVELS = {"AAA", "AA", "A+", "A", "A-"}
ROOKIE_LEVELS = {"RK", "RK2", "SS", "ROOKIE", "R"}
DEFENSE_POSITIONS = {"C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"}

# ULMG PlayerStatSeason classifications. 6-ulmg is that league's sim, not MLB.
PROJECTION_TYPES = {
    "7-steamer": "steamer",
    "8-oopsy": "oopsy",
}
PROJECTION_LEVELS = {
    "steamer": "Steamer",
    "oopsy": "OOPSY",
}
SIM_CLASSIFICATIONS = {"6-ulmg"}

FETCH_SQL = """
    SELECT
        p.id AS player_id,
        TRIM(p.mlbam_id) AS mlbam_id,
        TRIM(p.fg_id) AS fg_id,
        p.current_mlb_org AS current_mlb_org,
        p.bats AS bats,
        p.throws AS throws,
        p.birthdate AS birthdate,
        p.position AS player_position,
        p.bp_id AS bp_id,
        p.bref_id AS bref_id,
        p.first_name AS first_name,
        p.last_name AS last_name,
        p.raw_age AS raw_age,
        s.season AS season,
        s.classification AS classification,
        s.level AS level,
        s.hit_stats AS hit_stats,
        s.pitch_stats AS pitch_stats,
        s.fielding_stats AS fielding_stats,
        s.split_stats AS split_stats,
        s.roster_status AS roster_status,
        s.current_mlb_roster_status AS current_mlb_roster_status,
        s.role AS role,
        s.role_type AS role_type,
        s.mlb_org AS mlb_org,
        s.is_mlb40man AS is_mlb40man,
        s.is_injured AS is_injured,
        s.is_starter AS is_starter,
        s.is_bench AS is_bench,
        s.is_bullpen AS is_bullpen,
        s.injury_description AS injury_description
    FROM ulmg_playerstatseason s
    JOIN ulmg_player p ON p.id = s.player_id
    WHERE s.is_career IS NOT TRUE
      AND COALESCE(s.classification, '') <> '6-ulmg'
      AND TRIM(p.mlbam_id) <> ''
      AND TRIM(p.mlbam_id) = ANY(%s)
    ORDER BY s.season NULLS LAST, s.id
"""


def clean_id(value):
    if value is None:
        return None
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text or None


def as_json(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            loaded = json.loads(value)
        except ValueError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def pick(blob, *keys):
    for key in keys:
        if key in blob and blob[key] not in (None, ""):
            return blob[key]
    return None


def as_percent(value):
    """FanGraphs stores rates as fractions. NPL displays them as percents."""
    number = utils.to_float(value)
    if number is None:
        return None
    if abs(number) <= 1:
        return round(number * 100, 3)
    return round(number, 3)


def _line_identity(row, blob, side):
    """Year, level, and slug for one stored line. NPL lines keep the club in the slug."""
    year = int(row.get("season"))
    if (row.get("classification") or "").lower() == "npl":
        team_key = pick(blob, "team_id") or pick(blob, "team") or "club"
        return {
            "year": year,
            "type": "npl",
            "level": "NPL",
            "slug": f"{year}_npl_{team_key}_{side}",
            "team": pick(blob, "team"),
            "team_short": pick(blob, "team_short"),
        }
    kind = stat_type(row.get("classification"))
    return {
        "year": year,
        "type": kind,
        "level": level_label(row.get("classification"), row.get("level"), blob),
        "slug": f"{year}_{kind}_{side}",
    }


def classification_key(value):
    return (value or "").strip().lower()


def is_projection(classification):
    return classification_key(classification) in PROJECTION_TYPES


def is_sim(classification):
    return classification_key(classification) in SIM_CLASSIFICATIONS


def stat_type(classification):
    text = classification_key(classification)
    if text in PROJECTION_TYPES:
        return PROJECTION_TYPES[text]
    if text.startswith("1-") or text in {"mlb", "majors"}:
        return "majors"
    if "npb" in text:
        return "npb"
    if "kbo" in text:
        return "kbo"
    if "college" in text or "ncaa" in text or "high school" in text or text in {"us hs", "hs"}:
        return "college"
    return "minors"


def level_label(classification, row_level, blob):
    kind = stat_type(classification)
    if kind in PROJECTION_LEVELS:
        return PROJECTION_LEVELS[kind]
    raw = row_level or pick(blob, "level", "aLevel", "alevel")
    if raw:
        return str(raw).strip()
    if kind == "majors":
        return "MLB"
    if kind == "npb":
        return "NPB"
    if kind == "kbo":
        return "KBO"
    if kind == "college":
        return "NCAA"
    return None


def roster_status_for(row):
    """FanGraphs roster status, or a level label when ULMG left the status blank."""
    status = (row.get("roster_status") or "").strip()
    if status:
        return status
    level = (row.get("level") or "").strip().upper()
    if level == "MLB":
        return "MLB"
    if level in MINORS_LEVELS:
        return "MINORS"
    if level in ROOKIE_LEVELS:
        return "ROOKIE"
    return None


def mlb_status_for(row):
    """The status to show on the NPL player.

    ULMG's depth-chart status is the newer MLB roster line. FanGraphs roster
    status fills in when that column is empty.
    """
    current = (row.get("current_mlb_roster_status") or "").strip()
    if current:
        return current
    return roster_status_for(row)


def _whole(value):
    return utils.to_int(value, default=0) or 0


def _optional_count(value):
    if value in (None, ""):
        return None
    return utils.to_int(value, default=0) or 0


def _count(value, projection):
    """Played lines stay whole numbers. Projections keep one decimal."""
    if not projection:
        return _whole(value)
    number = utils.to_float(value)
    if number is None:
        return 0
    return round(number, 1)


def _count_or_none(value, projection):
    if value in (None, ""):
        return None
    return _count(value, projection)


def _keep(payload):
    """Drop missing rates. Counting stats stay, including zero."""
    return {key: value for key, value in payload.items() if value is not None}


def _rate(value):
    return utils.to_float(value, default=None)


def hitting_line(row):
    blob = as_json(row.get("hit_stats"))
    if not blob:
        return None
    projection = is_projection(row.get("classification"))
    plate_appearances = _count(pick(blob, "pa", "PA", "plate_appearances"), projection)
    if plate_appearances < 1:
        return None
    year = row.get("season")
    if not year:
        return None
    identity = _line_identity(row, blob, "hit")
    return _keep({
        **identity,
        "side": "hit",
        "plate_appearances": plate_appearances,
        "ab": _count(pick(blob, "ab", "AB"), projection),
        "hits": _count(pick(blob, "h", "H"), projection),
        "2b": _count(pick(blob, "2b", "2B"), projection),
        "3b": _count(pick(blob, "3b", "3B"), projection),
        "hr": _count(pick(blob, "hr", "HR"), projection),
        "hbp": _count_or_none(pick(blob, "hbp", "HBP"), projection),
        "so": _count_or_none(pick(blob, "so", "SO"), projection),
        "bb": _count_or_none(pick(blob, "bb", "BB"), projection),
        "gb": _count_or_none(pick(blob, "gb", "GB"), projection),
        "fb": _count_or_none(pick(blob, "fb", "FB"), projection),
        "ld": _count_or_none(pick(blob, "ld", "LD"), projection),
        "sb": _count(pick(blob, "sb", "SB"), projection),
        "cs": _count_or_none(pick(blob, "cs", "CS"), projection),
        "spd": _rate(pick(blob, "spd", "Spd")),
        "runs": _count(pick(blob, "r", "R"), projection),
        "rbi": _count(pick(blob, "rbi", "RBI"), projection),
        "wrc_plus": _count_or_none(pick(blob, "wrc_plus", "wRC+", "wrc+"), projection),
        "war": _rate(pick(blob, "war", "WAR")),
        "avg": _rate(pick(blob, "avg", "AVG")),
        "xavg": _rate(pick(blob, "xavg", "xAVG")),
        "obp": _rate(pick(blob, "obp", "OBP")),
        "slg": _rate(pick(blob, "slg", "SLG")),
        "xslg": _rate(pick(blob, "xslg", "xSLG")),
        "babip": _rate(pick(blob, "babip", "BABIP")),
        "iso": _rate(pick(blob, "iso", "ISO")),
        "k_pct": as_percent(pick(blob, "k_pct", "K%")),
        "bb_pct": as_percent(pick(blob, "bb_pct", "BB%")),
        "xwoba": _rate(pick(blob, "xwoba", "xwOBA")),
        "woba": _rate(pick(blob, "woba", "wOBA")),
    })


def pitching_line(row):
    blob = as_json(row.get("pitch_stats"))
    if not blob:
        return None
    projection = is_projection(row.get("classification"))
    games = _count(pick(blob, "g", "G"), projection)
    innings = _rate(pick(blob, "ip", "IP")) or 0
    if games < 1 and innings <= 0:
        return None
    year = row.get("season")
    if not year:
        return None
    identity = _line_identity(row, blob, "pitch")
    return _keep({
        **identity,
        "side": "pitch",
        "g": games,
        "gs": _count(pick(blob, "gs", "GS"), projection),
        "w": _count_or_none(pick(blob, "w", "W"), projection),
        "l": _count_or_none(pick(blob, "l", "L"), projection),
        "sv": _count_or_none(pick(blob, "sv", "SV"), projection),
        "k": _count(pick(blob, "so", "SO", "k"), projection),
        "bb": _count(pick(blob, "bb", "BB"), projection),
        "ha": _count(pick(blob, "h", "H"), projection),
        "hra": _count(pick(blob, "hr", "HR"), projection),
        "ip": innings,
        "war": _rate(pick(blob, "war", "WAR")),
        "whip": _rate(pick(blob, "whip", "WHIP")),
        "tbf": _optional_count(pick(blob, "tbf", "TBF")),
        "hbp": _optional_count(pick(blob, "hbp", "HBP")),
        "pitches": _optional_count(pick(blob, "pitches", "Pitches")),
        "age": _optional_count(pick(blob, "age", "Age")),
        "gb": _optional_count(pick(blob, "gb", "GB")),
        "fb": _optional_count(pick(blob, "fb", "FB")),
        "ld": _optional_count(pick(blob, "ld", "LD")),
        "k_9": _rate(pick(blob, "k_9", "K/9")),
        "bb_9": _rate(pick(blob, "bb_9", "BB/9")),
        "hr_9": _rate(pick(blob, "hr_9", "HR/9")),
        "lob_pct": as_percent(pick(blob, "lob_pct", "LOB%")),
        "gb_pct": as_percent(pick(blob, "gb_pct", "GB%")),
        "hr_fb": _rate(pick(blob, "hr_fb", "HR/FB")),
        "era": _rate(pick(blob, "era", "ERA")),
        "fip": _rate(pick(blob, "fip", "FIP")),
        "xfip": _rate(pick(blob, "xfip", "xFIP")),
        "siera": _rate(pick(blob, "siera", "SIERA")),
        "xERA": _rate(pick(blob, "xera", "xERA")),
        "sp_stuff": _rate(pick(blob, "sp_stuff")),
        "sp_location": _rate(pick(blob, "sp_location")),
        "sp_pitching": _rate(pick(blob, "sp_pitching")),
        "er": _rate(pick(blob, "er", "ER")),
        "k_9+": _optional_count(pick(blob, "k_9_plus", "K/9+")),
        "bb_9+": _optional_count(pick(blob, "bb_9_plus", "BB/9+")),
        "era-": _optional_count(pick(blob, "era_minus", "ERA-")),
        "fip-": _optional_count(pick(blob, "fip_minus", "FIP-")),
        "xfip-": _optional_count(pick(blob, "xfip_minus", "xFIP-")),
    })


def stat_lines(rows):
    lines = {}
    for row in rows:
        for builder in (hitting_line, pitching_line):
            line = builder(row)
            if line:
                lines[line["slug"]] = line
    return lines


def _carries_status(row):
    """Played seasons can set the roster line. Projections and the ULMG sim cannot."""
    if is_projection(row.get("classification")) or is_sim(row.get("classification")):
        return False
    return bool(
        mlb_status_for(row)
        or (row.get("level") or "").strip()
        or (row.get("role") or "").strip()
        or row.get("is_bullpen")
    )


def current_status_row(rows):
    candidates = []
    for row in rows:
        if _carries_status(row):
            candidates.append(row)
    if not candidates:
        return None

    def sort_key(row):
        season = row.get("season") or 0
        return (
            int(season),
            1 if (row.get("roster_status") or "").strip() else 0,
            1 if (row.get("level") or "").strip() else 0,
        )

    return max(candidates, key=sort_key)


def _role_flags(row):
    role_type = (row.get("role_type") or "").lower()
    role = (row.get("role") or "").lower()
    status = (row.get("current_mlb_roster_status") or row.get("roster_status") or "").upper()
    return {
        "fg_is_starter": bool(row.get("is_starter")) or role_type in {"mlb-sp", "mlb-sl"} or role in {"sp", "starter", "rotation"},
        "fg_is_bench": bool(row.get("is_bench")) or role_type == "mlb-bn" or role == "bench",
        "fg_is_injured": bool(row.get("is_injured")) or status.startswith("IL"),
        "fg_is_mlb40man": bool(row.get("is_mlb40man")),
    }


SEASON_UPDATE_FIELDS = (
    "level",
    "hit_stats",
    "pitch_stats",
    "fielding_stats",
    "split_stats",
    "minors",
    "is_mlb",
    "is_starter",
    "is_bench",
    "is_injured",
    "injury_description",
    "role",
    "role_type",
    "roster_status",
    "current_mlb_roster_status",
    "mlb_org",
    "is_mlb40man",
)


def _text(value, limit=255):
    return str(value or "").strip()[:limit]


def json_or_none(value):
    blob = as_json(value)
    return blob or None


def as_date(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    text = str(value).strip()[:10]
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def _missing(value):
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def normalize_fielding(value):
    """FanGraphs fielding keyed by position, with the inn and frp names defense ratings read.

    ULMG stores a dict of leaderboard rows. Headers may arrive as Inn/FRP or inn/frp.
    A list of rows is keyed by Pos. Positions outside the defensive card are kept so
    the raw leaderboard is not thrown away; the rating builder ignores them.
    """
    if isinstance(value, list):
        blob = {}
        for row in value:
            if not isinstance(row, dict):
                continue
            position = pick(row, "pos", "Pos", "position", "Position")
            if position:
                blob[str(position).strip()] = row
    elif isinstance(value, dict):
        blob = value
    else:
        blob = as_json(value)
    if not blob:
        return None
    normalized = {}
    for position, row in blob.items():
        if not isinstance(row, dict):
            continue
        stored = {}
        for key, item in row.items():
            if key is None:
                continue
            stored[str(key).strip().lower()] = item
        label = str(position).strip()
        if label.upper() in DEFENSE_POSITIONS:
            label = label.upper()
        normalized[label] = stored
    return normalized or None


def season_from_row(player, row):
    """Build an unsaved PlayerStatSeason. Returns None when the year is missing."""
    if not row.get("season") or is_sim(row.get("classification")):
        return None
    classification = _text(row.get("classification"))
    level = _text(row.get("level"))
    flags = _role_flags(row)
    roster_status = roster_status_for(row) or ""
    projection = is_projection(classification)
    return models.PlayerStatSeason(
        player=player,
        season=int(row["season"]),
        is_career=False,
        classification=classification,
        level=level,
        hit_stats=json_or_none(row.get("hit_stats")),
        pitch_stats=json_or_none(row.get("pitch_stats")),
        fielding_stats=normalize_fielding(row.get("fielding_stats")),
        split_stats=json_or_none(row.get("split_stats")),
        minors=(not projection) and (classification.startswith("2-") or roster_status == "MINORS"),
        is_mlb=(not projection) and (classification.startswith("1-") or level.upper() == "MLB"),
        injury_description=_text(row.get("injury_description")),
        role=_text(row.get("role")),
        role_type=_text(row.get("role_type")),
        roster_status=roster_status,
        current_mlb_roster_status=_text(row.get("current_mlb_roster_status")),
        mlb_org=_text(row.get("mlb_org") or row.get("current_mlb_org")),
        is_starter=flags["fg_is_starter"],
        is_bench=flags["fg_is_bench"],
        is_injured=flags["fg_is_injured"],
        is_mlb40man=flags["fg_is_mlb40man"],
    )


def _fill_blank(player, field, incoming, changed, limit=255):
    if not _missing(getattr(player, field)):
        return
    if incoming in (None, ""):
        return
    if isinstance(incoming, str):
        incoming = incoming.strip()
        if not incoming:
            return
        incoming = incoming[:limit]
    setattr(player, field, incoming)
    changed.append(field)


def _fill_missing_details(player, source, changed):
    """Copy identity ULMG has when NPL left the field empty. Never replace a value."""
    for field, key, limit in BLANK_TEXT_FIELDS:
        _fill_blank(player, field, source.get(key), changed, limit)
    if _missing(player.position):
        incoming = (source.get("player_position") or "").strip()
        if incoming:
            player.position = incoming[:255]
            changed.append("position")
            before = player.simple_position
            player.set_simple_position()
            if player.simple_position != before and "simple_position" not in changed:
                changed.append("simple_position")
    if _missing(player.birthdate):
        born = as_date(source.get("birthdate"))
        if born:
            player.birthdate = born
            changed.append("birthdate")
    if player.raw_age is None:
        age = utils.to_int(source.get("raw_age"))
        if age:
            player.raw_age = age
            changed.append("raw_age")


def apply_player(player, rows, fg_ids_in_use):
    """Copy the current roster line onto the player. Season stats are stored separately."""
    changed = []

    lines = stat_lines(rows)
    if lines and any(line["type"] == "majors" for line in lines.values()) and player.has_appeared_in_majors is not True:
        player.has_appeared_in_majors = True
        changed.append("has_appeared_in_majors")

    status = current_status_row(rows)
    if status:
        roster_status = mlb_status_for(status)
        if roster_status and roster_status != player.roster_status:
            player.roster_status = roster_status
            changed.append("roster_status")

        org = (status.get("mlb_org") or status.get("current_mlb_org") or "").strip()
        if org and org != (player.mlb_org or ""):
            player.mlb_org = org
            changed.append("mlb_org")

        level = (status.get("level") or "").strip()
        role = (status.get("role") or "").strip()
        fg_role = level or role
        if not fg_role and status.get("is_bullpen"):
            fg_role = "Bullpen"
        if fg_role and fg_role != (player.fg_role or ""):
            player.fg_role = fg_role
            changed.append("fg_role")

        role_type = (status.get("role_type") or "").strip()
        if role_type and role_type != (player.fg_role_type or ""):
            player.fg_role_type = role_type
            changed.append("fg_role_type")

        injury = (status.get("injury_description") or "").strip()
        if injury and injury != (player.fg_injury_description or ""):
            player.fg_injury_description = injury
            changed.append("fg_injury_description")

        for field, value in _role_flags(status).items():
            if getattr(player, field) != value:
                setattr(player, field, value)
                changed.append(field)

    source = rows[0] if rows else {}
    fg_id = clean_id(source.get("fg_id"))
    if fg_id and not player.fg_id and fg_id not in fg_ids_in_use:
        player.fg_id = fg_id
        fg_ids_in_use.add(fg_id)
        changed.append("fg_id")

    for field in ("bats", "throws"):
        incoming = (source.get(field) or "").strip()
        if incoming and not getattr(player, field):
            setattr(player, field, incoming[:3])
            changed.append(field)

    _fill_missing_details(player, source, changed)
    return changed


def match_player(row, by_mlb):
    """NPL players match on MLB id. FanGraphs id is not a match key."""
    mlb_id = clean_id(row.get("mlbam_id"))
    if mlb_id and mlb_id in by_mlb:
        return by_mlb[mlb_id]
    return None


def import_rows(rows, dry_run=False):
    """Apply fetched ULMG rows to NPL. Returns a count summary."""
    summary = {
        "ulmg_players": 0,
        "matched": 0,
        "updated": 0,
        "stat_lines": 0,
        "status": 0,
        "skipped": 0,
        "seasons_created": 0,
        "seasons_refreshed": 0,
        "projections": 0,
    }
    grouped = {}
    for row in rows:
        grouped.setdefault(row.get("player_id"), []).append(row)
    summary["ulmg_players"] = len(grouped)

    players = list(models.Player.objects.all())
    by_mlb = {clean_id(player.mlb_id): player for player in players if clean_id(player.mlb_id)}
    fg_ids_in_use = {clean_id(player.fg_id) for player in players if clean_id(player.fg_id)}

    pending = []
    update_fields = set()
    seasons = {}
    for group in grouped.values():
        group = [row for row in group if not is_sim(row.get("classification"))]
        if not group or not clean_id(group[0].get("mlbam_id")):
            summary["skipped"] += 1
            continue
        player = match_player(group[0], by_mlb)
        if player is None:
            summary["skipped"] += 1
            continue
        summary["matched"] += 1
        summary["stat_lines"] += len(stat_lines(group))
        if current_status_row(group):
            summary["status"] += 1
        for row in group:
            season = season_from_row(player, row)
            if season is None:
                continue
            seasons[(season.player_id, season.season, season.classification, season.is_career, season.team_id)] = season
        changed = apply_player(player, group, fg_ids_in_use)
        if not changed:
            continue
        summary["updated"] += 1
        update_fields.update(changed)
        if player not in pending:
            pending.append(player)

    existing = set()
    player_ids = {key[0] for key in seasons}
    if player_ids:
        existing = set(
            models.PlayerStatSeason.objects.filter(player_id__in=player_ids).values_list(
                "player_id", "season", "classification", "is_career", "team_id"
            )
        )
    summary["seasons_created"] = sum(1 for key in seasons if key not in existing)
    summary["seasons_refreshed"] = len(seasons) - summary["seasons_created"]
    summary["projections"] = sum(1 for season in seasons.values() if is_projection(season.classification))

    if not dry_run:
        if seasons:
            models.PlayerStatSeason.objects.bulk_create(
                list(seasons.values()),
                batch_size=500,
                update_conflicts=True,
                unique_fields=["player", "season", "classification", "is_career", "team"],
                update_fields=list(SEASON_UPDATE_FIELDS),
            )
        if pending:
            models.Player.objects.bulk_update(pending, sorted(update_fields), batch_size=200)
    return summary


def fetch_rows(database_url, years=None):
    """Read ULMG season rows for NPL players, matched on MLB id only."""
    import dj_database_url

    mlb_ids = sorted({
        clean_id(mlb_id)
        for mlb_id in models.Player.objects.values_list("mlb_id", flat=True)
        if clean_id(mlb_id)
    })
    if not mlb_ids:
        return []

    config = dj_database_url.parse(database_url, conn_max_age=0)
    options = dict(config.get("OPTIONS") or {})
    options["connect_timeout"] = 15
    options["options"] = "-c statement_timeout=180000"
    config["OPTIONS"] = options
    from django.conf import settings as django_settings

    config["ATOMIC_REQUESTS"] = False
    config["AUTOCOMMIT"] = True
    config["TIME_ZONE"] = django_settings.TIME_ZONE
    config["CONN_HEALTH_CHECKS"] = False
    connections.databases["ulmg"] = config

    sql = FETCH_SQL
    params = [mlb_ids]
    if years:
        sql = sql.replace(
            "ORDER BY",
            "AND s.season = ANY(%s)\n    ORDER BY",
            1,
        )
        params.append([int(year) for year in years])

    try:
        with connections["ulmg"].cursor() as cursor:
            cursor.execute(sql, params)
            columns = [col[0] for col in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
    finally:
        connections["ulmg"].close()


def database_url():
    return os.environ.get("ULMG_DATABASE_URL") or ""
