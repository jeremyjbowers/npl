"""Staff audit: why a club's money figures are what they are.

One set of checks feeds the STAFF AUDIT tab on a team page, the
league-wide audit page, and the ``staff_audit_club`` MCP tool. Nothing
here writes. Each row carries the admin address of the record behind it,
so staff can open and fix it there (the admin keeps a history), or an
agent can fix it with ``staff_update_object``.

The checks:

1. Cap math: the cap, less counted contract salary, less each payroll
   ledger line, equals cap space. The stored figures shown elsewhere on
   the site are compared with that.
2. Contracts: every contract year for the year that this club holds or
   that belongs to a player on this club, counted or not, and why.
3. Carried salary, both sides: a line that charges this club (+) should
   have an equal and opposite line (-) on the club that holds the
   contract, and that club should still count the contract.
4. Cash and IFA: each ledger change, against the balance the site shows.
5. Recent moves: posted filings, director edits and admin edits that
   touched the club's money.
6. Warnings: anything above that does not add up.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from datetime import timedelta

from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db.models import F, Q
from django.utils import timezone

from npl import models, payroll
from npl.transactions.clubs import team_for_label
from npl.transactions.league_moves import LEAGUE_KINDS
from npl.transactions.impact import (
    FORTY_LIMIT,
    RESERVE_LIMIT,
    counts_on_forty,
    counts_on_reserve,
)

RECENT_DAYS = 45
BOOKED_KINDS = {"trade", *LEAGUE_KINDS}

ERROR = "error"  # The figures do not add up, or a line has no other side.
CHECK = "check"  # Probably fine, but a person should look.

# Salary classes whose figure is a placeholder until the terms are settled.
UNSETTLED_CLASSES = {"pending_terms", "pending_fa", "recall_hold"}

MINOR_FLAGS = (
    ("roster_tripleA", "Triple-A"),
    ("roster_doubleA", "Double-A"),
    ("roster_singleA", "Single-A"),
    ("roster_nonroster", "non-roster"),
)


def admin_url(obj):
    """The admin change page for a record, where staff can fix it."""
    if obj is None:
        return ""
    if isinstance(obj, models.ContractYear):
        return f"/admin/npl/contract/{obj.contract_id}/change/" if obj.contract_id else ""
    meta = obj._meta
    return f"/admin/{meta.app_label}/{meta.model_name}/{obj.pk}/change/"


def _fold(text):
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub(r"\b(jr|sr|ii|iii|iv)\b\.?", " ", text)
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text).split())


def name_key(label):
    """'Edman, Tommy' and 'Tommy Edman' give the same key."""
    label = str(label or "").strip()
    if "," in label:
        last, first = label.split(",", 1)
        label = f"{first} {last}"
    return _fold(label)


def player_key(player):
    if player.first_name or player.last_name:
        return _fold(f"{player.first_name or ''} {player.last_name or ''}")
    return name_key(player.name)


def _club_name(team):
    if team is None:
        return "no club"
    return team.short_name or team.full_name or team.abbreviation or f"club {team.pk}"


_NAMED_CLUB = re.compile(r"(?:carried(?:\s+salary)?|paid)\s+by\s+(.+?)(?:\s*\(proposal #\d+\))?$", re.I)


def named_payer(entry):
    """The club a carried line says pays: 'Carried salary by Bosses' -> Bosses."""
    for text in (entry.detail, entry.label):
        match = _NAMED_CLUB.search(str(text or "").strip())
        if match:
            return match.group(1).strip().rstrip(".")
    return None


def _minor_reason(player):
    for flag, label in MINOR_FLAGS:
        if getattr(player, flag, False):
            return label
    return None


class LeagueBooks:
    """Year-wide lookups shared by every club's audit, loaded once."""

    def __init__(self, year):
        self.year = int(year)
        self.payroll_lines = list(
            models.ClubLedgerEntry.objects.filter(
                year=self.year, book=models.ClubLedgerEntry.PAYROLL
            )
            .select_related("team")
            .order_by("team_id", "row_order", "id")
        )
        self.carried_by_name = defaultdict(list)
        for entry in self.payroll_lines:
            if payroll.is_carried_salary_entry(entry):
                self.carried_by_name[name_key(entry.label)].append(entry)
        self._payers = {}
        self.counted = defaultdict(set)  # team_id -> name keys of counted contracts
        for cy in (
            payroll_counted_all(self.year)
            .select_related("contract__player")
            .only(
                "id",
                "contract__team_id",
                "contract__player__first_name",
                "contract__player__last_name",
                "contract__player__name",
            )
        ):
            self.counted[cy.contract.team_id].add(player_key(cy.contract.player))

        self.teams = {team.pk: team for team in models.Team.objects.all()}
        self.player_clubs = defaultdict(set)  # name key -> club ids he is on now
        for player in models.Player.objects.filter(team__isnull=False).only(
            "mlb_id", "team_id", "first_name", "last_name", "name"
        ):
            self.player_clubs[player_key(player)].add(player.team_id)

    def clubs_for(self, key):
        return self.player_clubs.get(key, set())

    def payer(self, label):
        """The live club a 'by X' name means, cached."""
        if label not in self._payers:
            self._payers[label] = team_for_label(label)
        return self._payers[label]


