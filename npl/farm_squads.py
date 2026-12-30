"""Harvest Triple-A, Double-A, and Single-A squad names from roster tabs.

The roster workbook is out of date for players, salaries, and club
membership. This module reads only the farm section headers and writes
those three names onto the club.
"""

import csv
from pathlib import Path

from npl.sheetload import parse_farm_squad_names
from npl.transactions.clubs import franchise_number, tab_id_for

NAME_FIELDS = (
    ("triple_a", "triple_a_name"),
    ("double_a", "double_a_name"),
    ("single_a", "single_a_name"),
)


def tabs_for_team(team):
    """Stored tab first, then the current franchise tab if the stored name is old."""
    tabs = []
    stored = (getattr(team, "tab_id", None) or "").strip()
    if stored:
        tabs.append(stored)
    number = (
        franchise_number(stored)
        or franchise_number(getattr(team, "short_name", None))
        or franchise_number(getattr(team, "full_name", None))
    )
    if number:
        current = tab_id_for(number)
        if current not in tabs:
            tabs.append(current)
    return tabs


def names_from_grid(grid):
    return parse_farm_squad_names(grid)


def apply_farm_squad_names(team, names, overwrite=False):
    """Write found names onto the club.

    A blank sheet header leaves the stored name alone. A name already on
    the club stays unless overwrite is set, so an admin rename is kept.
    """
    changed = []
    for key, field in NAME_FIELDS:
        value = (names.get(key) or "").strip() or None
        if not value:
            continue
        current = (getattr(team, field) or "").strip()
        if current and not overwrite:
            continue
        if current != value:
            setattr(team, field, value)
            changed.append(field)
    if changed:
        team.save(update_fields=changed)
    return changed


def grid_from_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def csv_path_for_tab(directory, tab):
    root = Path(directory)
    candidates = (
        root / f"{tab}.csv",
        root / f"{tab.replace(' ', '_').replace('#', '')}.csv",
        root / f"{tab.replace(' ', '_')}.csv",
    )
    for path in candidates:
        if path.is_file():
            return path
    return None
