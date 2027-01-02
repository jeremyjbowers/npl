"""A read-only mirror of the free agent auction portal (a Google sheet).

This offseason the directors run auctions in the portal sheet. Clubs bid and
nominate through Google Forms. The site reads the sheet's Offseason and IFA
tabs and shows them with live countdown clocks and links to the forms. It
never writes to the sheet and never calculates a price or an end time of its
own: the sheet's Current Price, Minimum Increment and Expires At win.

Reads go through the Sheets API with the site's service account, which also
returns the colors the sheet uses as labels (orange name = QO free agent,
blue name = player option, purple row = auction not yet open). When that
credential can't read the sheet, the public CSV export of each tab is the
same grid without the colors.
"""

import csv
import io
import logging
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from npl import models

logger = logging.getLogger(__name__)

EASTERN = ZoneInfo("America/New_York")
CACHE_SECONDS = 60

# The portal's tabs: (key, tab name, gid for the CSV export, title on the page).
TABS = (
    ("offseason", "Offseason", "0", "Offseason free agents"),
    ("ifa", "IFA", "56106836", "International free agents"),
)
# The nav's Auctions menu and the page's tabs, in this order.
NAV_ORDER = ("ifa", "offseason")
NAV_LABELS = {"ifa": "International", "offseason": "Offseason MLB / MiLB"}
LAST_COLUMN = "Q"
LAST_ROW = 600

# Header labels in the portal, normalized, to the field each one fills.
_FIELDS = {
    "player": "player",
    "mlb#": "mlb_id",
    "pos": "position",
    "team": "mlb_team",
    "mls": "mls",
    "opt": "options",
    "sta": "status",
    "winner": "leader",
    "current price": "price",
    "minimum increment": "increment",
    "auction increment": "increment",
    "expires at": "expires",
    "bid count": "bid_count",
    "auction minimum": "minimum",
    "minimum": "minimum",
    "post time": "posted",
    "top bid time": "top_bid_time",
}

# The form links sit in column B next to these labels, above the table.
_FORM_LABELS = {
    "bid form:": "bid_form",
    "nomination form:": "nomination_form",
    "eligibility rules:": "eligibility_rules",
}

_DATE_FORMATS = (
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %I:%M %p",
    "%Y-%m-%d %H:%M:%S",
    "%m/%d/%Y",
)

_ERROR_VALUES = {"#N/A", "#REF!", "#VALUE!", "#ERROR!", "#NAME?", "#DIV/0!", "-", "Loading..."}

_cache = {"at": 0.0, "payload": None}


def clear_auction_sheet_cache():
    _cache["at"] = 0.0
    _cache["payload"] = None


class Cell:
    """A cell's text and the two colors the portal uses as labels."""

    __slots__ = ("text", "fg", "bg")

    def __init__(self, text="", fg=None, bg=None):
        self.text = "" if text is None else str(text).strip()
        self.fg = fg
        self.bg = bg


def _rgb(color):
    if not color:
        return None
    return tuple(int(round(float(color.get(name, 0)) * 255)) for name in ("red", "green", "blue"))


# ---------------------------------------------------------------- reading


def _fetch_grid(tab):
    """Cells with text and fill colors through the Sheets API."""
    from googleapiclient.discovery import build

    from npl import utils

    creds = utils.get_google_creds(["https://www.googleapis.com/auth/spreadsheets.readonly"])
    service = build("sheets", "v4", credentials=creds, cache_discovery=False)
    result = (
        service.spreadsheets()
        .get(
            spreadsheetId=settings.AUCTION_SHEET_ID,
            ranges=[utils.quote_sheet_range(f"{tab}!A1:{LAST_COLUMN}{LAST_ROW}")],
            includeGridData=True,
            fields=(
                "sheets(data(rowData(values("
                "formattedValue,hyperlink,"
                "effectiveFormat(backgroundColor,textFormat(foregroundColor))"
                "))))"
            ),
        )
        .execute()
    )
    sheets = result.get("sheets") or []
    if not sheets:
        return []
    data = (sheets[0].get("data") or [{}])[0]
    grid = []
    for row in data.get("rowData") or []:
        cells = []
        for value in row.get("values") or []:
            style = value.get("effectiveFormat") or {}
            text_format = style.get("textFormat") or {}
            cells.append(
                Cell(
                    value.get("formattedValue") or value.get("hyperlink") or "",
                    fg=_rgb(text_format.get("foregroundColor")),
                    bg=_rgb(style.get("backgroundColor")),
                )
            )
        grid.append(cells)
    return grid