def payroll_counted_all(year):
    """Every counted contract year in the league for ``year`` (same rule as payroll)."""
    return (
        models.ContractYear.objects.filter(
            year=int(year), declined=False, contract__team__isnull=False
        )
        .filter(contract__player__team_id=F("contract__team_id"))
        .exclude(payroll.MINOR_ONLY)
    )


def _warn(warnings, level, section, text, url=""):
    warnings.append({"level": level, "section": section, "text": text, "admin_url": url})


def cap_math(team, year, books, warnings):
    lines = [entry for entry in books.payroll_lines if entry.team_id == team.id]
    counted = payroll.contract_salary(team, year)
    ledger_total = sum(entry.amount for entry in lines)
    total = counted + ledger_total
    cap = models.SalaryCap.amount_for(year)
    carried = sum(entry.amount for entry in lines if payroll.is_carried_salary_entry(entry))
    math = {
        "year": year,
        "salary_cap": cap,
        "contract_salary": counted,
        "payroll_lines": [
            {
                "id": entry.pk,
                "label": entry.label,
                "detail": entry.detail,
                "amount": entry.amount,
                "carried": payroll.is_carried_salary_entry(entry),
                "admin_url": admin_url(entry),
            }
            for entry in lines
        ],
        "ledger_total": ledger_total,
        "carried_salary": carried,
        "payroll": total,
        "cap_space": None if cap is None else cap - total,
    }
    if cap is None:
        _warn(warnings, ERROR, "cap", f"No salary cap is stored for {year}. Add one under Salary caps.", "/admin/npl/salarycap/")

    # The figures the rest of the site shows are stored on the club and its
    # season row. They should equal the calculation.
    if year == models.LeagueSettings.year():
        stored = models.Team.objects.filter(pk=team.pk).values(
            "mlb_payroll", "cap_space", "carried_salary", "contract_salary"
        ).first() or {}
        shown = {
            "mlb_payroll": ("Payroll", total),
            "cap_space": ("Cap space", math["cap_space"]),
            "carried_salary": ("Carried", carried),
            "contract_salary": ("Contract salary", counted),
        }
        math["stored"] = {}
        for field, (label, expected) in shown.items():
            value = stored.get(field)
            math["stored"][field] = value
            if expected is not None and value != expected:
                _warn(
                    warnings,
                    ERROR,
                    "cap",
                    f"{label} stored on the club is ${(value or 0):,} but works out to ${expected:,}. "
                    "Opening the team page recalculates it; if it stays wrong, the recalculation is broken.",
                    admin_url(team),
                )
    return math


