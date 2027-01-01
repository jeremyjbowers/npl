"""Club rosters as CSV: every club in one file, or one club alone.

Every club's roster as one CSV, in the column order of the league's old sheet.

Lukas asked for these columns, in this order, for all 24 clubs:

    fName lName ssid mlbid npl_team pos mlb_team service opt sta
    <eight salary years> BO roster_status

npl_team is the franchise number (1-24, clubs.FRANCHISES), as the old
sheet's TID column and Lukas's service-time script use it. The salary years
run from the year before the league year through six years after it, so in
the 2027 league year they are 2026-2033. roster_status uses the old sheet's
section names ("Active Roster", "Triple-A", "Non-Roster" ...).
"""

import csv

from django.db.models import Prefetch

from npl import models
from npl.transactions.clubs import franchise_number

FIXED_COLUMNS = [
    "fName",
    "lName",
    "ssid",
    "mlbid",
    "npl_team",
    "pos",
    "mlb_team",
    "service",
    "opt",
    "sta",
]

# Same precedence as the old roster sheet's section headers.
ROSTER_STATUS_LABELS = (
    ("roster_7dayIL", "7-Day Injured List"),
    ("roster_56dayIL", "56-Day Injured List"),
    ("roster_eosIL", "End of Season Injured List"),
    ("roster_restricted", "Restricted List"),
    ("roster_tripleA_option", "On Option"),
    ("roster_tripleA", "Triple-A"),
    ("roster_doubleA", "Double-A"),
    ("roster_singleA", "Single-A"),
    ("roster_outrighted", "Assigned Outright"),
    ("roster_foreign", "Foreign"),
    ("roster_retired", "Retired"),
    ("roster_nonroster", "Non-Roster"),
)
ACTIVE_ROSTER = "Active Roster"
_STATUS_ORDER = {label: index for index, label in enumerate([ACTIVE_ROSTER] + [l for _f, l in ROSTER_STATUS_LABELS])}


def salary_years(league_year=None):
    start = int(league_year or models.LeagueSettings.year()) - 1
    return list(range(start, start + 8))


def columns(years):
    return FIXED_COLUMNS + [str(year) for year in years] + ["BO", "roster_status"]


def roster_status_label(player):
    for field, label in ROSTER_STATUS_LABELS:
        if getattr(player, field, False):
            return label
    if getattr(player, "roster_40man", False):
        return ACTIVE_ROSTER
    return ""


def team_number(team):
    for label in (getattr(team, "tab_id", None), team.short_name, team.full_name, team.abbreviation):
        number = franchise_number(label)
        if number:
            return number
    return None


def _names(player):
    first = (player.first_name or "").strip()
    last = (player.last_name or "").strip()
    if first or last:
        return first, last
    parts = (player.name or "").strip().split(" ", 1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return "", parts[0] if parts else ""


def _blank(value):
    return "" if value is None else value


def player_row(player, years, number):
    first, last = _names(player)
    contract = player.contract
    by_year = {}
    buyout = ""
    if contract is not None:
        for year in contract.contractyear_set.all():
            by_year[year.year] = year
        if contract.buyout_amount:
            buyout = contract.buyout_amount
    salaries = []
    for year in years:
        item = by_year.get(year)
        salaries.append("" if item is None or item.declined else item.amount)
    return [
        first,
        last,
        _blank(player.scoresheet_id),
        player.mlb_id,
        _blank(number),
        _blank(player.position),
        _blank(player.mlb_org),
        player.mls_time or _blank(player.mls_year),
        _blank(player.options),
        (player.status or "").upper(),
        *salaries,
        buyout,
        roster_status_label(player),
    ]


def rows(league_year=None, team=None):
    """Header row, then one row per rostered player, ordered by club number.

    Pass team for one club's roster alone.
    """
    years = salary_years(league_year)
    contracts = models.Contract.objects.prefetch_related(
        Prefetch("contractyear_set", queryset=models.ContractYear.objects.order_by("year", "pk"))
    )
    players = (
        models.Player.objects.filter(team__active=True)
        .select_related("team")
        .defer("stats", "scoresheet_defense", "scoresheet_offense")
        .prefetch_related(Prefetch("contract_set", queryset=contracts))
    )
    if team is not None:
        players = players.filter(team=team)
    body = []
    for player in players:
        number = team_number(player.team)
        row = player_row(player, years, number)
        body.append(
            (
                (
                    number or 99,
                    player.team.short_name or "",
                    _STATUS_ORDER.get(row[-1], len(_STATUS_ORDER)),
                    row[1].lower(),
                    row[0].lower(),
                    player.mlb_id,
                ),
                row,
            )
        )
    body.sort(key=lambda item: item[0])
    return [columns(years)] + [row for _key, row in body]


def write_csv(handle, league_year=None, team=None):
    writer = csv.writer(handle)
    for row in rows(league_year, team):
        writer.writerow(row)