def _fetch_csv(gid):
    url = (
        "https://docs.google.com/spreadsheets/d/"
        f"{settings.AUCTION_SHEET_ID}/export?format=csv&gid={gid}"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "npl-auction-mirror"})
    with urllib.request.urlopen(request, timeout=20) as response:
        text = response.read().decode("utf-8-sig")
    if "Player" not in text:
        raise ValueError("Auction portal export was not the sheet")
    return [[Cell(value) for value in row] for row in csv.reader(io.StringIO(text))]


def _read_tab(tab, gid):
    try:
        grid = _fetch_grid(tab)
        if grid:
            return grid, True
    except Exception as exc:
        logger.warning("Auction portal tab %s could not be read through the Sheets API: %s", tab, exc)
    try:
        return _fetch_csv(gid), False
    except Exception as exc:
        logger.warning("Auction portal tab %s could not be read from the public CSV: %s", tab, exc)
    return None, False


# ---------------------------------------------------------------- parsing


def _text(row, index):
    if index is None or index >= len(row):
        return ""
    text = row[index].text
    return "" if text in _ERROR_VALUES or text.startswith("#") else text


def _normalize(label):
    label = re.sub(r"\(.*?\)", "", label or "").strip().lower()
    return re.sub(r"\s+", " ", label)


def _number(text):
    cleaned = (text or "").replace("$", "").replace(",", "").strip()
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _when(text):
    text = (text or "").strip()
    if not text:
        return None
    for pattern in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, pattern)
        except ValueError:
            continue
        return parsed.replace(tzinfo=EASTERN)
    return None


def _is_orange(color):
    return bool(color) and color[0] >= 200 and 100 <= color[1] <= 200 and color[2] <= 80


def _is_blue(color):
    return bool(color) and color[2] >= 200 and color[0] <= 80 and color[1] <= 120


def _is_unopened_fill(color):
    # The legend's light purple, (234, 209, 220).
    return bool(color) and color[0] >= 220 and 195 <= color[1] <= 225 and 205 <= color[2] <= 235 and color[0] > color[1]


def format_amount(value, dollars):
    if value is None:
        return ""
    if dollars:
        return f"${int(value):,}"
    value = value.normalize()
    if value == value.to_integral():
        return f"{int(value)}"
    return f"{value:f}"


def _links(grid):
    links = {}
    for row in grid:
        key = _FORM_LABELS.get(_normalize(_text(row, 0)))
        if key and _text(row, 1).startswith("http"):
            links[key] = _text(row, 1)
    return links


def auction_state(auction, now):
    """open, upcoming (posted later or shaded "not yet opened") or closed (past Expires At).

    Worked out on each request, so a cached read never freezes the clock.
    """
    if auction["expires"] and auction["expires"] <= now:
        return "closed"
    if auction["posted"]:
        return "upcoming" if auction["posted"] > now else "open"
    return "upcoming" if auction["unopened_fill"] else "open"
    return "open"


def parse_auction_tab(grid, key, dollars=False):
    """The auctions listed on one portal tab, in the sheet's order."""
    header_at = None
    columns = {}
    for position, row in enumerate(grid or []):
        if _text(row, 0) == "Player":
            header_at = position
            for index, cell in enumerate(row):
                field = _FIELDS.get(_normalize(cell.text))
                if field and field not in columns:
                    columns[field] = index
            break
    auctions = []
    if header_at is None:
        return {"links": _links(grid or []), "auctions": auctions, "found_header": False}

    for row in grid[header_at + 1 :]:
        name = _text(row, columns.get("player", 0))
        if not name or name.upper().startswith("TEMPLATE"):
            continue
        get = lambda field: _text(row, columns.get(field))  # noqa: E731
        name_cell = row[columns.get("player", 0)]
        price = _number(get("price"))
        increment = _number(get("increment"))
        bids = _number(get("bid_count"))
        bid_count = int(bids) if bids is not None else None
        expires = _when(get("expires"))
        posted = _when(get("posted"))
        status = get("status")
        row_fill = name_cell.bg
        if bid_count and price is not None and increment is not None:
            next_bid = price + increment
        else:
            next_bid = price
        mlb_id = get("mlb_id")
        auctions.append(
            {
                "kind": key,
                "player": name,
                "mlb_id": mlb_id if mlb_id.isdigit() else "",
                "position": get("position"),
                "mlb_team": get("mlb_team"),
                "mls": get("mls"),
                "options": get("options"),
                "status": status,
                "qo": status.upper() == "QO" or _is_orange(name_cell.fg),
                "player_option": _is_blue(name_cell.fg),
                "leader": get("leader") if bid_count or get("leader") else "",
                "price": format_amount(price, dollars),
                "increment": format_amount(increment, dollars),
                "next_bid": format_amount(next_bid, dollars),
                "minimum": format_amount(_number(get("minimum")), dollars),
                "bid_count": bid_count,
                "expires": expires,
                "expires_text": get("expires"),
                "posted": posted,
                "top_bid_time": _when(get("top_bid_time")),
                "unopened_fill": _is_unopened_fill(row_fill),
                "milb": (not dollars) and price is not None and price < 10,
            }
        )
    return {"links": _links(grid), "auctions": auctions, "found_header": True}


