"""Checks for every defined transaction type, and for the league sheet.

The saved snapshot is the 2025 and 2026 transaction tabs. The table also
shows the years ``reload_sheets`` reads, which follow the league year.
Earlier seasons are not on that sheet. ``director_audit`` files each type,
posts a ledger row, and rolls the whole run back so a director can read
the result without changing a roster.
"""

import datetime
import json
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from npl import models
from npl.management.commands.initial_load_transactions import default_archive_years, parse_transaction_row
from npl.transactions.catalog import (
    ASSET_LABELS,
    AUTO_POST,
    CATEGORIES,
    KINDS,
    SIGNING_CODES,
    SHEET_ALIASES,
    normalize_sheet_type,
    sheet_asset_qualifier,
    sheet_asset_type,
)
from npl.transactions.service import agree, create_proposal, execute_proposal

CORPUS_PATH = Path(__file__).resolve().parents[2] / "data" / "fixtures" / "transaction_sheet_corpus.json"
EASTERN = ZoneInfo("America/New_York")
CITATION = "https://npl.example/audit"

ROSTER_FIELDS = (
    "roster_40man",
    "roster_7dayIL",
    "roster_56dayIL",
    "roster_eosIL",
    "roster_restricted",
    "roster_tripleA",
    "roster_tripleA_option",
    "roster_outrighted",
    "roster_foreign",
    "roster_retired",
    "roster_nonroster",
    "roster_doubleA",
    "roster_singleA",
)

IL_OPEN = {"il_7": "7", "il_56": "56", "il_eos": "eos", "il_covid": "covid"}

# How to put a club and a player in a state where this type is legal.
# Phase follows the published rules: IL and options are regular season,
# nontenders are offseason.
SETUP = {
    "il_7": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}},
    "il_56": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}, "fill_40": True},
    "il_eos": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}, "notes": CITATION},
    "il_covid": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}},
    "il_move": {
        "phase": models.Season.REGULAR,
        "home": "club",
        "roster": {"roster_40man": True, "roster_7dayIL": True},
        "fill_40": True,
        "pre_il": True,
        "il_destination": "56-day",
    },
    "il_activate": {
        "phase": models.Season.REGULAR,
        "home": "club",
        "roster": {"roster_40man": True, "roster_7dayIL": True},
        "pre_il": True,
    },
    "in_limbo": {"phase": models.Season.REGULAR, "home": "club", "limbo_reason": "pending_trade"},
    "option_minors": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}},
    "recall_option": {
        "phase": models.Season.REGULAR,
        "home": "club",
        "roster": {"roster_40man": True, "roster_tripleA_option": True},
    },
    "purchase_contract": {
        "phase": models.Season.REGULAR,
        "home": "club",
        "roster": {"roster_tripleA": True},
        "contract": True,
    },
    "release": {"phase": models.Season.REGULAR, "home": "club"},
    "non_tender": {"phase": models.Season.OFFSEASON, "home": "club", "roster": {"roster_40man": True}},
    "restricted_place": {"phase": models.Season.REGULAR, "home": "club", "rl_type": "PED"},
    "restricted_activate": {
        "phase": models.Season.REGULAR,
        "home": "club",
        "roster": {"roster_restricted": True},
        "pre_rl": True,
    },
    "foreign_place": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}, "notes": CITATION},
    "foreign_reinstate": {
        "phase": models.Season.REGULAR,
        "home": "club",
        "roster": {"roster_40man": True, "roster_foreign": True},
    },
    "retirement": {"phase": models.Season.REGULAR, "home": "club"},
    "death": {"phase": models.Season.REGULAR, "home": "club"},
    "mlb_signing": {"phase": models.Season.OFFSEASON, "home": "free", "contract": True},
    "in_season_fa": {"phase": models.Season.REGULAR, "home": "free", "contract": True},
    "minor_signing": {"phase": models.Season.OFFSEASON, "home": "free", "contract": True},
    "ifa_signing": {"phase": models.Season.OFFSEASON, "home": "free", "contract": True},
    "extension": {"phase": models.Season.OFFSEASON, "home": "club", "roster": {"roster_40man": True}, "contract": True},
    "exercise_option": {
        "phase": models.Season.OFFSEASON,
        "home": "club",
        "roster": {"roster_40man": True},
        "contract": True,
        "option_year": True,
    },
    "exercise_vesting_option": {
        "phase": models.Season.OFFSEASON,
        "home": "club",
        "roster": {"roster_40man": True},
        "contract": True,
    },
    "decline_option": {
        "phase": models.Season.OFFSEASON,
        "home": "club",
        "roster": {"roster_40man": True},
        "contract": True,
        "option_year": True,
    },
    "qualifying_offer": {"phase": models.Season.OFFSEASON, "home": "club", "roster": {"roster_40man": True}, "contract": True},
    "contract_amnesty": {"phase": models.Season.OFFSEASON, "home": "club", "roster": {"roster_40man": True}},
    "waiver_request_outright": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}},
    "waiver_request_trade": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}},
    "waiver_cleared_outright": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}},
    "waiver_claimed": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_40man": True}},
    "waiver_request_rule5": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_tripleA": True}},
    "waiver_returned_rule5": {"phase": models.Season.REGULAR, "home": "club", "roster": {"roster_tripleA": True}},
    "rule5_draft": {"phase": models.Season.OFFSEASON, "home": "free"},
    "rule4_draft": {"phase": models.Season.OFFSEASON, "home": "free", "contract": True},
    "auction_result": {"phase": models.Season.REGULAR, "home": "free", "contract": True},
    "trade": {"phase": models.Season.REGULAR, "trade": True},
}

