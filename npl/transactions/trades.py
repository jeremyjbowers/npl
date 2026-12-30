"""Group ledger rows under the trade they belong to.

A trade is one record: an id and a date, naming every club. The ledger
lines under it are the receipts. Older sheet rows have no trade id, so
pieces that sit next to each other, on the same date, between the same
two clubs, are shown as one deal. A different pair of clubs stays a
different deal. ``persist_archive_trades`` writes that same clustering
onto trade records.
"""

from collections import defaultdict


def is_trade_row(row):
    kind = getattr(row, "transaction_type", None)
    if kind is not None:
        code = (getattr(kind, "code", None) or "").strip().lower()
        label = (getattr(kind, "transaction_type", None) or "").strip().lower()
        if code == "trade" or label == "trade":
            return True
    raw = (getattr(row, "raw_transaction_type", None) or "").strip().lower()
    return raw == "trade"


def trade_rows_q():
    """Ledger lines that belong on the trades page.

    The complement is every other transaction. A line already attached to
    a trade stays with that deal even when its label is blank.
    """
    from django.db.models import Q

    trade_label = r"^\s*trade\s*$"
    return (
        Q(trade__isnull=False)
        | Q(transaction_type__code__iregex=trade_label)
        | Q(transaction_type__transaction_type__iregex=trade_label)
        | Q(raw_transaction_type__iregex=trade_label)
    )


def _label(team, raw):
    if team is not None and getattr(team, "short_name", None):
        return team.short_name
    text = (raw or "").strip()
    return text or ""


def join_parties(names):
    names = [name for name in names if name]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    if len(names) > 2:
        return ", ".join(names[:-1]) + f", and {names[-1]}"
    if names:
        return names[0]
    return ""


def parties_for(rows, trade=None):
    names = []
    if trade is not None:
        names = [team.short_name for team in trade.teams.all() if team.short_name]
    if not names:
        for row in rows:
            for label in (
                _label(getattr(row, "team", None), getattr(row, "raw_team", None)),
                _label(getattr(row, "acquiring_team", None), getattr(row, "raw_acquiring_team", None)),
            ):
                if label and label not in names:
                    names.append(label)
    return join_parties(sorted(names, key=str.lower))


def _side_key(team, team_id, raw):
    """One club, whether the sheet used the current name or an older one."""
    from npl.transactions.clubs import franchise_number

    if team is not None:
        number = (
            franchise_number(getattr(team, "tab_id", None))
            or franchise_number(getattr(team, "short_name", None))
            or franchise_number(getattr(team, "full_name", None))
        )
        if number is not None:
            return ("franchise", number)
    if team_id:
        return ("id", team_id)
    number = franchise_number(raw)
    if number is not None:
        return ("franchise", number)
    text = (raw or "").strip().lower()
    if text and text not in {"-", "—"}:
        return ("raw", text)
    return None


def _pair(row):
    sides = []
    for team, team_id, raw in (
        (getattr(row, "team", None), getattr(row, "team_id", None), getattr(row, "raw_team", None)),
        (
            getattr(row, "acquiring_team", None),
            getattr(row, "acquiring_team_id", None),
            getattr(row, "raw_acquiring_team", None),
        ),
    ):
        key = _side_key(team, team_id, raw)
        if key:
            sides.append(key)
    if len(sides) < 2:
        return None
    return tuple(sorted(sides))


def _take_unlinked_cluster(rows, index, used):
    """Trade rows with no id yet that sit together are one deal.

    The next row has to be the same date and the same two clubs. A
    different deal, a non-trade, or a row that already has a trade id
    ends the cluster. This is the same rule the log uses before a
    backfill has written ids.
    """
    row = rows[index]
    pair = _pair(row)
    members = [row]
    used.add(row.id)
    if not pair or not row.date:
        return members
    for later in rows[index + 1 :]:
        if later.id in used or getattr(later, "trade_id", None):
            break
        if not is_trade_row(later) or later.date != row.date or _pair(later) != pair:
            break
        members.append(later)
        used.add(later.id)
    return members


