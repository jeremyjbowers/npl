"""Rule 4 draft picks from the league's draft sheet.

The draft sheet (settings.RULE4_SHEET_ID, tab "<year> Rule 4") is the
authority for which club holds each pick and the pick's slot value. Its
roster and cash columns on the right are not read here: the site is the
authority for rosters and cash.

Each pick row carries a DPID such as 2027.15.1: the year, the original
club's franchise number, and the round (1.1 is PPI, 1.2 and 2.1 the
compensation rounds). The loader matches picks on that id, so running it
again only changes what changed on the sheet.

A pick that moved in a trade posted on the site stays with the club that
received it, even if the sheet has not caught up. The loader reports it.
"""

import re
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction

from npl import models
from npl.transactions.catalog import ASSET_DRAFT_PICK
from npl.transactions.clubs import FRANCHISES, current_team, franchise_number, team_for_label

DPID = re.compile(r"^(\d{4})\.(\d{1,2})\.(\d+(?:\.\d+)?)$")

# Columns on the "<year> Rule 4" tab, read from column A.
COL_ROUND = 1  # B: RD, e.g. 1 or 1.1
COL_ROUND_PICK = 2  # C: RDP
COL_ORIGINAL_ID = 4  # E: TID, the original club's franchise number
COL_DPID = 5  # F: DPID
COL_HOLDER_ID = 7  # H: DTID, the club that holds the pick now
COL_OVERALL = 10  # K: P#
COL_SLOT = 11  # L: Slot
COL_HOLDER = 12  # M: Team
COL_ORIGINAL = 13  # N: Original Team
COL_PLAYER = 14  # O: Player
COL_MLBID = 18  # S: MLBID
LAST_COLUMN = "S"


def sheet_range(year):
    return f"{year} Rule 4!A1:{LAST_COLUMN}"


def _cell(row, index):
    if index >= len(row):
        return ""
    value = row[index]
    return "" if value is None else str(value).strip()


def _blank(value):
    return value in ("", "-", "—")


def _int(value):
    if _blank(value):
        return None
    try:
        return int(Decimal(str(value).replace(",", "")))
    except (InvalidOperation, ValueError):
        return None


def _money(value):
    if _blank(value):
        return None
    text = re.sub(r"[^0-9.\-]", "", str(value))
    if not text:
        return None
    try:
        return int(Decimal(text))
    except InvalidOperation:
        return None


def _franchise(number_text, name):
    number = _int(number_text)
    if number in FRANCHISES:
        return number
    return franchise_number(name)


def parse_rule4_rows(values, year):
    """Pick rows from the tab, in sheet order.

    A row without a holding club or a slot value is a placeholder, such as a
    PPI or compensation pick that has not been awarded. It comes back with
    assigned False.
    """
    picks = []
    year = str(year)
    for row in values or []:
        dpid = _cell(row, COL_DPID)
        match = DPID.match(dpid)
        if not match or match.group(1) != year:
            continue
        round_label = match.group(3)
        holder_name = _cell(row, COL_HOLDER)
        original_name = _cell(row, COL_ORIGINAL)
        holder = None if _blank(holder_name) else _franchise(_cell(row, COL_HOLDER_ID), holder_name)
        original = _franchise(match.group(2), original_name)
        slot = _money(_cell(row, COL_SLOT))
        player_name = _cell(row, COL_PLAYER)
        picks.append(
            {
                "sheet_pick_id": dpid,
                "round_label": round_label,
                "draft_round": int(round_label.split(".")[0]),
                "pick_number": _int(_cell(row, COL_ROUND_PICK)),
                "overall_pick_number": _int(_cell(row, COL_OVERALL)),
                "slot_value": slot,
                "holder": holder,
                "holder_name": "" if _blank(holder_name) else holder_name,
                "original": original,
                "original_name": "" if _blank(original_name) else original_name,
                "player_name": "" if _blank(player_name) else player_name,
                "mlb_id": _cell(row, COL_MLBID) if not _blank(_cell(row, COL_MLBID)) else "",
                "assigned": holder is not None and slot is not None,
            }
        )
    return picks


def _club(number, name, cache):
    key = (number, name)
    if key not in cache:
        team = current_team(number) if number else None
        if team is None and name:
            team = team_for_label(name)
        cache[key] = team
    return cache[key]


def _moved_on_site(pick):
    """The club a posted site trade last sent this pick to, if any."""
    asset = (
        models.TransactionAsset.objects.filter(
            draft_pick=pick,
            asset_type=ASSET_DRAFT_PICK,
            proposal__status=models.TransactionProposal.EXECUTED,
        )
        .order_by("-proposal__executed_at", "-proposal_id", "-id")
        .first()
    )
    return asset.to_team_id if asset else None


