"""Free agents from the site's own players.

A free agent is a player no NPL club owns who is on an MLB 40-man roster now
or has debuted in the majors. Players who have not debuted go through the
Rule 4 draft instead, so they are not listed.

Debuted means any of: the MLB status check found an appearance, MLB service
time, a debut date, or an MLB stat line with stats. The site keeps players
long after they stop playing, so a debuted player who is not on a 40-man is
listed only if he has a stat line (MLB or minors) in one of the last three
completed seasons. That leaves out players who are clearly retired.
"""

from django.db.models import Q

from npl import models

RECENT_SEASONS = 3


def last_completed_season():
    return models.LeagueSettings.year() - 1


def _real_lines(query):
    """Stat lines with numbers in them. Roster-only rows carry no stats."""
    hits = Q(hit_stats__isnull=False) & ~Q(hit_stats={})
    pitches = Q(pitch_stats__isnull=False) & ~Q(pitch_stats={})
    return query.filter(is_career=False, team__isnull=True).filter(hits | pitches)


def _mlb_lines():
    return _real_lines(models.PlayerStatSeason.objects.filter(classification="1-mlb"))


def free_agent_players():
    """Unowned players who are free agents under the rule above."""
    last = last_completed_season()
    debuted = (
        Q(has_appeared_in_majors=True)
        | Q(service_time__gt=0)
        | Q(mlb_debut_date__isnull=False)
        | Q(mlb_id__in=_mlb_lines().values("player_id"))
    )
    recent = _real_lines(
        models.PlayerStatSeason.objects.filter(season__gte=last - RECENT_SEASONS + 1, season__lte=last)
    ).values("player_id")
    return (
        models.Player.objects.filter(is_owned=False, roster_retired=False)
        .filter(Q(fg_is_mlb40man=True) | (debuted & Q(mlb_id__in=recent)))
        .order_by("last_name", "first_name", "name")
    )


def _last_mlb_seasons(ids):
    seasons = {}
    for player_id, season in _mlb_lines().filter(player_id__in=ids).values_list("player_id", "season"):
        if season > seasons.get(player_id, 0):
            seasons[player_id] = season
    return seasons


def _former_clubs(ids):
    """The club on each player's latest ledger row that sent him to no one."""
    clubs = {}
    rows = (
        models.Transaction.objects.filter(player_id__in=ids, team__isnull=False, acquiring_team__isnull=True)
        .select_related("team")
        .order_by("player_id", "-date", "-id")
    )
    for row in rows:
        clubs.setdefault(row.player_id, row.team)
    return clubs


def _cell(text, href="", red=False):
    return {"text": "" if text is None else str(text), "href": href, "red": red}


COLUMNS = ["Player", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", "Last MLB", "Former Team"]


def _row(player, last_mlb, club):
    options = "" if player.options is None else str(player.options)
    club_name = club.short_name if club is not None and club.short_name else ""
    return {
        "mlb_id": player.mlb_id,
        "cells": [
            _cell(player.name, f"/players/{player.mlb_id}/"),
            _cell(player.mlb_id),
            _cell(player.position or ""),
            _cell(player.mlb_org or ""),
            _cell(player.mls_time or ""),
            _cell(options, red=options == "99"),
            _cell(player.sta or ""),
            _cell(last_mlb or ""),
            _cell(club_name, f"/teams/{club_name.lower()}/" if club_name else ""),
        ],
    }


def free_agent_sections():
    players = list(free_agent_players())
    ids = [player.mlb_id for player in players]
    last_mlb, clubs = {}, {}
    for start in range(0, len(ids), 1000):
        chunk = ids[start : start + 1000]
        last_mlb.update(_last_mlb_seasons(chunk))
        clubs.update(_former_clubs(chunk))
    columns = [{"label": label} for label in COLUMNS]
    forty, others = [], []
    for player in players:
        row = _row(player, last_mlb.get(player.mlb_id), clubs.get(player.mlb_id))
        (forty if player.fg_is_mlb40man else others).append(row)
    last = last_completed_season()
    return [
        {
            "title": "On an MLB 40-man",
            "anchor": "mlb-40-man",
            "note": "Unowned players on a big-league 40-man roster.",
            "columns": columns,
            "players": forty,
        },
        {
            "title": "Off the 40-man",
            "anchor": "off-40-man",
            "note": (
                "Unowned players who have debuted in MLB, with a stat line from "
                f"{last - RECENT_SEASONS + 1} to {last}."
            ),
            "columns": columns,
            "players": others,
        },
    ]