def archive_trade_groups(rows):
    """Clusters of old trade rows that do not belong to a trade yet."""
    rows = list(rows)
    used = set()
    groups = []
    for index, row in enumerate(rows):
        if row.id in used or getattr(row, "trade_id", None) or not is_trade_row(row):
            continue
        groups.append(_take_unlinked_cluster(rows, index, used))
    return groups


def _orphan_trades():
    """Trades with no ledger lines, keyed by date and the set of clubs.

    Reloading the archive sheet deletes and re-creates its rows, which cuts
    each backfilled trade off from its pieces. Matching the new rows back
    to those trades keeps every trade's public id stable.
    """
    from npl.models import Trade

    orphans = defaultdict(list)
    for trade in (
        Trade.objects.filter(receipts__isnull=True, tradereceipt__isnull=True)
        .prefetch_related("teams")
        .order_by("id")
    ):
        key = (trade.date, frozenset(team.id for team in trade.teams.all()))
        orphans[key].append(trade)
    return orphans


def persist_archive_trades():
    """Attach each unlinked cluster to a trade, creating one with a UUID if needed.

    Rows are read in the same order as the transaction log. A cluster goes
    back under an existing trade that lost its lines (same date, same
    clubs) before a new trade is made. A second run leaves existing trades
    where they are.
    """
    from npl.models import Trade, Transaction

    rows = list(
        Transaction.objects.select_related("transaction_type", "team", "acquiring_team").order_by(
            "-date", "-id"
        )
    )
    already_linked = sum(1 for row in rows if is_trade_row(row) and getattr(row, "trade_id", None))
    orphans = _orphan_trades()
    created = 0
    reattached = 0
    linked = 0
    undated = 0
    for group in archive_trade_groups(rows):
        if not group[0].date:
            undated += len(group)
            continue
        team_ids = []
        for row in group:
            for team_id in (getattr(row, "team_id", None), getattr(row, "acquiring_team_id", None)):
                if team_id and team_id not in team_ids:
                    team_ids.append(team_id)
        waiting = orphans.get((group[0].date, frozenset(team_ids)))
        if waiting:
            trade = waiting.pop(0)
            reattached += 1
        else:
            trade = Trade(date=group[0].date)
            trade.save()
            if team_ids:
                trade.teams.add(*team_ids)
            created += 1
        Transaction.objects.filter(pk__in=[row.pk for row in group]).update(trade=trade)
        linked += len(group)
    return {
        "trades": created,
        "reattached": reattached,
        "receipts": linked,
        "undated": undated,
        "already_linked": already_linked,
    }


def receipts_for(rows):
    """Pieces grouped by the club that received them, clubs in name order."""
    buckets = []
    index = {}
    for row in rows:
        team = getattr(row, "acquiring_team", None)
        label = _label(team, getattr(row, "raw_acquiring_team", None)) or "Unknown"
        if getattr(row, "acquiring_team_id", None):
            key = ("id", row.acquiring_team_id)
        else:
            key = ("raw", label.lower())
        if key not in index:
            index[key] = {
                "label": label,
                "code": (getattr(team, "abbreviation", None) or label) if team is not None else label,
                "team": team if getattr(team, "short_name", None) else None,
                "rows": [],
            }
            buckets.append(index[key])
        index[key]["rows"].append(row)
    buckets.sort(key=lambda bucket: bucket["label"].lower())
    return buckets


def trade_card_prefetches():
    """Load every piece of a trade so the card can say what each club received."""
    from django.db.models import Prefetch

    from npl.models import Transaction

    receipt_rows = (
        Transaction.objects.select_related("player", "team", "acquiring_team", "transaction_type")
        .defer("player__stats", "player__scoresheet_defense", "player__scoresheet_offense")
        .prefetch_related("edits", "source_assets__draft_pick__original_team")
    )
    return [
        "edits",
        "trade__teams",
        Prefetch("trade__receipts", queryset=receipt_rows),
    ]


