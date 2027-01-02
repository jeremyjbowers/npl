"""Free agents from the site's own players, in two tabs.

MLB tab: players no NPL club owns who have service time in MLB or the NPL,
or who are on an MLB 40-man roster now. A player on a 40-man cannot be
drafted, so he is listed here even before his debut.

MiLB tab: everyone else no NPL club owns, the players who could still be
drafted. Lukas asked for this tab on 2027-01-01.

Service time means any of: the MLB status check found an appearance, MLB or
NPL service time above zero, a debut date, or an MLB stat line with stats.
The site keeps players long after they stop playing, so a player who is not
on a 40-man is listed only if he has a stat line (MLB or minors) in one of
the last three completed seasons. That leaves out players who are clearly
retired.

Each tab splits into players with an NPL ledger row in the previous or
current league year and players with none.
"""

import datetime

from django.db.models import Q

from npl import models
from npl.service_time import format_mls

RECENT_SEASONS = 3

MLB_TAB = "mlb"
MILB_TAB = "milb"


def last_completed_season():
    return models.LeagueSettings.year() - 1


def window_start():
    """First day of the previous league year.

    Season.year_start wins when staff have entered it. Otherwise the league
    year N starts October 1 of N - 1, as the league's transaction sheet did
    (its 2026 tab starts in October 2025).
    """
    previous = models.LeagueSettings.year() - 1
    season = models.Season.objects.filter(year=previous).exclude(year_start=None).first()
    if season is not None:
        return season.year_start
    return datetime.date(previous - 1, 10, 1)


def _real_lines(query):
    """Stat lines with numbers in them. Roster-only rows carry no stats."""
    hits = Q(hit_stats__isnull=False) & ~Q(hit_stats={})
    pitches = Q(pitch_stats__isnull=False) & ~Q(pitch_stats={})
    return query.filter(is_career=False, team__isnull=True).filter(hits | pitches)


def _mlb_lines():
    return _real_lines(models.PlayerStatSeason.objects.filter(classification="1-mlb"))


def _recent_lines():
    last = last_completed_season()
    return _real_lines(
        models.PlayerStatSeason.objects.filter(season__gte=last - RECENT_SEASONS + 1, season__lte=last)
    )


def _has_service():
    return (
        Q(has_appeared_in_majors=True)
        | Q(service_time__gt=0)
        | Q(mls_time__regex=r"[1-9]")
        | Q(mlb_debut_date__isnull=False)
        | Q(mlb_id__in=_mlb_lines().values("player_id"))
    )


def _unowned():
    return models.Player.objects.filter(is_owned=False, roster_retired=False)


def free_agent_players():
    """MLB tab: unowned, and on a 40-man or with MLB or NPL service time."""
    recent = _recent_lines().values("player_id")
    return (
        _unowned()
        .filter(Q(fg_is_mlb40man=True) | (_has_service() & Q(mlb_id__in=recent)))
        .order_by("last_name", "first_name", "name")
    )


def minor_league_players():
    """MiLB tab: unowned, off the 40-man, no service time anywhere, played lately."""
    recent = _recent_lines().values("player_id")
    return (
        _unowned()
        .filter(fg_is_mlb40man=False, mlb_id__in=recent)
        .exclude(_has_service())
        .order_by("last_name", "first_name", "name")
    )


def _last_seasons(lines, ids):
    seasons = {}
    for player_id, season in lines.filter(player_id__in=ids).values_list("player_id", "season"):
        if season > seasons.get(player_id, 0):
            seasons[player_id] = season
    return seasons


def _ledger(ids):
    """Each player's latest ledger row, the club on his latest release-style row, and who has any row."""
    latest, clubs, seen = {}, {}, set()
    rows = (
        models.Transaction.objects.filter(player_id__in=ids)
        .select_related("team", "acquiring_team", "transaction_type")
        .order_by("player_id", "-date", "-id")
    )
    for row in rows:
        seen.add(row.player_id)
        if row.date is not None:
            latest.setdefault(row.player_id, row)
        if row.team_id is not None and row.acquiring_team_id is None:
            clubs.setdefault(row.player_id, row.team)
    return latest, clubs, seen


def _cell(text, href="", red=False, sort=None):
    text = "" if text is None else str(text)
    return {"text": text, "href": href, "red": red, "sort": text if sort is None else sort}


def _number(text):
    """Sort key for a number shown as text; blanks sort last."""
    try:
        return f"{float(text):012.3f}"
    except (TypeError, ValueError):
        return ""


def _age(birthdate, today):
    if birthdate is None:
        return ""
    years = today.year - birthdate.year
    if (today.month, today.day) < (birthdate.month, birthdate.day):
        years -= 1
    return years


def _move_text(row):
    if row is None:
        return ""
    kind = row.transaction_type.transaction_type if row.transaction_type_id else (row.raw_transaction_type or "")
    club = row.team or row.acquiring_team
    label = f"{row.date:%-m/%-d/%y} {kind}".strip()
    if club is not None and club.short_name:
        label += f" ({club.short_name})"
    return label


def _club_cell(club):
    name = club.short_name if club is not None and club.short_name else ""
    return _cell(name, f"/teams/{name.lower()}/" if name else "")