def contract_rows(team, year, warnings):
    """Contract years for ``year`` this club holds or that belong to its players."""
    counted_ids = set(payroll.counted_contract_years(team, year).values_list("id", flat=True))
    years = (
        models.ContractYear.objects.filter(year=year)
        .filter(Q(contract__team=team) | Q(contract__player__team=team))
        .select_related("contract__team", "contract__player__team")
        .defer(
            "contract__player__stats",
            "contract__player__scoresheet_defense",
            "contract__player__scoresheet_offense",
        )
        .order_by("-amount", "contract__player__last_name")
    )
    rows = []
    seen = defaultdict(list)
    for cy in years:
        contract = cy.contract
        player = contract.player
        holder = contract.team
        counted = cy.id in counted_ids
        if counted:
            reason = "Counted"
        elif holder is None or holder.id != team.id:
            reason = f"Held by {_club_name(holder)}, not this club"
        elif player.team_id != team.id:
            reason = (
                f"Player is now on {_club_name(player.team)}"
                if player.team_id
                else "Player is no longer on a club"
            )
        elif cy.declined:
            reason = "Option declined"
        elif _minor_reason(player) and not player.roster_40man:
            reason = f"{_minor_reason(player).capitalize()}, off the 40-man"
        else:
            reason = "Not counted"
        row = {
            "id": cy.pk,
            "contract_id": contract.pk,
            "mlb_id": player.mlb_id,
            "player": player.name,
            "player_club": _club_name(player.team) if player.team_id else "",
            "holder": _club_name(holder),
            "amount": cy.amount,
            "salary_class": cy.salary_class,
            "salary_label": cy.get_salary_class_display(),
            "counted": counted,
            "reason": reason,
            "admin_url": admin_url(cy),
        }
        rows.append(row)
        if holder is not None and holder.id == team.id:
            seen[player.mlb_id].append(row)

        if holder is not None and holder.id == team.id and player.team_id != team.id:
            where = f"is on {_club_name(player.team)}" if player.team_id else "is not on a club"
            _warn(
                warnings,
                CHECK,
                "contracts",
                f"This club still holds {player.name}'s {year} contract (${cy.amount:,}), but he {where}. "
                "It is not counted here. If it should be carried, there should be a carried-salary line; "
                "if it should move with him, change the contract's club.",
                admin_url(cy),
            )
        if player.team_id == team.id and (holder is None or holder.id != team.id):
            _warn(
                warnings,
                ERROR,
                "contracts",
                f"{player.name} is on this club but his {year} contract (${cy.amount:,}) is held by "
                f"{_club_name(holder)}, so no club counts it.",
                admin_url(cy),
            )
        if counted and cy.salary_class in UNSETTLED_CLASSES:
            _warn(
                warnings,
                CHECK,
                "contracts",
                f"{player.name}'s {year} salary (${cy.amount:,}) is counted but marked "
                f"\"{cy.get_salary_class_display()}\".",
                admin_url(cy),
            )
    for mlb_id, held in seen.items():
        if len(held) > 1:
            total = sum(row["amount"] for row in held)
            _warn(
                warnings,
                ERROR,
                "contracts",
                f"{held[0]['player']} has {len(held)} {year} contract years on this club (${total:,} together). "
                "One is probably a duplicate.",
                held[0]["admin_url"],
            )
    return rows


def missing_contracts(team, year, warnings):
    """Players who count on the 40-man with no contract year here for ``year``."""
    have = set(
        models.ContractYear.objects.filter(year=year, contract__team=team).values_list(
            "contract__player_id", flat=True
        )
    )
    missing = []
    for player in (
        models.Player.objects.filter(team=team, roster_40man=True)
        .only("mlb_id", "name", "team_id", "roster_40man", "roster_eosIL", "roster_foreign")
        .order_by("last_name")
    ):
        if player.mlb_id in have or not counts_on_forty(player):
            continue
        missing.append({"mlb_id": player.mlb_id, "player": player.name, "admin_url": admin_url(player)})
        _warn(
            warnings,
            ERROR,
            "contracts",
            f"{player.name} is on the 40-man with no {year} salary on this club.",
            admin_url(player),
        )
    return missing


