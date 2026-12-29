"""A player option is posted with the qualifying-offer free agents.

The club does not decline it and does not exercise it. The posted total is
the sum of the contract's remaining years, the same dollars the sheet stores.
He stays on his club until a signing. This does not set player.team.
"""

from npl import models
from npl.sheetload import PLAYER_OPTION


def _cell(text, href=""):
    return {"text": text or "", "href": href, "red": False}


def player_option_section():
    """One free-agent pool, or None when no player option is open."""
    league_year = models.LeagueSettings.year()
    contracts = (
        models.Contract.objects.filter(
            contractyear__salary_class=PLAYER_OPTION,
            contractyear__declined=False,
            contractyear__year__gte=league_year,
        )
        .select_related("player", "player__team", "team")
        .distinct()
    )
    rows = []
    for contract in contracts:
        years = list(
            contract.contractyear_set.filter(declined=False, year__gte=league_year).order_by("year")
        )
        if not any(year.salary_class == PLAYER_OPTION for year in years):
            continue
        player = contract.player
        club = player.team or contract.team
        club_name = club.short_name if club is not None else ""
        club_href = f"/teams/{club_name.lower()}/" if club_name else ""
        total = sum(int(year.amount or 0) for year in years)
        rows.append(
            {
                "mlb_id": player.mlb_id,
                "name": player.name,
                "cells": [
                    _cell(player.name, f"/players/{player.mlb_id}/"),
                    _cell(player.mlb_id),
                    _cell(player.position or ""),
                    _cell(player.mls_time or ""),
                    _cell(club_name, club_href),
                    _cell(str(len(years))),
                    _cell(f"${total:,}"),
                ],
            }
        )
    if not rows:
        return None
    rows.sort(key=lambda row: (row["name"] or "").lower())
    return {
        "title": "Player options",
        "anchor": "player-options",
        "note": "Posted with the qualifying-offer free agents.",
        "columns": [
            {"label": "Player"},
            {"label": "MLB#"},
            {"label": "POS"},
            {"label": "MLS"},
            {"label": "Former Team"},
            {"label": "Years"},
            {"label": "Remaining"},
        ],
        "players": rows,
    }


def attach_player_options(sections, year=None, after=None):
    """Place the pool after the MLB free-agent pool (by title)."""
    section = player_option_section()
    if section is None:
        return sections
    title = after or f"{year} MLB FA"
    index = next((i for i, item in enumerate(sections) if item.get("title") == title), None)
    if index is None:
        sections.append(section)
    else:
        sections.insert(index + 1, section)
    return sections
