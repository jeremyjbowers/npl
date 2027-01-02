"""Fill blank NPL service time on unowned players from the sheet's Free Agents tab.

The MLS column on the site is NPL service time. It was loaded from the club
books, so a player who left a club before that load, or who was never on an
NPL roster, has none. The league sheet's 2027 Free Agents tab carries the
figure for every player on it: a decimal like 9.007, or a four-digit year
(2021) for a player with no service yet, which the site keeps as mls_year.

Blanks are filled. MLS only ever goes up (Jeremy, 2027-01-01), so when the
sheet's figure is larger than the site's, the sheet's wins; a smaller one is
ignored. And a figure missing the trailing zeros of its days (9.09, from a
spreadsheet number cell) is written out as x.xxx (9.090).
"""

import re
from decimal import Decimal, InvalidOperation

from django.db.models import Q

from npl import free_agents, models
from npl.service_time import format_mls, mark_five_plus

_YEAR = re.compile(r"^(20\d\d)(\.0+)?$")


def parse_mls(text):
    """("mls", "9.007") or ("year", "2021") or (None, "")."""
    text = (text or "").strip()
    match = _YEAR.match(text)
    if match:
        return "year", match.group(1)
    if "." in text:
        try:
            Decimal(text)
        except InvalidOperation:
            return None, ""
        return "mls", format_mls(text)
    return None, ""


def sheet_mls(payload=None):
    """MLB id -> the MLS cell, first row wins."""
    payload = payload or free_agents.load_free_agent_sheet()
    found = {}
    for section in payload.get("sections") or []:
        labels = [column["label"] for column in section.get("columns") or []]
        if "MLS" not in labels:
            continue
        index = labels.index("MLS")
        for row in section["players"]:
            if row["mlb_id"] and row["mlb_id"] not in found and index < len(row["cells"]):
                text = row["cells"][index]["text"]
                if text:
                    found[row["mlb_id"]] = text
    return found


def blank_unowned():
    """Unowned players with no MLS and no arrival year."""
    return models.Player.objects.filter(is_owned=False).filter(
        Q(mls_time__isnull=True) | Q(mls_time="")
    ).filter(Q(mls_year__isnull=True) | Q(mls_year=""))


def has_npl_history(ids):
    """Players who were ever on an NPL club: a ledger row or the rostered flag."""
    ids = list(ids)
    seen = set()
    for start in range(0, len(ids), 1000):
        chunk = ids[start : start + 1000]
        seen.update(
            models.Transaction.objects.filter(player_id__in=chunk).values_list("player_id", flat=True)
        )
        seen.update(
            models.Player.objects.filter(mlb_id__in=chunk, has_been_rostered=True).values_list(
                "mlb_id", flat=True
            )
        )
    return seen


def mls_key(text):
    """(years, days) for comparing MLS strings; None sorts lowest."""
    match = re.fullmatch(r"(\d+)\.(\d{3})", format_mls(text))
    if not match:
        return (-1, -1)
    return (int(match.group(1)), int(match.group(2)))


def _players(cells):
    ids = list(cells)
    players = []
    for start in range(0, len(ids), 1000):
        players.extend(
            models.Player.objects.filter(mlb_id__in=ids[start : start + 1000]).exclude(mls_time=None).exclude(mls_time="")
        )
    players.sort(key=lambda p: ((p.last_name or "").lower(), p.name or ""))
    return players


def plan(payload=None):
    """What an import would write, and the MLB-tab blanks it leaves."""
    cells = sheet_mls(payload)
    fills, years, left = [], [], []
    for player in blank_unowned().order_by("last_name", "name"):
        kind, value = parse_mls(cells.get(player.mlb_id))
        if kind == "mls":
            fills.append((player, value))
        elif kind == "year":
            years.append((player, value))
        else:
            left.append(player)
    # Report only the blanks the MLB tab shows. MiLB players have no MLS column.
    from npl.free_agent_pool import free_agent_players

    pool = set(free_agent_players().values_list("mlb_id", flat=True))
    left = [p for p in left if p.mlb_id in pool]
    history = has_npl_history(p.mlb_id for p in left)
    short = [
        (player, format_mls(player.mls_time))
        for player in models.Player.objects.filter(mls_time__regex=r"^[0-9]+\.[0-9]{1,2}$").order_by("last_name", "name")
    ]
    raises = []
    for player in _players(cells):
        kind, value = parse_mls(cells[player.mlb_id])
        current = format_mls(player.mls_time)
        if kind == "mls" and player.mls_time and mls_key(value) > mls_key(current):
            raises.append((player, value))
    short = [(p, v) for p, v in short if p.mlb_id not in {r.mlb_id for r, _ in raises}]
    return {
        "raises": raises,
        "short": short,
        "fills": fills,
        "years": years,
        "never_npl": [p for p in left if p.mlb_id not in history],
        "leftovers": [p for p in left if p.mlb_id in history],
    }


def apply(result):
    for player, value in result.get("raises", []):
        player.mls_time = value
        player.service_time = Decimal(value)
        mark_five_plus(player)
        player.save(update_fields=["mls_time", "service_time", "five_plus_service"])
    for player, value in result.get("short", []):
        player.mls_time = value
        player.save(update_fields=["mls_time"])
    for player, value in result["fills"]:
        player.mls_time = value
        player.service_time = Decimal(value)
        mark_five_plus(player)
        player.save(update_fields=["mls_time", "service_time", "five_plus_service"])
    for player, value in result["years"]:
        player.mls_year = value
        player.save(update_fields=["mls_year"])