# ---------------------------------------------------------------- page data


def _prefill(template, player):
    if not template or "{player}" not in template:
        return ""
    return template.replace("{player}", urllib.parse.quote_plus(player))


def _link_players_and_clubs(auctions):
    ids = {a["mlb_id"] for a in auctions if a["mlb_id"]}
    known = set(models.Player.objects.filter(mlb_id__in=ids).values_list("mlb_id", flat=True)) if ids else set()
    clubs = {}
    for team in models.Team.objects.exclude(short_name__isnull=True).exclude(short_name=""):
        clubs[team.short_name.lower()] = team.short_name.lower()
    for auction in auctions:
        auction["player_href"] = f"/players/{auction['mlb_id']}/" if auction["mlb_id"] in known else ""
        leader = (auction["leader"] or "").lower()
        auction["leader_href"] = f"/teams/{clubs[leader]}/" if leader in clubs else ""


def load_auction_sheet():
    """Both portal tabs, ready for the page. A good read is reused for a minute."""
    clock = time.monotonic()
    cached = _cache["payload"]
    if cached is not None and clock - _cache["at"] < CACHE_SECONDS:
        return cached

    sections = []
    errors = []
    colors = True
    for key, tab, gid, title in TABS:
        grid, with_colors = _read_tab(tab, gid)
        if grid is None:
            errors.append(tab)
            continue
        colors = colors and with_colors
        parsed = parse_auction_tab(grid, key, dollars=(key == "ifa"))
        sections.append({"key": key, "tab": tab, "title": title, **parsed})

    payload = {
        "sections": sections,
        "errors": errors,
        "colors": colors,
        "read_at": timezone.now(),
    }
    if not errors:
        _cache["at"] = clock
        _cache["payload"] = payload
    return payload


def page_context(now=None):
    """What the auctions mirror page shows."""
    payload = load_auction_sheet()
    now = now or timezone.now()
    sections = []
    for section in payload["sections"]:
        key = section["key"]
        links = dict(section["links"])
        defaults = settings.AUCTION_FORMS.get(key, {})
        for name in ("bid_form", "nomination_form"):
            links.setdefault(name, defaults.get(name, ""))
        prefill = defaults.get("bid_prefill", "")
        auctions = [dict(auction) for auction in section["auctions"]]
        for auction in auctions:
            auction["state"] = auction_state(auction, now)
            auction["bid_href"] = _prefill(prefill, auction["player"]) or links["bid_form"]
            auction["prefilled"] = bool(_prefill(prefill, auction["player"]))
        _link_players_and_clubs(auctions)
        far = datetime.max.replace(tzinfo=EASTERN)
        open_ = sorted((a for a in auctions if a["state"] == "open"), key=lambda a: a["expires"] or far)
        upcoming = sorted((a for a in auctions if a["state"] == "upcoming"), key=lambda a: a["posted"] or far)
        closed = sorted((a for a in auctions if a["state"] == "closed"), key=lambda a: a["expires"] or far, reverse=True)
        sections.append(
            {
                **section,
                "links": links,
                "open": open_,
                "upcoming": upcoming,
                "closed": closed,
                "dollars": key == "ifa",
            }
        )
    tender = tender_sheet_url()
    return {
        "auction_sections": sections,
        "auction_sheet_errors": payload["errors"],
        "auction_sheet_read_at": payload["read_at"],
        "auction_sheet_url": settings.AUCTION_PORTAL_URL,
        "tender_sheet_url": tender,
        "now": now,
    }


def tender_sheet_url():
    """The tender sheet download: a configured address, else the file kept in static/files/."""
    configured = getattr(settings, "TENDER_SHEET_URL", "")
    if configured:
        return configured
    name = getattr(settings, "TENDER_SHEET_FILE", "")
    if not name:
        return ""
    from django.contrib.staticfiles import finders
    from django.templatetags.static import static

    if finders.find(name):
        return static(name)
    return ""
