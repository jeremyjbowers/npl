"""Rows of the old league-sheet transaction tabs, read into Transaction fields.

The director audit reads a saved copy of those tabs with these helpers. The
loader that read the live sheet, ``initial_load_transactions``, is retired in
``npl/deprecated/sheet_loaders``.
"""

import re

from dateutil.parser import parse

from npl import models
from npl.transactions.catalog import normalize_sheet_type, sheet_asset_type

SKIP_TYPES = {"", "transaction", "ss"}


ARCHIVE_YEARS_BACK = 2


def default_archive_years():
    """The league year and the two years before it. The old sheet reload loaded these.

    Two back keeps the last two seasons of trades on the site, since the
    trades page and the trades tool read their pieces from these rows. A
    year with no tab yet, such as the league year before its first move,
    is skipped.
    """
    year = models.LeagueSettings.year()
    return tuple(year - back for back in range(ARCHIVE_YEARS_BACK + 1))


def _cell(row, index):
    if index >= len(row) or row[index] is None:
        return ""
    return str(row[index]).strip()


def _blank(value):
    return value.strip() in {"", "-", "—"}


def _mlb_id(value):
    text = value.strip()
    if _blank(text):
        return None
    digits = re.sub(r"\D", "", text)
    return digits or None


def _plain_dollars(notes):
    text = (notes or "").strip()
    if not text or not re.fullmatch(r"\$[\d,]+k?", text, flags=re.IGNORECASE):
        return None
    multiplier = 1000 if text.lower().endswith("k") else 1
    digits = re.sub(r"[^\d]", "", text)
    if not digits:
        return None
    return int(digits) * multiplier


def parse_transaction_row(row):
    """Turn one sheet row into Transaction fields, or None when it is not a transaction."""
    raw_date = _cell(row, 0)
    raw_type = _cell(row, 5)
    if normalize_sheet_type(raw_type) is None and raw_type.strip().lower() in SKIP_TYPES:
        return None
    try:
        when = parse(raw_date).date()
    except (TypeError, ValueError, OverflowError):
        return None

    player = _cell(row, 2)
    notes = _cell(row, 7)
    acquiring = _cell(row, 6)
    payload = {
        "raw_date": raw_date,
        "date": when,
        "raw_team": _cell(row, 1),
        "raw_player": player,
        "mlb_id": _mlb_id(_cell(row, 4)),
        "raw_transaction_type": raw_type,
        "raw_acquiring_team": "" if _blank(acquiring) else acquiring,
        "notes": notes,
        "is_archive_transaction": True,
        "cash_considerations": None,
        "raw_draft_pick": "",
    }
    asset = sheet_asset_type(player)
    if asset in {"cash", "ifa", "cap"}:
        payload["cash_considerations"] = _plain_dollars(notes)
    if asset == "draft_pick":
        payload["raw_draft_pick"] = notes
    return payload