def carried_rows(team, year, books, warnings):
    """Each carried-salary line of this club, beside the other club's side."""
    rows = []
    for entry in books.payroll_lines:
        if entry.team_id != team.id or not payroll.is_carried_salary_entry(entry):
            continue
        key = name_key(entry.label)
        others = [
            other
            for other in books.carried_by_name.get(key, [])
            if other.team_id != team.id and other.amount == -entry.amount
        ]
        named = named_payer(entry)
        payer = books.payer(named) if named else None
        problems = []

        if not others:
            problems.append(
                (ERROR, f"No other club has a matching ${-entry.amount:,} line for {entry.label}.")
            )
        elif len(others) > 1:
            names = ", ".join(_club_name(other.team) for other in others)
            problems.append(
                (
                    ERROR,
                    f"{len(others)} clubs ({names}) have a ${-entry.amount:,} line for {entry.label}; "
                    "only one should.",
                )
            )
        if named and payer is None:
            problems.append((CHECK, f"The line names \"{named}\", which is not a current club."))
        elif payer is not None:
            if entry.amount > 0 and payer.id != team.id:
                problems.append(
                    (CHECK, f"This club is charged, but the line says {_club_name(payer)} pays.")
                )
            if entry.amount < 0 and payer.id == team.id:
                problems.append((CHECK, "This club gets the credit, but the line says it pays."))
        if entry.amount < 0:
            # Lukas (2026-12-29): a carried-salary credit always travels with
            # the player, so only the club that has him now may hold it.
            now_on = books.clubs_for(key)
            if team.id not in now_on:
                where = ", ".join(sorted(_club_name(books.teams[pk]) for pk in now_on)) or "no club"
                problems.append(
                    (
                        ERROR,
                        f"This club is credited ${-entry.amount:,} for {entry.label}, but he is on {where}. "
                        "Credits travel with the player, so this one should move or come off.",
                    )
                )
            elif key not in books.counted.get(team.id, set()):
                problems.append(
                    (
                        CHECK,
                        f"This club is credited ${-entry.amount:,} for {entry.label}, but does not count "
                        f"a {year} contract for him, so the credit lowers its payroll for nothing.",
                    )
                )
        for level, text in problems:
            _warn(warnings, level, "carried", f"{entry.label} ({entry.amount:+,}): {text}", admin_url(entry))
        rows.append(
            {
                "id": entry.pk,
                "label": entry.label,
                "detail": entry.detail,
                "amount": entry.amount,
                "direction": "charged" if entry.amount > 0 else "credited",
                "named_club": named or "",
                "other_side": [
                    {
                        "id": other.pk,
                        "club": _club_name(other.team),
                        "detail": other.detail,
                        "amount": other.amount,
                        "admin_url": admin_url(other),
                    }
                    for other in others
                ],
                "ok": not problems,
                "problems": [text for _level, text in problems],
                "admin_url": admin_url(entry),
            }
        )
    return rows


def book_balance(team, year, book, shown, warnings):
    """A cash or IFA book: each ledger change and the balance the site shows."""
    lines = list(
        models.ClubLedgerEntry.objects.filter(team=team, year=year, book=book).order_by("row_order", "id")
    )
    total = sum(entry.amount for entry in lines)
    data = {
        "lines": [
            {
                "id": entry.pk,
                "label": entry.label,
                "detail": entry.detail,
                "amount": entry.amount,
                "admin_url": admin_url(entry),
            }
            for entry in lines
        ],
        "ledger_total": total,
        "shown": shown,
        # What the shown balance implies came from outside the ledger (for
        # the IFA pool, the base pool; for cash, charges filed straight to it).
        "not_in_ledger": None if shown is None else shown - total,
    }
    return data