def _display_rows(rows):
    """Use every receipt on the trade when those rows were already loaded."""
    if not rows or not getattr(rows[0], "trade_id", None):
        return rows
    trade = getattr(rows[0], "trade", None)
    cache = getattr(trade, "_prefetched_objects_cache", None) or {}
    if "receipts" not in cache:
        return rows
    fetched = list(trade.receipts.all())
    return fetched or rows


def _cash_text(row):
    amount = getattr(row, "cash_considerations", None)
    if not amount:
        return ""
    return f"${amount:,.0f}"


def _card_notes(rows):
    """Keep only the notes that belong to one piece.

    Sheet and site trades copy the same summary ("X send A and B to Y for C")
    onto every piece. The card already shows who received what, so a note on
    more than one piece is not shown; nor is a note that only repeats the
    piece's cash amount. Each row gets ``card_note``: its own note, or "".
    Returns the shared notes that were left out.
    """
    counts = defaultdict(int)
    for row in rows:
        note = (getattr(row, "notes", None) or "").strip()
        if note:
            counts[note] += 1
    shared = []
    for row in rows:
        note = (getattr(row, "notes", None) or "").strip()
        if note and counts[note] > 1:
            if note not in shared:
                shared.append(note)
            row.card_note = ""
        elif note and note == _cash_text(row):
            row.card_note = ""
        else:
            row.card_note = note
    return shared


def _trade_block(rows, clubs=None):
    from npl.transactions.trade_pieces import ClubCodes, pieces_for

    clubs = clubs or ClubCodes()
    shown = _display_rows(rows)
    trade = rows[0].trade if getattr(rows[0], "trade_id", None) else None
    receipts = receipts_for(shown)
    sides = set()
    for row in shown:
        for team_id, team, raw in (
            (getattr(row, "team_id", None), getattr(row, "team", None), getattr(row, "raw_team", None)),
            (
                getattr(row, "acquiring_team_id", None),
                getattr(row, "acquiring_team", None),
                getattr(row, "raw_acquiring_team", None),
            ),
        ):
            label = _label(team, raw)
            if team_id or label:
                sides.add(("id", team_id) if team_id else ("raw", label.lower()))
    block = {
        "kind": "trade",
        "trade": trade,
        "date": trade.date if trade is not None and trade.date else rows[0].date,
        "parties": parties_for(shown, trade),
        "rows": shown,
        "receipts": receipts,
        # With two clubs, "from X" on every piece only names the other side.
        "show_from": len(sides) > 2,
        "omitted_notes": _card_notes(shown),
    }
    for bucket in receipts:
        if bucket["team"] is None:
            bucket["code"] = clubs.code(label=bucket["label"])
        bucket["pieces"] = pieces_for(bucket["rows"], clubs, block["date"])
        for piece in bucket["pieces"]:
            if piece["used_note"]:
                piece["row"].card_note = ""
    return block


def group_log(rows):
    """Blocks in the same order as ``rows``.

    A block is either ``{"kind": "rows", "rows": [...]}`` or a trade block
    with the parent trade, the date, the clubs, and the receipt rows.
    """
    rows = list(rows)
    by_trade = defaultdict(list)
    for row in rows:
        if getattr(row, "trade_id", None):
            by_trade[row.trade_id].append(row)

    from npl.transactions.trade_pieces import ClubCodes

    clubs = ClubCodes()
    used = set()
    blocks = []
    for index, row in enumerate(rows):
        if row.id in used:
            continue
        if getattr(row, "trade_id", None):
            members = by_trade[row.trade_id]
            for member in members:
                used.add(member.id)
            blocks.append(_trade_block(members, clubs))
            continue
        if is_trade_row(row):
            blocks.append(_trade_block(_take_unlinked_cluster(rows, index, used), clubs))
            continue
        used.add(row.id)
        blocks.append({"kind": "rows", "rows": [row]})

    merged = []
    for block in blocks:
        if block["kind"] == "rows" and merged and merged[-1]["kind"] == "rows":
            merged[-1]["rows"].extend(block["rows"])
        else:
            merged.append(block)
    return merged