WAIVER_TYPES = {
    "waiver_request_outright": models.Waiver.OUTRIGHT,
    "waiver_request_trade": models.Waiver.TRADE,
    "waiver_request_rule5": models.Waiver.RULE5,
}


# After posting, these kinds put the player on the filing club, or take
# him off it. Everything else leaves him on the club he was on.
JOINS_CLUB = frozenset({
    "mlb_signing",
    "in_season_fa",
    "minor_signing",
    "ifa_signing",
    "auction_result",
    "rule5_draft",
    "rule4_draft",
})
LEAVES_CLUB = frozenset({"death"})


class AuditFailure(Exception):
    pass


def load_corpus():
    with CORPUS_PATH.open() as handle:
        return json.load(handle)


def _check(name, group, passed, detail, code=""):
    return {"name": name, "group": group, "code": code, "passed": passed, "detail": detail}


def sheet_years(corpus):
    """Years to show: the saved snapshot, plus the years a reload reads now.

    A year reload reads that is not in the snapshot is still a column. Its
    cells stay blank instead of pretending the sheet had zero rows.
    """
    recognized = (corpus.get("source") or {}).get("recognized_rows") or {}
    snapshot = {str(year) for year in recognized}
    shown = set(snapshot)
    shown.update(str(year) for year in default_archive_years())
    years = sorted(shown, key=int)
    return years, snapshot


def _year_cells(counts, years, snapshot):
    counts = counts or {}
    cells = []
    for year in years:
        if year in snapshot:
            cells.append({"year": year, "count": int(counts.get(year) or 0), "known": True})
        else:
            cells.append({"year": year, "count": None, "known": False})
    return cells


def _join(items, conjunction="and"):
    items = [str(item) for item in items]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} {conjunction} {items[1]}"
    return ", ".join(items[:-1]) + f", {conjunction} " + items[-1]


def _expect(condition, message):
    if not condition:
        raise AuditFailure(message)