def cash_and_ifa(team, year, warnings):
    # The club stores only the current balance, so a past or future year
    # lists its lines with nothing to compare them to.
    current = year == models.LeagueSettings.year()
    cash = book_balance(team, year, models.ClubLedgerEntry.CASH, team.cash if current else None, warnings)
    ifa = book_balance(team, year, models.ClubLedgerEntry.IFA, team.ifa if current else None, warnings)
    if cash["not_in_ledger"]:
        _warn(
            warnings,
            CHECK,
            "cash",
            f"Cash shown is ${(team.cash or 0):,}, but this club's {year} cash ledger lines add up to "
            f"${cash['ledger_total']:,} (${cash['not_in_ledger']:,} came from somewhere else).",
            admin_url(team),
        )
    if ifa["shown"] is not None and ifa["shown"] < 0:
        _warn(warnings, ERROR, "ifa", f"IFA pool is negative (${ifa['shown']:,}).", admin_url(team))
    if cash["shown"] is not None and cash["shown"] < 0:
        _warn(warnings, ERROR, "cash", f"Cash is negative (${cash['shown']:,}).", admin_url(team))
    return {"cash": cash, "ifa": ifa}


def recent_moves(team, days=RECENT_DAYS):
    """Posted filings, director edits and admin edits that touched the club, newest first."""
    since = timezone.now() - timedelta(days=days)
    moves = []
    proposals = (
        models.TransactionProposal.objects.filter(
            Q(originating_team=team) | Q(parties__team=team) | Q(assets__from_team=team) | Q(assets__to_team=team),
            status=models.TransactionProposal.EXECUTED,
            executed_at__gte=since,
        )
        .distinct()
        .select_related("submitted_by", "originating_team")
        .prefetch_related("assets__player", "assets__from_team", "assets__to_team")
        .order_by("-executed_at")
    )
    for proposal in proposals:
        pieces = []
        for asset in proposal.assets.all():
            label = asset.player.name if asset.player_id else (asset.raw_label or asset.asset_type)
            if asset.amount:
                label = f"{label} ${asset.amount:,}"
            pieces.append(label)
        who = proposal.submitted_by
        moves.append(
            {
                "when": proposal.executed_at,
                "what": proposal.kind.replace("_", " "),
                "detail": "; ".join(pieces),
                "by": (who.get_full_name() or who.email) if who else "",
                "club": _club_name(proposal.originating_team),
                "url": f"/transactions/proposals/{proposal.pk}/",
                # Only trades and league moves set books_applied_at; the rest
                # change the roster when filed.
                "books_applied": bool(proposal.books_applied_at) or proposal.kind not in BOOKED_KINDS,
            }
        )

    for edit in (
        models.TransactionEdit.objects.filter(
            Q(transaction__team=team) | Q(transaction__acquiring_team=team),
            created__gte=since,
        )
        .select_related("editor", "transaction")
        .order_by("-created")
    ):
        who = edit.editor
        moves.append(
            {
                "when": edit.created,
                "what": "director edit",
                "detail": edit.note,
                "by": (who.get_full_name() or who.email) if who else "",
                "club": "",
                "url": admin_url(edit.transaction),
                "books_applied": True,
            }
        )

    # Hand edits in the admin (or over the MCP admin tools) to this club's
    # row, its contracts, ledger lines and players.
    targets = {
        models.Team: [str(team.pk)],
        models.Contract: [str(pk) for pk in models.Contract.objects.filter(team=team).values_list("pk", flat=True)],
        models.ClubLedgerEntry: [
            str(pk) for pk in models.ClubLedgerEntry.objects.filter(team=team).values_list("pk", flat=True)
        ],
    }
    query = Q()
    for model, ids in targets.items():
        if ids:
            query |= Q(content_type=ContentType.objects.get_for_model(model), object_id__in=ids)
    if query:
        for log in (
            LogEntry.objects.filter(query, action_time__gte=since)
            .select_related("user", "content_type")
            .order_by("-action_time")[:100]
        ):
            who = log.user
            moves.append(
                {
                    "when": log.action_time,
                    "what": f"admin {log.get_action_flag_display().lower()} {log.content_type.model}",
                    "detail": f"{log.object_repr}: {log.get_change_message()}",
                    "by": (who.get_full_name() or who.email) if who else "",
                    "club": "",
                    "url": log.get_admin_url() and f"/admin/{log.get_admin_url()}",
                    "books_applied": True,
                }
            )
    moves.sort(key=lambda move: move["when"] or since, reverse=True)
    return moves


