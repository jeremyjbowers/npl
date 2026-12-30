"""How one trade piece reads on a trade card.

Players read "POS First Last". Picks read "ABBR YEAR 2nd Round" (the club
whose pick it was, the draft year, the round). Money reads "$750,000 cash".
Sheet rows store names as "Last, First" and picks as "DockHounds 1st";
site rows store "First Last" and link the DraftPick through the proposal.
"""

import re

from npl.transactions.catalog import (
    ASSET_CAP,
    ASSET_CARRIED_SALARY,
    ASSET_CASH,
    ASSET_DRAFT_PICK,
    ASSET_FUTURE,
    ASSET_IFA,
    sheet_asset_qualifier,
    sheet_asset_type,
)

PLAYER, PICK, OTHER = 0, 1, 2

SITE_PICK = re.compile(r"(?P<year>\d{4})\s+Rule\s*4,\s*(?P<round>[^,(]+?)(?:,\s*#\d+)?\s*\((?P<club>[^)]+)\)", re.I)
SHEET_PICK = re.compile(
    r"^(?:(?P<year>\d{4})\s+)?(?P<club>.+?)\s+(?:(?P<year2>\d{4})\s+)?(?P<round>\d+)(?:st|nd|rd|th)\b",
    re.I,
)
ROUND_WORDS = {"1.1": "PPI", "1.2": "Comp A", "2.1": "Comp B", "ppi": "PPI", "comp a": "Comp A", "comp b": "Comp B"}


def ordinal(number):
    number = int(number)
    if 10 <= number % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def round_text(value):
    text = str(value or "").strip()
    text = re.sub(r"^round\s+", "", text, flags=re.I)
    if text.lower() in ROUND_WORDS:
        return ROUND_WORDS[text.lower()]
    if text.isdigit():
        return f"{ordinal(text)} Round"
    return f"Round {text}" if text else "Round ?"


def person_name(text):
    """'Last, First' (old sheet rows) to 'First Last'."""
    text = (text or "").strip()
    if text.count(",") == 1:
        last, first = [part.strip() for part in text.split(",")]
        if last and first:
            suffix = ""
            parts = first.split()
            if parts and parts[-1].rstrip(".").lower() in {"jr", "sr", "ii", "iii", "iv"}:
                suffix = " " + parts.pop()
                first = " ".join(parts)
            return f"{first} {last}{suffix}".strip()
    return text


class ClubCodes:
    """Club name to abbreviation, one lookup per name per page."""

    def __init__(self):
        self._cache = {}

    def code(self, team=None, label=None):
        if team is not None and getattr(team, "abbreviation", None):
            return team.abbreviation
        key = (label or "").strip()
        if not key:
            return ""
        if key not in self._cache:
            from npl.transactions.clubs import franchise_number, team_for_label

            found = team_for_label(key) if franchise_number(key) is not None else None
            self._cache[key] = (found.abbreviation if found and found.abbreviation else key)
        return self._cache[key]


def _linked_pick(row):
    if not getattr(row, "proposal_id", None):
        return None
    for asset in row.source_assets.all():
        if asset.draft_pick_id:
            return asset.draft_pick
    return None


def _pick_text(row, clubs):
    """Returns (text, used_note)."""
    pick = _linked_pick(row)
    if pick is not None:
        parts = [clubs.code(pick.original_team) if pick.original_team_id else "", str(pick.year or "")]
        parts.append(round_text(pick.round_label or pick.draft_round))
        text = " ".join(part for part in parts if part)
        if pick.draft_type and pick.draft_type != pick.RULE4_TYPE:
            text += f" ({pick.get_draft_type_display()})"
        return text, False

    raw_player = (getattr(row, "raw_player", None) or "").strip()
    sources = [getattr(row, "raw_draft_pick", None), getattr(row, "notes", None)]
    if sheet_asset_type(raw_player) != ASSET_DRAFT_PICK:
        sources.insert(0, raw_player)
    rule5 = sheet_asset_qualifier(raw_player) == "rule5"
    for source in sources:
        text = (source or "").strip()
        if not text:
            continue
        match = SITE_PICK.search(text)
        if match:
            out = " ".join([clubs.code(label=match["club"]), match["year"], round_text(match["round"])])
            return out, text == (getattr(row, "notes", None) or "").strip()
        match = SHEET_PICK.match(text)
        if match:
            year = match["year"] or match["year2"] or ""
            parts = [clubs.code(label=match["club"]), year, round_text(match["round"])]
            out = " ".join(part for part in parts if part)
            if rule5:
                out += " (Rule 5)"
            return out, text == (getattr(row, "notes", None) or "").strip()
    return ("Rule 5 draft pick" if rule5 else "Draft pick"), False


def _money(row):
    amount = getattr(row, "cash_considerations", None)
    return f"${amount:,.0f}" if amount else ""


def piece_for(row, clubs):
    """{"order", "text", "player_id", "row", "used_note"} for one receipt."""
    raw_player = (getattr(row, "raw_player", None) or "").strip()
    asset = sheet_asset_type(raw_player)
    linked = getattr(row, "player_id", None) and getattr(row, "player", None)
    used_note = False
    if linked and not asset:
        position = (row.player.position or "").strip()
        name = row.player.name or person_name(raw_player)
        text = f"{position} {name}".strip()
        return {"order": PLAYER, "text": text, "player_id": row.player_id, "row": row, "used_note": False}
    if asset == ASSET_DRAFT_PICK or getattr(row, "raw_draft_pick", None) or _linked_pick(row) is not None:
        text, used_note = _pick_text(row, clubs)
        return {"order": PICK, "text": text, "player_id": None, "row": row, "used_note": used_note}
    note = (getattr(row, "notes", None) or "").strip()
    if asset == ASSET_CASH:
        text = f"{_money(row)} cash".strip() if _money(row) else "Cash"
    elif asset == ASSET_IFA:
        text = f"{_money(row)} IFA pool".strip() if _money(row) else "IFA pool"
    elif asset == ASSET_CAP:
        text = f"{_money(row)} cap space".strip() if _money(row) else "Cap space"
    elif asset == ASSET_CARRIED_SALARY:
        text = f"Carried salary ({note})" if note else "Carried salary"
        used_note = bool(note)
    elif asset == ASSET_FUTURE:
        text = "Future considerations"
    elif raw_player:
        text = person_name(raw_player)
        return {"order": PLAYER, "text": text, "player_id": getattr(row, "player_id", None), "row": row, "used_note": False}
    else:
        text = _money(row) or "Other"
    return {"order": OTHER, "text": text, "player_id": None, "row": row, "used_note": used_note}


def pieces_for(rows, clubs):
    """Players, then picks, then everything else; each group keeps its order."""
    pieces = [piece_for(row, clubs) for row in rows]
    return sorted(pieces, key=lambda piece: piece["order"])