def sheet_report():
    """Read-only checks against the frozen sheet corpus and the catalog."""
    corpus = load_corpus()
    checks = []
    problems = []
    labels = [kind["label"] for kind in KINDS.values()]
    if len(labels) != len(set(labels)):
        problems.append("Two types share a label.")
    if set(SETUP) != set(KINDS):
        missing = sorted(set(KINDS) - set(SETUP))
        extra = sorted(set(SETUP) - set(KINDS))
        if missing:
            problems.append("No filing setup for " + ", ".join(missing) + ".")
        if extra:
            problems.append("Filing setup names unknown types: " + ", ".join(extra) + ".")
    for kind in KINDS.values():
        if kind["category"] not in CATEGORIES:
            problems.append(f"{kind['label']} has an unknown category.")
    bad_aliases = [label for label, code in SHEET_ALIASES.items() if code not in KINDS]
    if bad_aliases:
        problems.append("Sheet aliases point at unknown types: " + ", ".join(sorted(bad_aliases)) + ".")
    checks.append(
        _check(
            "catalog",
            "catalog",
            not problems,
            " ".join(problems) if problems else f"The catalog defines {len(KINDS)} transaction types.",
        )
    )

    years, snapshot = sheet_years(corpus)
    snapshot_phrase = _join(sorted(snapshot, key=int))
    unmapped = corpus.get("unmapped_labels") or []
    checks.append(
        _check(
            "unmapped",
            "sheet",
            not unmapped,
            f"Every dated label on the {snapshot_phrase} tabs maps to a defined type."
            if not unmapped
            else "Unmapped sheet labels: " + ", ".join(unmapped) + ".",
        )
    )

    recognized = (corpus.get("source") or {}).get("recognized_rows") or {}
    counted = {year: 0 for year in snapshot}
    for row in corpus.get("labels") or []:
        for year in snapshot:
            counted[year] += int((row.get("counts") or {}).get(year) or 0)
    count_ok = all(counted[year] == int(recognized.get(year) or -1) for year in snapshot)
    count_detail = _join(f"{year} has {counted[year]}" for year in sorted(snapshot, key=int))
    checks.append(
        _check(
            "counts",
            "sheet",
            count_ok,
            f"{count_detail}."
            if count_ok
            else "The per-label counts do not add up to the tab totals.",
        )
    )

    label_rows = []
    for row in corpus.get("labels") or []:
        label = row["label"]
        code = normalize_sheet_type(label)
        example = row.get("example") or {}
        cells = example.get("cells") or []
        payload = parse_transaction_row(cells) if len(cells) >= 6 else None
        problems = []
        if code != row.get("code") or code not in KINDS:
            problems.append(f"{label!r} does not map to {row.get('code')}.")
        if payload is None:
            problems.append("The sample row did not parse.")
        elif payload["raw_transaction_type"].strip() != cells[5].strip():
            problems.append("The sample row changed the type text.")
        detail = _example_text(cells) if not problems else " ".join(problems)
        passed = not problems
        checks.append(_check(f"sheet:{label}", "sheet", passed, detail, code or ""))
        label_rows.append(
            {
                "label": label,
                "code": row.get("code") or "",
                "type_label": KINDS.get(row.get("code") or "", {}).get("label", ""),
                "count_2025": int(row["counts"].get("2025") or 0),
                "count_2026": int(row["counts"].get("2026") or 0),
                "year_counts": _year_cells(row.get("counts"), years, snapshot),
                "example": _example_text(cells),
                "passed": passed,
                "detail": detail,
            }
        )

    piece_rows = []
    for row in corpus.get("pieces") or []:
        label = row["label"]
        problems = []
        if sheet_asset_type(label) != row.get("asset_type"):
            problems.append(f"{label!r} is not classified as {row.get('asset_type')}.")
        if sheet_asset_qualifier(label) != row.get("qualifier"):
            problems.append(f"{label!r} qualifier does not match the sheet.")
        checks.append(
            _check(
                f"piece-label:{label}",
                "sheet",
                not problems,
                " ".join(problems) if problems else f"{label} is a {ASSET_LABELS.get(row.get('asset_type'), row.get('asset_type'))}.",
                "",
            )
        )
        piece_rows.append(
            {
                "label": label,
                "asset_type": row.get("asset_type") or "",
                "asset_label": ASSET_LABELS.get(row.get("asset_type") or "", row.get("asset_type") or ""),
                "qualifier": row.get("qualifier") or "",
                "count_2025": int(row["counts"].get("2025") or 0),
                "count_2026": int(row["counts"].get("2026") or 0),
                "year_counts": _year_cells(row.get("counts"), years, snapshot),
                "example": _example_text((row.get("example") or {}).get("cells") or []),
                "cells": (row.get("example") or {}).get("cells") or [],
                "passed": not problems,
                "detail": " ".join(problems),
            }
        )

    return {
        "corpus": corpus,
        "checks": checks,
        "labels": label_rows,
        "pieces": piece_rows,
        "years": years,
        "snapshot": sorted(snapshot, key=int),
    }


def _example_text(cells):
    if len(cells) < 8:
        return ""
    bits = [cells[0], cells[1], cells[2], cells[5]]
    if cells[6].strip():
        bits.append("to " + cells[6].strip())
    if cells[7].strip():
        bits.append(cells[7].strip().replace("\n", " "))
    return ", ".join(bit for bit in bits if bit)