def _org(player):
    return (player.mlb_org or "").strip()


MLB_COLUMNS = [
    ("Player", "text"), ("MLB#", "num"), ("POS", "text"), ("Age", "num"), ("MLB", "text"),
    ("40", "text"), ("MLS", "num"), ("OPT", "num"), ("STA", "text"), ("Last MLB", "num"),
    ("Former Team", "text"), ("Last NPL move", "date"),
]
MILB_COLUMNS = [
    ("Player", "text"), ("MLB#", "num"), ("POS", "text"), ("Age", "num"), ("Org", "text"),
    ("Last season", "num"), ("Former Team", "text"), ("Last NPL move", "date"),
]


def _common(player, today):
    age = _age(player.birthdate, today)
    return [
        _cell(player.name, f"/players/{player.mlb_id}/", sort=(player.last_name or player.name or "").lower()),
        _cell(player.mlb_id, sort=_number(player.mlb_id)),
        _cell(player.position or ""),
        _cell(age, sort=_number(age)),
        _cell(_org(player)),
    ]


def _move_cell(move):
    return _cell(_move_text(move), sort=move.date.isoformat() if move is not None else "")


def _mls_cell(player, npl_history):
    """NPL service time as x.xxx (years.days).

    An arrival year (a prospect's "2027") is no service yet: 0.000. A blank
    for a player who was never on an NPL club is 0.000 too. A blank for a
    player with an NPL history stays blank: staff have to settle it.
    """
    if player.mls_time:
        text = format_mls(player.mls_time)
        return _cell(text, sort=_number(text))
    if player.mls_year or not npl_history:
        return _cell("0.000", sort=_number(0))
    return _cell("")


def _mlb_row(player, last_mlb, club, move, today, npl_history=True):
    options = "" if player.options is None else str(player.options)
    cells = _common(player, today) + [
        _cell("Y" if player.fg_is_mlb40man else ""),
        _mls_cell(player, npl_history),
        _cell(options, red=options == "99", sort=_number(options)),
        _cell(player.sta or ""),
        _cell(last_mlb or "", sort=_number(last_mlb)),
        _club_cell(club),
        _move_cell(move),
    ]
    return cells


def _milb_row(player, last_season, club, move, today, npl_history=True):
    return _common(player, today) + [
        _cell(last_season or "", sort=_number(last_season)),
        _club_cell(club),
        _move_cell(move),
    ]


def _row(player, cells, club, today):
    age = _age(player.birthdate, today)
    return {
        "club": club.short_name if club is not None and club.short_name else "",
        "age": "" if age == "" else str(age),
        "mlb_id": player.mlb_id,
        "cells": cells,
        "name": (player.name or "").lower(),
        "pos": (player.position or "").upper(),
        "org": _org(player),
        "forty": "y" if player.fg_is_mlb40man else "n",
    }


def _build(players, last_seasons_of, make_cells):
    players = list(players)
    ids = [player.mlb_id for player in players]
    last, latest, clubs, history = {}, {}, {}, set()
    for start in range(0, len(ids), 1000):
        chunk = ids[start : start + 1000]
        last.update(last_seasons_of(chunk))
        moves, former, seen = _ledger(chunk)
        latest.update(moves)
        clubs.update(former)
        history.update(seen)
    since = window_start()
    today = datetime.date.today()
    moved, quiet = [], []
    for player in players:
        move = latest.get(player.mlb_id)
        club = clubs.get(player.mlb_id)
        npl_history = player.mlb_id in history or player.has_been_rostered
        cells = make_cells(player, last.get(player.mlb_id), club, move, today, npl_history)
        row = _row(player, cells, club, today)
        (moved if move is not None and move.date >= since else quiet).append(row)
    return moved, quiet


def _sections(tab, moved, quiet, columns):
    since = window_start()
    year = models.LeagueSettings.year()
    columns = [{"label": label, "type": kind} for label, kind in columns]
    return [
        {
            "title": f"NPL transactions in {year - 1} or {year}",
            "anchor": f"{tab}-recent",
            "note": f"A ledger row on or after {since:%B %-d, %Y} (the start of the {year - 1} league year). Sorted by name; Last NPL move is the latest row.",
            "columns": columns,
            "players": moved,
            "filterable": True,
        },
        {
            "title": f"No NPL transactions since {since:%-m/%-d/%y}",
            "anchor": f"{tab}-quiet",
            "note": "No ledger row in the previous or current league year.",
            "columns": columns,
            "players": quiet,
            "filterable": True,
        },
    ]


def mlb_sections():
    moved, quiet = _build(
        free_agent_players(), lambda ids: _last_seasons(_mlb_lines(), ids), _mlb_row
    )
    return _sections(MLB_TAB, moved, quiet, MLB_COLUMNS)


def milb_sections():
    moved, quiet = _build(
        minor_league_players(), lambda ids: _last_seasons(_recent_lines(), ids), _milb_row
    )
    return _sections(MILB_TAB, moved, quiet, MILB_COLUMNS)


def free_agent_sections():
    """The MLB tab's sections (kept for callers that want one list)."""
    return mlb_sections()


def tab_counts():
    return {
        MLB_TAB: free_agent_players().count(),
        MILB_TAB: minor_league_players().count(),
    }