def receives_for_proposal(proposal):
    """Pieces grouped by the club that receives them."""
    buckets = []
    index = {}
    for asset in attach_carried_salary(proposal):
        club = asset.to_team
        key = club.pk if club is not None else 0
        if key not in index:
            index[key] = {"club": club, "pieces": []}
            buckets.append(index[key])
        index[key]["pieces"].append(asset)
    buckets.sort(
        key=lambda bucket: "" if bucket["club"] is None else (bucket["club"].short_name or "").lower()
    )
    return buckets


def _club_id(value):
    if value is None or value == "":
        return None
    if hasattr(value, "pk"):
        return value.pk
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def attach_carried_salary(proposal, assets=None):
    """Put ``carried`` on each piece: the years another club keeps paying.

    A traded player's coverage is stored by year, with each payer as a club
    id. The receiving club paying his whole salary is the default, so only a
    year where some other club pays dollars is listed. Each line names the
    club, the dollars, and the year's salary.
    """
    from npl import models

    assets = list(proposal.assets.all() if assets is None else assets)
    wanted = set()
    for asset in assets:
        terms = asset.contract_terms if isinstance(asset.contract_terms, dict) else {}
        for row in terms.get("coverage") or []:
            for payer in row.get("payers") or []:
                club_id = _club_id(payer.get("team"))
                if club_id is not None:
                    wanted.add(club_id)
    clubs = models.Team.objects.in_bulk(wanted) if wanted else {}
    for asset in assets:
        terms = asset.contract_terms if isinstance(asset.contract_terms, dict) else {}
        receiver = asset.to_team_id
        carried = []
        for row in sorted(terms.get("coverage") or [], key=lambda row: str(row.get("year") or "")):
            others = []
            for payer in row.get("payers") or []:
                club_id = _club_id(payer.get("team"))
                try:
                    dollars = int(payer.get("amount") or 0)
                except (TypeError, ValueError):
                    dollars = 0
                if club_id is None or club_id == receiver or not dollars:
                    continue
                others.append({"club": clubs.get(club_id), "name": payer.get("name") or "", "amount": dollars})
            if others:
                try:
                    salary = int(row.get("salary") or 0)
                except (TypeError, ValueError):
                    salary = 0
                carried.append({"year": row.get("year"), "payers": others, "salary": salary})
        asset.carried = carried
    return assets


def league_year_of(when, seasons=None):
    """The league year a date falls in: a Season's year_start..year_end, else Nov 1 turnover."""
    if when is None:
        return None
    for season in seasons or ():
        if season.year_start and season.year_end and season.year_start <= when <= season.year_end:
            return int(season.year)
    return when.year + 1 if when.month >= 11 else when.year


def trades_by_year(blocks):
    """Trade blocks in groups of one league year, newest first, order kept."""
    from npl.models import Season

    seasons = list(Season.objects.exclude(year_start=None).exclude(year_end=None))
    groups = []
    for block in blocks:
        if block.get("kind") != "trade":
            continue
        year = league_year_of(block.get("date"), seasons)
        if not groups or groups[-1]["year"] != year:
            groups.append({"year": year, "blocks": []})
        groups[-1]["blocks"].append(block)
    for group in groups:
        group["sides"] = max((len(block["receipts"]) for block in group["blocks"]), default=2)
        group["sides"] = max(group["sides"], 2)
        group["side_numbers"] = list(range(1, group["sides"] + 1))
        for block in group["blocks"]:
            block["pad"] = group["sides"] - len(block["receipts"])
    return groups