def director_audit(actor):
    """Run every check. Database writes in this call are rolled back."""
    with transaction.atomic():
        try:
            sheet = sheet_report()
            filings = _filing_checks(actor, sheet["pieces"])
            return _combine(sheet, filings)
        finally:
            transaction.set_rollback(True)


def _combine(sheet, filings):
    by_name = {item["name"]: item for item in filings}
    label_problems = {}
    for row in sheet["labels"]:
        if not row["passed"]:
            label_problems.setdefault(row["code"], []).append(f"{row['label']}: {row['detail']}")

    years = sheet["years"]
    snapshot = sheet["snapshot"]
    counts = {}
    names = {}
    for row in sheet["labels"]:
        bucket = counts.setdefault(row["code"], {})
        for cell in row["year_counts"]:
            if cell["known"]:
                bucket[cell["year"]] = bucket.get(cell["year"], 0) + cell["count"]
        names.setdefault(row["code"], []).append(row["label"])

    absent = f"Not in the {_join(snapshot, 'or')} transaction logs"
    kinds = []
    for code, kind in KINDS.items():
        filing = by_name.get(f"filing:{code}")
        passed = bool(filing and filing["passed"]) and code not in label_problems
        detail = filing["detail"] if filing else "No filing check."
        if code in label_problems:
            detail = detail + " " + " ".join(label_problems[code])
        sheet_names = names.get(code) or []
        tally = counts.get(code) or {}
        kinds.append(
            {
                "code": code,
                "label": kind["label"],
                "category": kind["category"].replace("_", " ").title(),
                "filer": "Club" if kind["manager_can_initiate"] else "Directors",
                "count_2025": tally.get("2025", 0),
                "count_2026": tally.get("2026", 0),
                "year_counts": _year_cells(tally, years, set(snapshot)),
                "sheet_names": ", ".join(sheet_names) if sheet_names else absent,
                "passed": passed,
                "detail": detail,
            }
        )

    pieces = []
    for row in sheet["pieces"]:
        filing = by_name.get(f"piece:{row['label']}")
        passed = row["passed"] and bool(filing and filing["passed"])
        detail = filing["detail"] if filing else row["detail"]
        if not row["passed"]:
            detail = (row["detail"] + " " + detail).strip()
        pieces.append({**row, "passed": passed, "detail": detail, "cells": None})

    checks = list(sheet["checks"]) + list(filings)
    failed = [item for item in checks if not item["passed"]]
    # Kind and piece rows repeat filing results. The summary counts each check once.
    recognized = (sheet["corpus"].get("source") or {}).get("recognized_rows") or {}
    known = [f"{int(recognized.get(year) or 0)} dated rows in {year}" for year in snapshot]
    missing = [year for year in years if year not in set(snapshot)]
    recognized_sentence = _join(known) + " mapped to a defined type."
    if len(missing) == 1:
        recognized_sentence += f" {missing[0]} is not in this snapshot."
    elif missing:
        recognized_sentence += f" {_join(missing)} are not in this snapshot."
    ran = timezone.now().astimezone(EASTERN)
    return {
        "audit_ran_at": ran.strftime("%B %-d, %Y, %-I:%M %p ET"),
        "audit_passed": len(checks) - len(failed),
        "audit_failed": len(failed),
        "audit_failures": failed,
        "audit_kinds": kinds,
        "audit_labels": sheet["labels"],
        "audit_pieces": pieces,
        "audit_years": years,
        "audit_tabs_phrase": _join(f"{year} Transactions" for year in years),
        "audit_snapshot_phrase": _join(snapshot),
        "audit_recognized_sentence": recognized_sentence,
        "audit_recognized_2025": int(recognized.get("2025") or 0),
        "audit_recognized_2026": int(recognized.get("2026") or 0),
        "checks": checks,
    }