@transaction.atomic
def load_rule4_picks(rows, year, dry_run=False):
    """Create or update the year's Rule 4 picks from parsed sheet rows.

    Returns a report: created, updated, unchanged, placeholders, kept (a site
    trade wins over the sheet), unknown (a club the site cannot match), and
    missing (picks on the site the sheet no longer lists).
    """
    year = str(year)
    report = {
        "created": [],
        "updated": [],
        "unchanged": [],
        "placeholders": [],
        "kept": [],
        "unknown": [],
        "missing": [],
    }
    clubs = {}
    existing = {
        pick.sheet_pick_id: pick
        for pick in models.DraftPick.objects.filter(
            year=year, draft_type=models.DraftPick.RULE4_TYPE, sheet_pick_id__isnull=False
        )
    }
    seen = set()
    for row in rows:
        key = row["sheet_pick_id"]
        seen.add(key)
        if not row["assigned"]:
            report["placeholders"].append(key)
            continue
        holder = _club(row["holder"], row["holder_name"], clubs)
        original = _club(row["original"], row["original_name"], clubs)
        if holder is None:
            report["unknown"].append(f"{key}: {row['holder_name'] or row['holder']}")
            continue
        wanted = {
            "season": models.DraftPick.MIDSEASON,
            "draft_round": row["draft_round"],
            "round_label": row["round_label"],
            "pick_number": row["pick_number"],
            "overall_pick_number": row["overall_pick_number"],
            "slot_value": row["slot_value"],
            "original_team_id": original.pk if original else holder.pk,
            "team_id": holder.pk,
            "team_name": holder.short_name,
        }
        if row["player_name"]:
            wanted["player_name"] = row["player_name"]

        pick = existing.get(key)
        if pick is None:
            pick = models.DraftPick(
                year=year, draft_type=models.DraftPick.RULE4_TYPE, sheet_pick_id=key, **wanted
            )
            report["created"].append(key)
            if not dry_run:
                pick.save()
                _link_player(pick, row)
            continue

        if pick.team_id != holder.pk:
            site_holder = _moved_on_site(pick)
            if site_holder is not None and site_holder == pick.team_id:
                report["kept"].append(
                    f"{key}: sheet has {holder.short_name}, a posted site trade sent it to "
                    f"{pick.team.short_name if pick.team_id else 'no club'}"
                )
                wanted["team_id"] = pick.team_id
                wanted["team_name"] = pick.team.short_name if pick.team_id else pick.team_name

        changed = [field for field, value in wanted.items() if getattr(pick, field) != value]
        if not changed:
            report["unchanged"].append(key)
        else:
            report["updated"].append(f"{key}: {', '.join(sorted(changed))}")
            if not dry_run:
                for field, value in wanted.items():
                    setattr(pick, field, value)
                pick.save()
        if not dry_run:
            _link_player(pick, row)

    for key, pick in existing.items():
        if key not in seen:
            report["missing"].append(key)

    if dry_run:
        transaction.set_rollback(True)
    return report


def _link_player(pick, row):
    """Point the pick at its draftee without moving him. The site owns rosters."""
    if pick.player_id or not row.get("mlb_id"):
        return
    player = models.Player.objects.filter(mlb_id=str(row["mlb_id"])).first()
    if player is not None:
        models.DraftPick.objects.filter(pk=pick.pk).update(player=player, player_name=player.name)


def load_from_sheet(year, sheet_id=None, dry_run=False):
    from npl import utils

    values = utils.get_sheet(sheet_id or settings.RULE4_SHEET_ID, sheet_range(year))
    rows = parse_rule4_rows(values, year)
    return load_rule4_picks(rows, year, dry_run=dry_run)


def _sort_key(pick):
    try:
        round_order = float(pick.round_label or pick.draft_round or 0)
    except ValueError:
        round_order = float(pick.draft_round or 0)
    return (pick.year, round_order, pick.overall_pick_number or 0, pick.pick_number or 0, pick.pk)


def open_picks(teams=None):
    """Rule 4 picks still to be made, in draft order."""
    query = models.DraftPick.objects.filter(
        draft_type=models.DraftPick.RULE4_TYPE,
        player__isnull=True,
        skipped=False,
    ).select_related("team", "original_team")
    query = query.filter(player_name__isnull=True) | query.filter(player_name="")
    if teams is not None:
        query = query.filter(team__in=teams)
    return sorted(query, key=_sort_key)


def pick_brief(pick):
    return {
        "id": pick.pk,
        "label": pick.label,
        "year": pick.year,
        "round": pick.round_name,
        "round_label": pick.round_label,
        "overall_pick_number": pick.overall_pick_number,
        "slot_value": pick.slot_value,
        "original_team": pick.original_team.short_name if pick.original_team_id else None,
        "acquired": bool(pick.original_team_id and pick.original_team_id != pick.team_id),
    }


# Slot values in rounds 1-5 (and the PPI and compensation picks between
# them) are cash the club receives at the roster freeze. From round 6 on the
# slot only sets the bonus the club pays. NPL Rules 6.1.5.1-2.
SLOT_CASH_ROUNDS = 5


def slot_pool(picks):
    """Slot money a club's picks bring in. The draft sheet's Max Slot Remaining."""
    return sum(
        pick.slot_value or 0 for pick in picks if (pick.draft_round or 0) <= SLOT_CASH_ROUNDS
    )


def team_pick_summary(team):
    picks = open_picks([team])
    return {"picks": picks, "slot_pool": slot_pool(picks)}