def roster_counts(team, warnings):
    players = list(
        models.Player.objects.filter(team=team).only(
            "mlb_id", "team_id", "roster_40man", "roster_eosIL", "roster_foreign", "roster_retired"
        )
    )
    forty = sum(1 for player in players if counts_on_forty(player))
    reserve = sum(1 for player in players if counts_on_reserve(player))
    if forty > FORTY_LIMIT:
        _warn(warnings, ERROR, "roster", f"40-man roster is {forty}, over the limit of {FORTY_LIMIT}.")
    if reserve > RESERVE_LIMIT:
        _warn(warnings, ERROR, "roster", f"85-man reserve is {reserve}, over the limit of {RESERVE_LIMIT}.")
    from npl.transactions.roster_corrections import find_problems

    problems = find_problems(team=team)["players"]
    if problems:
        _warn(
            warnings,
            CHECK,
            "roster",
            f"{len(problems)} player(s) are in between roster sections, which can change whether "
            "their salary counts. Fix them with staff_set_roster_status.",
        )
    return {
        "forty_man": forty,
        "forty_man_limit": FORTY_LIMIT,
        "reserve": reserve,
        "reserve_limit": RESERVE_LIMIT,
        "in_between": problems,
    }


def audit_club(team, year=None, books=None, include_recent=True):
    """Every check for one club. ``books`` is a shared ``LeagueBooks`` for the year."""
    year = int(year or models.LeagueSettings.year())
    books = books or LeagueBooks(year)
    warnings = []
    data = {
        "team": _club_name(team),
        "abbreviation": team.abbreviation,
        "year": year,
        "cap_math": cap_math(team, year, books, warnings),
        "contracts": contract_rows(team, year, warnings),
        "missing_contracts": missing_contracts(team, year, warnings),
        "carried": carried_rows(team, year, books, warnings),
        **cash_and_ifa(team, year, warnings),
        "roster": roster_counts(team, warnings),
    }
    if include_recent:
        data["recent"] = recent_moves(team)
    order = {ERROR: 0, CHECK: 1}
    warnings.sort(key=lambda warning: order.get(warning["level"], 2))
    data["warnings"] = warnings
    data["error_count"] = sum(1 for warning in warnings if warning["level"] == ERROR)
    data["check_count"] = sum(1 for warning in warnings if warning["level"] == CHECK)
    return data


def audit_league(year=None):
    """Every active club's warnings, worst first."""
    year = int(year or models.LeagueSettings.year())
    books = LeagueBooks(year)
    clubs = []
    for team in models.Team.objects.filter(active=True).order_by("short_name"):
        payroll.refresh_books(team, year)
        result = audit_club(team, year, books=books, include_recent=False)
        clubs.append(
            {
                "team": result["team"],
                "abbreviation": result["abbreviation"],
                "short_name": (team.short_name or "").lower(),
                "cap_space": result["cap_math"]["cap_space"],
                "payroll": result["cap_math"]["payroll"],
                "error_count": result["error_count"],
                "check_count": result["check_count"],
                "warnings": result["warnings"],
            }
        )
    clubs.sort(key=lambda club: (-club["error_count"], -club["check_count"], club["team"]))
    return {"year": year, "clubs": clubs}


def audit_years():
    """Years with a stored cap, for the year picker."""
    return list(models.SalaryCap.objects.order_by("season").values_list("season", flat=True))