def _filing_checks(actor, pieces):
    if not getattr(actor, "is_staff", False):
        return [_check("filing", "filing", False, "The audit has to be run by a director.")]

    token = uuid.uuid4().hex[:12]
    user_model = get_user_model()
    other_user = user_model.objects.create_user(email=f"audit-{token}@example.com", password="secret")
    other_owner = models.Owner.objects.create(name="Audit Counterparty", user=other_user)
    team = models.Team.objects.create(full_name="Audit Club", short_name=f"Audit{token[:6]}", abbreviation="AUD")
    other_team = models.Team.objects.create(full_name="Audit Other", short_name=f"Other{token[:6]}", abbreviation="AOT")
    other_team.owners.add(other_owner)
    player = models.Player.objects.create(
        mlb_id=f"npl-audit-{token}",
        name="Audit Player",
        first_name="Audit",
        last_name="Player",
        team=team,
        options=2,
    )
    season = models.Season.objects.create(year=2099, phase=models.Season.REGULAR, is_current=True)
    ctx = {
        "actor": actor,
        "team": team,
        "other_team": other_team,
        "other_user": other_user,
        "player": player,
        "season": season,
    }

    checks = []
    for code in KINDS:
        checks.append(_in_savepoint(f"filing:{code}", "filing", code, lambda code=code: _file_kind(ctx, code)))
    for piece in pieces:
        label = piece["label"]
        checks.append(
            _in_savepoint(
                f"piece:{label}",
                "piece",
                "",
                lambda piece=piece: _file_piece(ctx, piece),
            )
        )
    return checks


def _in_savepoint(name, group, code, run):
    sid = transaction.savepoint()
    try:
        detail = run()
        return _check(name, group, True, detail, code)
    except AuditFailure as exc:
        return _check(name, group, False, str(exc), code)
    except Exception as exc:
        return _check(name, group, False, f"{exc.__class__.__name__}: {exc}", code)
    finally:
        transaction.savepoint_rollback(sid)


