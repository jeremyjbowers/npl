"""The 2027 Free Agents tab of the league workbook.

The tab is one sheet of pools. The first row is the banner. Each pool is a
title, a parenthetical note, a header row, and the players under it. Column
A through the last labeled header are the sheet. A label sitting on the
title row with no values under it, such as "Received 2026 QO", is not a
column: qualifying offers are the STA cell.

Reads go through ``utils.get_sheet``, the same Sheets API the management
commands use. When that credential is missing, the public CSV export of
this tab (gid 534746962) is the same grid.
"""

import csv
import io
import logging
import time
import urllib.request

from django.conf import settings
from django.utils.text import slugify

from npl import models, utils


logger = logging.getLogger(__name__)

YEAR = 2027
TAB = "Free Agents"
RANGE = "Free Agents!A:N"
GID = "534746962"
BANNER = "NPL FREE AGENTS"
CACHE_SECONDS = 600

# A pool title leaves the player columns empty. A side label may sit further right.
_PLAYER_COLUMNS = range(1, 9)

_cache = {"at": 0.0, "payload": None}


def clear_free_agent_cache():
    _cache["at"] = 0.0
    _cache["payload"] = None


def _cell(row, index):
    if not row or index >= len(row) or row[index] is None:
        return ""
    return str(row[index]).strip()


def _blank(row):
    return not any(_cell(row, index) for index in range(len(row or [])))


def _player_columns_empty(row):
    return all(not _cell(row, index) for index in _PLAYER_COLUMNS)


def _is_section_title(row):
    title = _cell(row, 0)
    if not title or title == "Player" or title.startswith("(") or title == BANNER:
        return False
    return _player_columns_empty(row)


def _is_note(row):
    title = _cell(row, 0)
    return title.startswith("(") and _player_columns_empty(row)


# The sheet still has SS#. The page does not show it.
_HIDDEN_COLUMNS = frozenset({"SS#"})


def _columns(row):
    columns = []
    for index in range(len(row)):
        label = _cell(row, index)
        if label and label not in _HIDDEN_COLUMNS:
            columns.append({"label": label, "index": index})
    return columns


def _player(row, columns):
    cells = []
    mlb_id = ""
    for column in columns:
        text = _cell(row, column["index"])
        cells.append(
            {
                "text": text,
                "href": "",
                "red": column["label"] == "OPT" and text == "99",
            }
        )
        if column["label"] == "MLB#" and text.isdigit():
            mlb_id = text
    return {"mlb_id": mlb_id, "cells": cells}


def parse_free_agent_sheet(rows):
    """Turn the Free Agents grid into the pools the tab already uses."""
    sections = []
    current = None
    sheet_title = ""
    anchors = {}
    for row in rows or []:
        if _blank(row):
            continue
        title = _cell(row, 0)
        if title == BANNER:
            sheet_title = title
            continue
        if _is_note(row):
            if current is not None and not current["note"]:
                current["note"] = title
            continue
        if title == "Player":
            if current is not None:
                current["columns"] = _columns(row)
            continue
        if _is_section_title(row):
            anchor = slugify(title) or "pool"
            if anchor in anchors:
                anchors[anchor] += 1
                anchor = f"{anchor}-{anchors[anchor]}"
            else:
                anchors[anchor] = 1
            current = {
                "title": title,
                "anchor": anchor,
                "note": "",
                "columns": [],
                "players": [],
            }
            sections.append(current)
            continue
        if current is None or not current["columns"]:
            continue
        if not title:
            continue
        current["players"].append(_player(row, current["columns"]))
    return {
        "year": YEAR,
        "sheet_title": sheet_title or BANNER,
        "sections": sections,
        "error": None,
    }


def link_free_agent_sheet(sections, teams):
    """Link a name to a player page and a former club to its team page."""
    ids = [player["mlb_id"] for section in sections for player in section["players"] if player["mlb_id"]]
    known = set()
    for start in range(0, len(ids), 1000):
        known.update(
            models.Player.objects.filter(mlb_id__in=ids[start : start + 1000]).values_list(
                "mlb_id", flat=True
            )
        )
    clubs = {}
    for team in teams or []:
        if team.short_name:
            clubs[team.short_name.lower()] = team.short_name.lower()
    for section in sections:
        labels = [column["label"] for column in section["columns"]]
        for player in section["players"]:
            for cell, label in zip(player["cells"], labels):
                if label == "Player" and player["mlb_id"] in known:
                    cell["href"] = f"/players/{player['mlb_id']}/"
                elif label in ("Former Team", "NPL Club") and cell["text"].lower() in clubs:
                    cell["href"] = f"/teams/{clubs[cell['text'].lower()]}/"


def _fetch_public_csv():
    url = (
        "https://docs.google.com/spreadsheets/d/"
        f"{settings.LEAGUE_SHEET_ID}/export?format=csv&gid={GID}"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "npl-free-agents"})
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
    text = raw.decode("utf-8-sig")
    if BANNER not in text[:2000] and "Player" not in text[:2000]:
        raise ValueError("Free agent export was not the sheet")
    return list(csv.reader(io.StringIO(text)))


def _fetch_rows():
    try:
        rows = utils.get_sheet(settings.LEAGUE_SHEET_ID, RANGE)
        if rows:
            return rows, None
    except Exception as exc:
        logger.warning("Free Agents tab could not be read through the Sheets API: %s", exc)
    try:
        return _fetch_public_csv(), None
    except Exception as exc:
        logger.warning("Free Agents tab could not be read from the public CSV: %s", exc)
        return [], "The free-agent sheet could not be loaded."


def load_free_agent_sheet():
    """The 2027 Free Agents tab. A successful read is reused for ten minutes."""
    now = time.monotonic()
    cached = _cache["payload"]
    if cached is not None and cached.get("error") is None and now - _cache["at"] < CACHE_SECONDS:
        return cached
    rows, error = _fetch_rows()
    if error:
        payload = {
            "year": YEAR,
            "sheet_title": BANNER,
            "sections": [],
            "error": error,
        }
    else:
        payload = parse_free_agent_sheet(rows)
    if payload.get("error") is None:
        _cache["at"] = now
        _cache["payload"] = payload
    return payload