def _file_kind(ctx, code):
    spec = SETUP.get(code)
    _expect(spec is not None, f"No filing setup for {code}.")
    kind = KINDS[code]
    player = ctx["player"]
    team = ctx["team"]
    season = ctx["season"]
    player.refresh_from_db()
    season.refresh_from_db()
    season.phase = spec["phase"]
    season.save(update_fields=["phase", "last_modified"])
    league = models.LeagueSettings.load()
    league.mlb_signings_open = code in SIGNING_CODES
    league.save(update_fields=["mlb_signings_open", "last_modified"])
    if code == "qualifying_offer":
        # The audit is rolled back, so a stand-in figure is never kept.
        models.QualifyingOfferAmount.objects.get_or_create(
            season=models.LeagueSettings.year(), defaults={"amount": 1}
        )

    home = spec.get("home", "club")
    if spec.get("trade"):
        _reset_player(player, team, {})
    elif home == "free":
        _reset_player(player, None, spec.get("roster") or {})
    else:
        _reset_player(player, team, spec.get("roster") or {})
    if spec.get("fill_40"):
        _fill_40(team)
    if spec.get("pre_il"):
        models.InjuredListStint.objects.create(
            player=player,
            team=team,
            length="7",
            placed_on=timezone.localdate(),
            active_stint=True,
        )
    if spec.get("pre_rl"):
        models.RestrictedListStint.objects.create(
            player=player,
            team=team,
            rl_type="PED",
            placed_on=timezone.localdate(),
            active_stint=True,
        )
    if spec.get("option_year"):
        deal = models.Contract.objects.create(
            player=player, team=team, total_years=1, total_amount=4_000_000
        )
        models.ContractYear.objects.create(
            contract=deal,
            year=models.LeagueSettings.year(),
            amount=4_000_000,
            salary_class="club_option",
        )

    expected_team_id = player.team_id
    terms = {"years": 1, "total": 720000} if spec.get("contract") or kind["requires_contract"] else None
    if spec.get("il_destination"):
        terms = dict(terms or {})
        terms["il_destination"] = spec["il_destination"]
    if spec.get("trade"):
        assets = [
            {
                "asset_type": "cash",
                "amount": 500000,
                "raw_label": "Cash Reserves",
                "from_team": team,
                "to_team": ctx["other_team"],
            }
        ]
    else:
        assets = [{"asset_type": "player", "player": player}]

    proposal = create_proposal(
        user=ctx["actor"],
        team=team,
        code=code,
        assets=assets,
        counterparty_team=ctx["other_team"] if spec.get("trade") else None,
        notes=spec.get("notes") or "",
        contract_terms=terms,
        rl_type=spec.get("rl_type") or "",
        limbo_reason=spec.get("limbo_reason") or "",
    )
    opened = proposal.get_status_display()
    if spec.get("trade"):
        _expect(proposal.status == models.TransactionProposal.AWAITING, "A trade did not wait for the other club.")
        agree(ctx["other_user"], proposal)
    elif proposal.status == models.TransactionProposal.EXECUTED:
        _expect(code in AUTO_POST, f"Opened as {opened}.")
    else:
        _expect(proposal.status == models.TransactionProposal.PROPOSED, f"Opened as {opened}.")
    if kind["requires_contract"]:
        _expect(bool(proposal.contract_terms), "Contract terms were not stored.")

    if proposal.status != models.TransactionProposal.EXECUTED:
        execute_proposal(ctx["actor"], proposal)
    proposal.refresh_from_db()
    player.refresh_from_db()
    _expect(proposal.status == models.TransactionProposal.EXECUTED, "The filing did not post.")
    if code == "contract_amnesty":
        _expect(player.team_id is None, "An amnesty left the player on the club.")
        _expect(
            not models.ContractYear.objects.filter(
                contract__player=player, year__gte=models.LeagueSettings.year()
            ).exists(),
            "An amnesty left this year's contract in place.",
        )
    elif code in JOINS_CLUB:
        _expect(player.team_id == team.id, "Posting did not put him on the club.")
    elif code in LEAVES_CLUB:
        _expect(player.team_id is None, "Posting left him on the club.")
    elif code not in ("purchase_contract", "non_tender", "release", "decline_option"):
        _expect(player.team_id == expected_team_id, "The player was moved to another club.")
    ledger = models.Transaction.objects.get(proposal=proposal)
    _expect(ledger.transaction_type_id and ledger.transaction_type.code == code, "The ledger type code does not match.")
    _expect(
        ledger.raw_transaction_type == kind["label"],
        f"The ledger label is {ledger.raw_transaction_type!r}. The catalog name is {kind['label']!r}.",
    )
    _side_effects(proposal, player, code)

    sentence = f"Opened as {opened}. Posted to the ledger as \"{kind['label']}\"."
    if spec.get("trade"):
        sentence += " The other club agreed before it posted."
    roster_note = {
        "purchase_contract": " He is on the 40-man.",
        "non_tender": " He is off the club.",
        "release": " He is off the club.",
        "decline_option": " He is off the club.",
        "contract_amnesty": " He is off the club and his contract is voided.",
        "option_minors": " He is on optional assignment at Triple-A.",
        "recall_option": " He is back on the active roster.",
        "il_7": " He is on the 7-day IL.",
        "il_56": " He is on the 56-day IL.",
        "il_eos": " He is on the end-of-season IL and off the 40-man.",
        "il_move": " He is on the 56-day IL.",
        "il_activate": " He is back on the active roster.",
        "restricted_place": " He is on the restricted list.",
        "restricted_activate": " He is off the restricted list and back on the 40-man.",
        "foreign_place": " He is on the foreign list and off the 40-man.",
        "foreign_reinstate": " He is off the foreign list and back on the 40-man.",
        "retirement": " He is in the retired section and off the 40-man.",
        "death": " He is off the club.",
        "mlb_signing": " He is on the club's 40-man with his contract.",
        "in_season_fa": " He is on the club's 40-man with his contract.",
        "auction_result": " He is on the club's 40-man with his contract.",
        "minor_signing": " He is on the club's non-roster list with his contract.",
        "ifa_signing": " He is on the club's Single-A roster; the bonus came out of the IFA pool.",
        "extension": " His contract was rewritten.",
        "rule5_draft": " He is on the selecting club's 40-man.",
        "rule4_draft": " He is on the club's Single-A roster.",
    }.get(code, " No roster row was changed.")
    sentence += roster_note
    extra = _side_effect_sentence(code)
    if extra:
        sentence += " " + extra
    return sentence


def _side_effects(proposal, player, code):
    if code in IL_OPEN:
        stint = proposal.il_stints.get()
        _expect(stint.length == IL_OPEN[code], "The injured-list stint has the wrong length.")
        if code == "il_7":
            _expect(player.roster_7dayIL, "The 7-day IL flag was not set.")
            _expect(player.roster_40man, "The 7-day IL took him off the 40-man.")
        elif code == "il_56":
            _expect(player.roster_56dayIL, "The 56-day IL flag was not set.")
            _expect(player.roster_40man, "The 56-day IL took him off the 40-man.")
        elif code == "il_eos":
            _expect(player.roster_eosIL, "The end-of-season IL flag was not set.")
            _expect(not player.roster_40man, "The end-of-season IL left him on the 40-man.")
    elif code == "il_activate":
        stint = player.il_stints.get()
        _expect(not stint.active_stint, "The injured-list stint stayed open.")
        _expect(not player.roster_7dayIL, "Activation left the 7-day IL flag on.")
        _expect(not player.roster_56dayIL, "Activation left the 56-day IL flag on.")
        _expect(not player.roster_eosIL, "Activation left the end-of-season IL flag on.")
        _expect(player.roster_40man, "Activation took him off the 40-man.")
    elif code == "il_move":
        _expect(not proposal.il_stints.exists(), "Moving a player between lists opened a new stint.")
        stint = player.il_stints.get()
        _expect(stint.length == "56", "The open stint was not moved to the 56-day IL.")
        _expect(stint.active_stint, "The open stint was closed.")
        _expect(player.roster_56dayIL, "The 56-day IL flag was not set.")
        _expect(not player.roster_7dayIL, "The 7-day IL flag was left on.")
        _expect(player.roster_40man, "The move took him off the 40-man.")
    elif code == "in_limbo":
        span = proposal.limbo.deadline - proposal.limbo.placed_on
        _expect(span == datetime.timedelta(days=7), "In limbo did not get a seven-day deadline.")
        _expect(proposal.limbo.reason == "pending_trade", "The limbo reason was not stored.")
    elif code == "restricted_place":
        from npl.transactions.catalog import rl_rules

        stint = proposal.restricted_stints.get()
        rules = rl_rules("PED")
        _expect(stint.rl_type == "PED", "The restricted-list type was not PED.")
        _expect(stint.counts_against_40 == rules["counts_against_40"], "PED roster flags were not applied.")
        _expect(stint.accrues_salary == rules["accrues_salary"], "PED salary flags were not applied.")
        _expect(player.roster_restricted, "The restricted-list flag was not set.")
    elif code == "restricted_activate":
        stint = player.restricted_stints.get()
        _expect(not stint.active_stint, "The restricted-list stint stayed open.")
        _expect(not player.roster_restricted, "Activation left the restricted-list flag on.")
        _expect(player.roster_40man, "Activation did not return him to the 40-man.")
    elif code == "foreign_place":
        _expect(player.roster_foreign, "The foreign-list flag was not set.")
        _expect(not player.roster_40man, "The foreign list left him on the 40-man.")
    elif code == "foreign_reinstate":
        _expect(not player.roster_foreign, "Reinstatement left the foreign-list flag on.")
        _expect(player.roster_40man, "Reinstatement did not return him to the 40-man.")
    elif code == "retirement":
        _expect(player.roster_retired, "The retired flag was not set.")
        _expect(not player.roster_40man, "Retirement left him on the 40-man.")
    elif code in ("mlb_signing", "in_season_fa", "auction_result", "minor_signing"):
        _expect(
            models.ContractYear.objects.filter(contract__player=player, contract__team=proposal.originating_team).exists(),
            "The signing did not write a contract.",
        )
        if code == "minor_signing":
            _expect(player.roster_nonroster and not player.roster_40man, "The minor-league signing is not non-roster.")
        else:
            _expect(player.roster_40man, "The signing did not put him on the 40-man.")
    elif code in ("ifa_signing", "rule4_draft"):
        _expect(player.roster_singleA and not player.roster_40man, "He did not join Single-A.")
    elif code == "rule5_draft":
        _expect(player.roster_40man, "The Rule 5 selection is not on the 40-man.")
    elif code in WAIVER_TYPES:
        waiver = proposal.waiver
        _expect(waiver.waiver_type == WAIVER_TYPES[code], "The waiver type was wrong.")
        _expect(waiver.status == models.Waiver.OPEN, "The waiver was not opened.")
        _expect(waiver.player_id == player.mlb_id, "The waiver is for a different player.")
    elif code == "purchase_contract":
        _expect(player.roster_40man, "The purchase did not put him on the 40-man.")
        _expect(not player.roster_tripleA, "The purchase left him in Triple-A.")
    elif code == "decline_option":
        year = models.ContractYear.objects.get(contract__player=player)
        _expect(year.declined, "The option year was not marked declined.")
        _expect(year.amount == 4_000_000, "The option salary was changed.")
        _expect(year.salary_class == "club_option", "The option class was changed.")
        _expect(player.team_id is None, "The decline left him on the club.")
        _expect(not player.roster_40man, "The decline left him on the 40-man.")
        _expect(not player.roster_foreign, "The decline left him on the foreign list.")
    elif code == "exercise_option":
        year = models.ContractYear.objects.get(contract__player=player)
        _expect(year.salary_class == "guaranteed", "The option year was not locked as salary.")
        _expect(year.amount == 4_000_000, "The option salary was changed.")
        _expect(not year.declined, "Exercising marked the year declined.")
        _expect(player.team_id is not None, "Exercising took him off the club.")
        _expect(player.roster_40man, "Exercising took him off the 40-man.")
    elif code == "non_tender":
        _expect(player.team_id is None, "The non-tender did not release him from the club.")
        _expect(not player.roster_40man, "The non-tender left him on the 40-man.")
    elif code == "release":
        _expect(player.team_id is None, "The release did not take him off the club.")
        _expect(not player.roster_40man, "The release left him on the 40-man.")
    elif code == "option_minors":
        _expect(player.roster_tripleA_option, "The option did not send him to Triple-A.")
        _expect(player.roster_40man, "The option took him off the 40-man.")
    elif code == "recall_option":
        _expect(not player.roster_tripleA_option, "The recall left him on option.")
        _expect(player.roster_40man, "The recall took him off the 40-man.")


def _side_effect_sentence(code):
    if code in IL_OPEN:
        return "An injured-list stint was recorded."
    if code == "il_activate":
        return "The open injured-list stint was closed."
    if code == "in_limbo":
        return "The deadline is seven days."
    if code == "restricted_place":
        return "A PED stint was recorded."
    if code == "restricted_activate":
        return "The open restricted-list stint was closed."
    if code in WAIVER_TYPES:
        return "Waivers were opened on the player."
    if code == "decline_option":
        return "The option year was marked declined."
    if code == "exercise_option":
        return "The option year is locked as salary."
    return ""


def _file_piece(ctx, piece):
    ctx["season"].refresh_from_db()
    ctx["season"].phase = models.Season.REGULAR
    ctx["season"].save(update_fields=["phase", "last_modified"])
    cells = piece.get("cells") or []
    payload = parse_transaction_row(cells) if len(cells) >= 6 else None
    asset = {
        "raw_label": piece["label"],
        "from_team": ctx["team"],
        "to_team": ctx["other_team"],
    }
    amount = payload.get("cash_considerations") if payload else None
    if amount:
        asset["amount"] = amount
    proposal = create_proposal(
        user=ctx["actor"],
        team=ctx["team"],
        code="trade",
        counterparty_team=ctx["other_team"],
        assets=[asset],
    )
    stored = proposal.assets.get()
    _expect(stored.asset_type == piece["asset_type"], f"Stored as {stored.asset_type}, expected {piece['asset_type']}.")
    _expect(stored.qualifier == piece["qualifier"], "The draft-pick qualifier was wrong.")
    if amount:
        _expect(stored.amount == amount, "The dollar amount on the sheet was not stored.")
    label = ASSET_LABELS.get(piece["asset_type"], piece["asset_type"])
    sentence = f"A trade of \"{piece['label']}\" was stored as {label}."
    if piece["qualifier"] == "rule5":
        sentence += " It is a Rule 5 pick."
    elif piece["qualifier"] == "rule4":
        sentence += " It is a Rule 4 pick."
    if amount:
        sentence += f" The amount is ${amount:,}."
    return sentence


def _reset_player(player, team, roster):
    player.team = team
    player.options = 2
    for field in ROSTER_FIELDS:
        setattr(player, field, False)
    for field, value in (roster or {}).items():
        setattr(player, field, value)
    player.save()


def _fill_40(team):
    have = models.Player.objects.filter(team=team, roster_40man=True).count()
    for index in range(40 - have):
        models.Player.objects.create(
            mlb_id=f"npl-audit-roster-{team.id}-{index}",
            name=f"Roster {index}",
            first_name="Roster",
            last_name=str(index),
            team=team,
            roster_40man=True,
            options=2,
        )
