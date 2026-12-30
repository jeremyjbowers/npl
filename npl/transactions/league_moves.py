"""Roster and books for the filings the league office posts.

Before this module, posting these kinds wrote a ledger row and nothing
else: the player stayed where he was, no contract was written, and no
money moved. Each function here applies one kind, following the NPL
rules section named in its docstring.

- A signing (MLB, in-season, minor-league, IFA) or an auction result puts
  the player on the club and writes his contract from the filing's terms.
  An IFA bonus comes out of the club's IFA pool.
- An extension writes its years over the years it covers.
- A vesting option that is exercised is locked as salary.
- Restricted-list activation, the foreign list, and retirement set the
  roster section. Death takes him off the club and charges 25% of his
  guaranteed salary as the life-insurance fee (8.1.1).
- Waiver results: a player who clears outright waivers is assigned
  outright, or released, or kept on the 40-man, as the waiver says; a
  claimed player moves to the claiming club with his contract.
- Rule 5: a selection moves the player and his salary to the selecting
  club, which pays the $100,000 fee to the former club (8.6.5). A returned
  player goes back to his former club's non-roster list, and that club
  pays $50,000, or to the selecting club's non-roster list if the former
  club declines (8.6.7, 5.4.1.1).
- Rule 4: the draftee joins the club's Single-A roster (6.1.3).

Every ledger line names the proposal in its detail, as trades do, so a
line is written once. A sheet reload deletes the ledger and rebuilds the
contracts, so ``manifest_executed_moves`` replays every proposal this
module applied (``books_applied_at`` is set). Proposals posted before this
shipped are left alone: their moves are already on the club sheets.
"""

from django.db import transaction
from django.utils import timezone

from npl import models
from npl.payroll import refresh_books
from npl.sheetload import (
    ARBITRATION,
    CLUB_OPTION,
    GUARANTEED,
    PLAYER_OPTION,
    PRE_ARB_0,
    PRE_ARB_1,
    PRE_ARB_2,
    VESTING_OPTION,
)
from npl.transactions.nontenders import _clear_from_club
from npl.transactions.purchases import MINOR_ASSIGNMENT
from npl.transactions.trade_moves import _move_balances, _sheet_label, marker

IL_FLAGS = ("roster_7dayIL", "roster_56dayIL", "roster_eosIL")
MINOR_LEVELS = ("roster_tripleA", "roster_doubleA", "roster_singleA", "roster_nonroster")

LEVEL_FLAGS = {
    "mlb": "",
    "majors": "",
    "40": "",
    "aaa": "roster_tripleA",
    "triple-a": "roster_tripleA",
    "aa": "roster_doubleA",
    "double-a": "roster_doubleA",
    "a": "roster_singleA",
    "single-a": "roster_singleA",
    "rookie": "roster_singleA",
    "nonroster": "roster_nonroster",
    "non-roster": "roster_nonroster",
    "nri": "roster_nonroster",
}

RULE5_FEE = 100_000
RULE5_RETURN_FEE = 50_000
DEATH_SHARE = 0.25

SALARY_CLASSES = {code for code, _label in models.ContractYear.SALARY_CLASSES}


def _league_year():
    return int(models.LeagueSettings.year())


def _terms(obj):
    terms = getattr(obj, "contract_terms", None)
    return terms if isinstance(terms, dict) else {}


def _player_assets(proposal):
    return [
        asset
        for asset in proposal.assets.select_related("player", "from_team", "to_team").all()
        if asset.player is not None and asset.asset_type == "player"
    ]


def _mark_applied(proposal):
    if proposal.books_applied_at is None:
        proposal.books_applied_at = timezone.now()
        proposal.save(update_fields=["books_applied_at", "last_modified"])


def _lines_written(proposal):
    return models.ClubLedgerEntry.objects.filter(detail__endswith=marker(proposal)).exists()


class _Books:
    """Ledger lines one filing writes. Written once per proposal."""

    def __init__(self, proposal):
        self.proposal = proposal
        self.rows = []
        self.cash = {}
        self.ifa = {}
        self.touched = {}

    def touch(self, team_id, year):
        if team_id:
            self.touched.setdefault(team_id, set()).add(int(year))

    def add(self, team_id, year, book, label, detail, amount):
        if not team_id or not amount:
            return
        self.rows.append(
            models.ClubLedgerEntry(
                team_id=team_id,
                year=int(year),
                book=book,
                label=(label or "")[:255],
                detail=f"{detail} {marker(self.proposal)}".strip()[:255],
                amount=int(amount),
                row_order=900 + len(self.rows),
            )
        )
        if book == models.ClubLedgerEntry.CASH:
            self.cash[team_id] = self.cash.get(team_id, 0) + int(amount)
        elif book == models.ClubLedgerEntry.IFA:
            self.ifa[team_id] = self.ifa.get(team_id, 0) + int(amount)
        self.touch(team_id, year)

    def save(self):
        """Write the lines unless this proposal's lines are already on the ledger."""
        if self.rows and not _lines_written(self.proposal):
            models.ClubLedgerEntry.objects.bulk_create(self.rows)
            year = _league_year()
            _move_balances(self.cash, "cash", year)
            _move_balances(self.ifa, "ifa", year)
        refresh(self.touched)


def refresh(touched):
    league_year = _league_year()
    for team_id, years in touched.items():
        team = models.Team.objects.filter(pk=team_id).first()
        if team is None:
            continue
        for year in sorted(set(years) | {league_year}):
            refresh_books(team, year)


# --- Contracts -----------------------------------------------------------


def contract_years(terms, amount=None, start=None):
    """[(year, salary)] from a filing's terms.

    ``salaries`` wins: a list starting at ``start_year`` (the league year
    when blank) or a {year: amount} map. Otherwise ``total`` over ``years``
    is split evenly, with any odd dollars in the first year. A filing with
    no total uses the asset amount.
    """
    terms = terms or {}
    first = int(terms.get("start_year") or start or _league_year())
    salaries = terms.get("salaries")
    if isinstance(salaries, dict) and salaries:
        return sorted((int(year), int(value or 0)) for year, value in salaries.items())
    if isinstance(salaries, (list, tuple)) and salaries:
        return [(first + offset, int(value or 0)) for offset, value in enumerate(salaries)]
    try:
        years = max(1, int(terms.get("years") or 1))
    except (TypeError, ValueError):
        years = 1
    total = terms.get("total") or amount or 0
    try:
        total = int(total)
    except (TypeError, ValueError):
        total = 0
    if total <= 0:
        return []
    base = total // years
    rows = [(first + offset, base) for offset in range(years)]
    rows[0] = (first, base + (total - base * years))
    return rows


def _salary_class(terms, default):
    value = str((terms or {}).get("salary_class") or "").strip()
    return value if value in SALARY_CLASSES else default


def write_contract(player, team, rows, salary_class, proposal, replace=False):
    """Give him these contract years with the club.

    A year he already has with the club is left alone unless ``replace``,
    so a sheet that already lists the deal is not written twice.
    """
    if not rows:
        return None
    existing = models.ContractYear.objects.filter(
        contract__player=player, contract__team=team, year__in=[year for year, _ in rows]
    )
    if replace:
        existing.delete()
        have = set()
    else:
        have = set(existing.values_list("year", flat=True))
    todo = [(year, amount) for year, amount in rows if year not in have]
    if not todo:
        return None
    contract = models.Contract.objects.create(
        player=player,
        team=team,
        total_years=len(rows),
        total_amount=sum(amount for _year, amount in rows),
        notes=f"Posted {marker(proposal)}",
    )
    for year, amount in todo:
        models.ContractYear.objects.create(
            contract=contract, year=year, amount=amount, salary_class=salary_class
        )
    return contract


def _place(player, team, level_flag="", on_forty=None):
    """Put him on the club at this level. Blank level is the 40-man and MLB roster."""
    player.team = team
    player.is_owned = True
    for name in (*MINOR_ASSIGNMENT, *IL_FLAGS, "roster_restricted", "roster_retired"):
        setattr(player, name, False)
    if level_flag:
        setattr(player, level_flag, True)
        player.roster_40man = bool(on_forty)
        player.roster_status = "MINORS"
    else:
        player.roster_40man = True
        player.roster_status = "MLB"
    player.save()


def _level(terms, default):
    raw = str((terms or {}).get("level") or "").strip().lower()
    if raw in LEVEL_FLAGS:
        return LEVEL_FLAGS[raw]
    return default


# --- Signings ------------------------------------------------------------

SIGNING_DEFAULT_LEVEL = {
    "mlb_signing": "",
    "in_season_fa": "",
    "auction_result": "",
    # Minor-league contracts in the offseason are non-roster (5.4.1.1).
    "minor_signing": "roster_nonroster",
    # Newly signed amateurs join Single-A (6.1.3).
    "ifa_signing": "roster_singleA",
}


def apply_signing(proposal):
    """Sign each player to the filing club and write his contract.

    An MLB or in-season signing and an auction result go on the 40-man. A
    minor-league signing goes to the level in the terms, non-roster when
    blank. An IFA signing joins Single-A, and the bonus comes out of the
    IFA pool: it is not salary. A player another club holds now is left
    alone.
    """
    team = proposal.originating_team
    if team is None:
        return []
    books = _Books(proposal)
    applied = []
    ifa = proposal.kind == "ifa_signing"
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        if player.team_id not in (None, team.id):
            continue
        terms = {**_terms(proposal), **_terms(asset)}
        level = _level(terms, SIGNING_DEFAULT_LEVEL.get(proposal.kind, ""))
        with transaction.atomic():
            if player.team_id is None:
                _place(player, team, level)
            if ifa:
                bonus = int(terms.get("total") or asset.amount or 0)
                books.add(team.id, _league_year(), models.ClubLedgerEntry.IFA, _sheet_label(player), "IFA signing bonus", -bonus)
            else:
                rows = contract_years(terms, asset.amount)
                write_contract(player, team, rows, _salary_class(terms, GUARANTEED), proposal)
                for year, _amount in rows:
                    books.touch(team.id, year)
        books.touch(team.id, _league_year())
        applied.append((player, None))
    books.save()
    _mark_applied(proposal)
    return applied


def apply_extension(proposal):
    """Write the extension's years over the years it covers.

    The extension starts in the league year unless its terms name a
    ``start_year``. An arbitration or option year it covers is replaced.
    """
    team = proposal.originating_team
    if team is None:
        return []
    applied = []
    touched = {}
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        if player.team_id != team.id:
            continue
        terms = {**_terms(proposal), **_terms(asset)}
        rows = contract_years(terms, asset.amount)
        if not rows:
            continue
        stamp = f"Posted {marker(proposal)}"
        if models.Contract.objects.filter(player=player, team=team, notes=stamp).exists():
            continue
        with transaction.atomic():
            write_contract(player, team, rows, _salary_class(terms, GUARANTEED), proposal, replace=True)
        touched.setdefault(team.id, set()).update(year for year, _ in rows)
        applied.append((player, None))
    refresh(touched)
    _mark_applied(proposal)
    return applied


def apply_vesting_exercise(proposal):
    """Lock the earliest open vesting option as salary. The amount does not change."""
    team = proposal.originating_team
    if team is None:
        return []
    applied = []
    for asset in _player_assets(proposal):
        player = asset.player
        year = (
            models.ContractYear.objects.filter(
                contract__player=player,
                contract__team=team,
                year__gte=_league_year(),
                salary_class=VESTING_OPTION,
                declined=False,
            )
            .order_by("year")
            .first()
        )
        if year is None:
            continue
        year.salary_class = GUARANTEED
        year.save(update_fields=["salary_class", "last_modified"])
        applied.append((player, int(year.amount or 0)))
    if applied:
        refresh_books(team)
    _mark_applied(proposal)
    return applied


# --- Roster sections -----------------------------------------------------


def apply_restricted_activate(proposal):
    """Off the restricted list and back on the 40-man (8.5)."""
    return _sections(proposal, _restricted_activate)


def _restricted_activate(player):
    if not player.roster_restricted:
        return False
    player.roster_restricted = False
    player.roster_40man = True
    player.roster_status = "MLB"
    return True


def apply_foreign_place(proposal):
    """FOREIGN/RETIREMENT section: off the 30, 40, and 85; he is still paid (8.1.2)."""
    return _sections(proposal, _foreign_place)


def _foreign_place(player):
    if player.roster_foreign:
        return False
    player.roster_foreign = True
    player.roster_40man = False
    for name in IL_FLAGS:
        setattr(player, name, False)
    return True


def apply_foreign_reinstate(proposal):
    """Back from a foreign league: restored to active status (8.1.2)."""
    return _sections(proposal, _foreign_reinstate)


def _foreign_reinstate(player):
    if not player.roster_foreign:
        return False
    player.roster_foreign = False
    player.roster_40man = True
    player.roster_status = "MLB"
    for name in MINOR_ASSIGNMENT:
        setattr(player, name, False)
    return True


def apply_retirement(proposal):
    """Retired section: off the 30, 40, and 85; the club still pays him (8.1.3)."""
    return _sections(proposal, _retire)


def _retire(player):
    if player.roster_retired:
        return False
    player.roster_retired = True
    player.roster_40man = False
    for name in (*IL_FLAGS, *MINOR_LEVELS, "roster_tripleA_option"):
        setattr(player, name, False)
    player.roster_status = ""
    return True


def _sections(proposal, change):
    team = proposal.originating_team
    if team is None:
        return []
    applied = []
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        if player.team_id != team.id:
            continue
        if change(player):
            player.save()
            applied.append((player, None))
    refresh_books(team)
    _mark_applied(proposal)
    return applied


# --- Releases and departures ---------------------------------------------


def on_minor_contract(player):
    """Off the 40-man in the minors: a minor-league contract (8.4.1.2)."""
    return not player.roster_40man and any(getattr(player, name) for name in MINOR_LEVELS)


NON_GUARANTEED = (PRE_ARB_0, PRE_ARB_1, PRE_ARB_2, ARBITRATION)
SEASON_DAYS = 187


def termination_share(on_date=None):
    """The share of a non-guaranteed salary a release owes (8.4.2, 8.4.2.1).

    In the offseason a release on or before the non-tender deadline owes
    nothing, as a non-tender would. After it, a release on or before the
    season's first
    termination-pay date owes 30/187 of the salary, and one on or before
    the second date owes 45/187. Past both dates, or in the regular
    season, the full salary is owed. With neither date entered the
    offseason rate is 30/187.
    """
    on_date = on_date or timezone.localdate()
    season = models.Season.objects.filter(year=_league_year()).order_by("-is_current", "-id").first()
    if season is not None and season.phase != models.Season.OFFSEASON:
        return 1.0
    deadline = getattr(season, "nontender_deadline", None)
    first = getattr(season, "term_pay_1", None)
    second = getattr(season, "term_pay_2", None)
    # Before the non-tender deadline a release is no different from a non-tender (8.4.2).
    if deadline and on_date <= deadline:
        return 0.0
    if first and on_date <= first:
        return 30 / SEASON_DAYS
    if second and on_date <= second:
        return 45 / SEASON_DAYS
    if first or second:
        return 1.0
    return 30 / SEASON_DAYS


def non_guaranteed_window(on_date=None):
    """(league year, deadline) while unguaranteed salaries are still marked.

    An arbitration or pre-arbitration salary for the league year is not
    guaranteed until the 45-day termination-pay deadline (8.4.2.1): a
    release before then owes only part of it. Team pages mark those cells
    through that date. Returns None once it has passed, outside the
    offseason, or when the date is not entered.
    """
    on_date = on_date or timezone.localdate()
    league_year = _league_year()
    season = models.Season.objects.filter(year=league_year).order_by("-is_current", "-id").first()
    if season is None or season.phase != models.Season.OFFSEASON:
        return None
    deadline = season.term_pay_2
    if deadline is None or on_date > deadline:
        return None
    return league_year, deadline


def _carried_by_others(player, team, year):
    """{club id: dollars} other clubs carry on this player's salary for the year."""
    label = _sheet_label(player)
    found = {}
    if not label:
        return found
    for line in models.ClubLedgerEntry.objects.filter(
        book=models.ClubLedgerEntry.PAYROLL, label=label, year=int(year), amount__gt=0
    ).exclude(team=team):
        if _carried_line(line.label, line.detail):
            found[line.team_id] = found.get(line.team_id, 0) + int(line.amount)
    return found


def release_obligations(player, team, on_date=None):
    """What clubs still owe after this club releases him, by year.

    Returns [(year, book, label, amount, team id)]. Guaranteed salary and
    player options stay on the releasing club's payroll in full (8.4.1.1).
    The buyout on a club or vesting option is debited from cash once. A
    minor-league contract costs nothing (8.4.1.2). An arbitration or
    pre-arbitration salary for the league year owes termination pay
    (``termination_share``, 8.4.2.1); a club carrying part of that salary
    pays the termination pay first, up to what it carries (8.7.5.2.2-3).
    """
    if player is None or team is None or on_minor_contract(player):
        return []
    rows = []
    buyout_charged = set()
    league_year = _league_year()
    years = (
        models.ContractYear.objects.filter(
            contract__player=player,
            contract__team=team,
            year__gte=league_year,
            declined=False,
        )
        .select_related("contract")
        .order_by("year")
    )
    payroll = models.ClubLedgerEntry.PAYROLL
    years = list(years)
    tender = _tender_renewal(player, years, league_year)
    for year in years:
        salary_class = year.salary_class
        if tender and int(year.year) == league_year and salary_class == GUARANTEED:
            # The league-year salary of a player still under tender control
            # is his arbitration or pre-arbitration tender, even where the
            # salary file wrote it as guaranteed. The non-tender check reads
            # it the same way (rules._nontender_contract).
            salary_class = ARBITRATION
        if salary_class in (GUARANTEED, PLAYER_OPTION):
            if year.amount:
                rows.append((int(year.year), payroll, "Released: salary owed", int(year.amount), team.id))
        elif salary_class in (CLUB_OPTION, VESTING_OPTION):
            contract = year.contract
            if contract is not None and contract.pk not in buyout_charged and contract.buyout_amount:
                buyout_charged.add(contract.pk)
                rows.append((league_year, models.ClubLedgerEntry.CASH, "Released: option buyout", -int(contract.buyout_amount), team.id))
        elif salary_class in NON_GUARANTEED and int(year.year) == league_year and year.amount:
            owed = int(round(int(year.amount) * termination_share(on_date)))
            for payer_id, carried in sorted(_carried_by_others(player, team, league_year).items()):
                covered = min(owed, carried)
                if covered:
                    rows.append((league_year, payroll, "Termination pay (former club's share)", covered, payer_id))
                    owed -= covered
            if owed:
                rows.append((league_year, payroll, "Released: termination pay", owed, team.id))
    return rows


def _tender_renewal(player, years, league_year):
    """True when his league-year salary is a one-year tender, not a guarantee.

    He is under six years of service and nothing is written after the
    league year, the same test the non-tender check uses.
    """
    from npl.transactions.rules import _under_tender_control

    if any(int(year.year) > league_year for year in years):
        return False
    if not hasattr(player, "service_time") and not hasattr(player, "mls_time"):
        return False
    return _under_tender_control(player)


def releases_with_termination_pay(rows):
    return any("ermination pay" in row[2] for row in rows)


def league_year_release_charge(player, team, on_date=None):
    """League-year salary the releasing club still owes after a release."""
    return sum(
        row[3]
        for row in release_obligations(player, team, on_date)
        if row[0] == _league_year() and row[1] == models.ClubLedgerEntry.PAYROLL and _row_team(row, team.id) == team.id
    )


def _row_team(row, default):
    return row[4] if len(row) > 4 else default


def record_release(proposal, player, team):
    """Store what this release owes, so a replay writes the same lines."""
    rows = release_obligations(player, team, proposal.effective_date)
    terms = dict(_terms(proposal))
    owed = dict(terms.get("release_owed") or {})
    owed[str(player.pk)] = [list(row) for row in rows]
    terms["release_owed"] = owed
    proposal.contract_terms = terms
    proposal.save(update_fields=["contract_terms", "last_modified"])
    if releases_with_termination_pay(rows):
        # Carried salary pays the termination pay first, then it is gone (8.7.5.2.3).
        note_carried_wipe(proposal, player, _league_year())
    return rows


def write_release_books(proposal):
    """Ledger lines for what a release still owes (stored when it posted)."""
    team = proposal.originating_team
    owed = _terms(proposal).get("release_owed") or {}
    if team is None or not owed:
        return
    books = _Books(proposal)
    names = dict(models.Player.objects.filter(pk__in=list(owed)).values_list("pk", "last_name"))
    for player_pk, rows in owed.items():
        player = models.Player.objects.filter(pk=player_pk).first()
        label = _sheet_label(player) if player else names.get(player_pk, "")
        for row in rows:
            year, book, detail, amount = row[:4]
            books.add(_row_team(row, team.id), year, book, label, detail, amount)
    books.save()
    _mark_applied(proposal)


def apply_death(proposal):
    """Off the club. 25% of each guaranteed year stays on the payroll (8.1.1).

    A player with no guaranteed major-league salary is released with no
    charge, the same as a release of his contract.
    """
    team = proposal.originating_team
    if team is None:
        return []
    applied = []
    stored = dict(_terms(proposal).get("death_fee") or {})
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        if player.team_id == team.id:
            rows = []
            for year, amount in models.ContractYear.objects.filter(
                contract__player=player,
                contract__team=team,
                year__gte=_league_year(),
                salary_class=GUARANTEED,
                declined=False,
            ).values_list("year", "amount"):
                fee = int(round(int(amount or 0) * DEATH_SHARE))
                if fee:
                    rows.append([int(year), fee])
            stored[str(player.pk)] = rows
            _clear_from_club(player)
            applied.append((player, None))
    if applied:
        terms = dict(_terms(proposal))
        terms["death_fee"] = stored
        proposal.contract_terms = terms
        proposal.save(update_fields=["contract_terms", "last_modified"])
    books = _Books(proposal)
    for player_pk, rows in stored.items():
        player = models.Player.objects.filter(pk=player_pk).first()
        for year, fee in rows:
            books.add(team.id, year, models.ClubLedgerEntry.PAYROLL, _sheet_label(player), "Life-insurance fee (25%)", fee)
    books.touch(team.id, _league_year())
    books.save()
    _mark_applied(proposal)
    return applied


# --- Carried salary ------------------------------------------------------


def _carried_line(label, detail):
    text = f"{label} {detail}".lower()
    return "carried" in text or (detail or "").startswith("Paid by")


def wipe_carried_salary(player, from_year):
    """Remove carried salary on this player from ``from_year`` on (8.7.5.2.2-3).

    Both sides go: the payer's line and the holder's matching credit.
    Returns the club ids whose books changed.
    """
    if player is None:
        return set()
    label = _sheet_label(player)
    if not label:
        return set()
    doomed = []
    touched = {}
    for line in models.ClubLedgerEntry.objects.filter(
        book=models.ClubLedgerEntry.PAYROLL, label=label, year__gte=int(from_year)
    ):
        if _carried_line(line.label, line.detail):
            doomed.append(line.pk)
            touched.setdefault(line.team_id, set()).add(int(line.year))
    if doomed:
        models.ClubLedgerEntry.objects.filter(pk__in=doomed).delete()
        refresh(touched)
    return touched


def note_carried_wipe(proposal, player, from_year):
    """Store the wipe on the proposal, so a replay after a sheet reload repeats it."""
    terms = dict(_terms(proposal))
    wipes = dict(terms.get("carried_wiped") or {})
    wipes[str(player.pk)] = int(from_year)
    terms["carried_wiped"] = wipes
    proposal.contract_terms = terms
    proposal.save(update_fields=["contract_terms", "last_modified"])
    wipe_carried_salary(player, from_year)
    _mark_applied(proposal)


def replay_carried_wipes(proposal):
    for player_pk, from_year in (_terms(proposal).get("carried_wiped") or {}).items():
        player = models.Player.objects.filter(pk=player_pk).first()
        wipe_carried_salary(player, from_year)


# --- Waivers -------------------------------------------------------------


def _open_waiver(player, team=None):
    waivers = models.Waiver.objects.filter(player=player, status=models.Waiver.OPEN)
    if team is not None:
        waivers = waivers.filter(placing_team=team)
    return waivers.order_by("-id").first()


def _close_waiver(waiver, status):
    if waiver is not None and waiver.status == models.Waiver.OPEN:
        waiver.status = status
        waiver.save(update_fields=["status", "last_modified"])


def apply_waiver_cleared(proposal):
    """He cleared outright waivers (8.8.2.1-2).

    A veteran the club kept stays on the 40-man "On Option/Reserve" in
    Triple-A. A veteran the club chose to release is released, and the
    club owes his contract. Anyone else is assigned outright: off the
    40-man, still on the club, still paid.
    """
    team = proposal.originating_team
    if team is None:
        return []
    applied = []
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        waiver = _open_waiver(player, team)
        disposition = waiver.veteran_disposition if waiver is not None else ""
        if player.team_id != team.id:
            _close_waiver(waiver, models.Waiver.CLEARED)
            continue
        if disposition == models.Waiver.RELEASE:
            record_release(proposal, player, team)
            _clear_from_club(player)
        elif disposition == models.Waiver.KEEP:
            if player.roster_tripleA and player.roster_40man:
                _close_waiver(waiver, models.Waiver.CLEARED)
                continue
            player.roster_40man = True
            player.roster_tripleA = True
            player.roster_status = "MINORS"
            player.save()
        else:
            if player.roster_outrighted and not player.roster_40man:
                _close_waiver(waiver, models.Waiver.CLEARED)
                continue
            player.roster_40man = False
            player.roster_outrighted = True
            player.roster_tripleA_option = False
            for name in IL_FLAGS:
                setattr(player, name, False)
            player.roster_status = "MINORS"
            player.save()
        _close_waiver(waiver, models.Waiver.CLEARED)
        applied.append((player, None))
    write_release_books(proposal)
    refresh_books(team)
    _mark_applied(proposal)
    return applied


def _move_with_contract(player, origin_id, dest):
    """He and his contracts with ``origin_id`` go to ``dest``."""
    if origin_id:
        models.Contract.objects.filter(player=player, team_id=origin_id).update(team_id=dest.id)
    _place(player, dest)


def apply_waiver_claim(proposal):
    """The claiming club takes him and his whole contract onto its 40-man (8.8.2.1).

    The claiming club is the one that filed. The waiving club is the
    one that holds him (or the asset's sending club).
    """
    claimant = proposal.originating_team
    if claimant is None:
        return []
    applied = []
    touched = {}
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        origin = player.team_id
        if origin == claimant.id:
            _close_waiver(_open_waiver(player), models.Waiver.CLAIMED)
            continue
        if origin is None:
            continue
        if asset.from_team_id not in (None, claimant.id, origin):
            continue
        waiver = _open_waiver(player, models.Team.objects.get(pk=origin))
        with transaction.atomic():
            _move_with_contract(player, origin, claimant)
            _close_waiver(waiver, models.Waiver.CLAIMED)
        touched.setdefault(origin, set()).add(_league_year())
        touched.setdefault(claimant.id, set()).add(_league_year())
        applied.append((player, None))
    refresh(touched)
    _mark_applied(proposal)
    return applied


# --- Drafts --------------------------------------------------------------


def apply_rule5_selection(proposal):
    """He goes to the selecting club's 40-man with the salary he had (8.6.5).

    The selecting club pays his former club the selection fee, $100,000
    unless the filing names another amount.
    """
    team = proposal.originating_team
    if team is None:
        return []
    books = _Books(proposal)
    applied = []
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        former = asset.from_team_id if asset.from_team_id != team.id else None
        former = former or _former_club(proposal, player, team)
        if player.team_id not in (None, team.id, former):
            continue
        fee = int(asset.amount or RULE5_FEE)
        if player.team_id != team.id:
            with transaction.atomic():
                _move_with_contract(player, player.team_id, team)
            applied.append((player, None))
        if former and former != team.id:
            label = _sheet_label(player)
            books.add(team.id, _league_year(), models.ClubLedgerEntry.CASH, label, "Rule 5 selection fee", -fee)
            books.add(former, _league_year(), models.ClubLedgerEntry.CASH, label, "Rule 5 selection fee received", fee)
            books.touch(former, _league_year())
        books.touch(team.id, _league_year())
    books.save()
    _mark_applied(proposal)
    return applied


def _former_club(proposal, player, team):
    terms = _terms(proposal)
    stored = terms.get("former_team")
    if stored:
        return int(stored)
    if player.team_id and player.team_id != team.id:
        terms = dict(terms)
        terms["former_team"] = player.team_id
        proposal.contract_terms = terms
        proposal.save(update_fields=["contract_terms", "last_modified"])
        return player.team_id
    return None


def apply_rule5_return(proposal):
    """A Rule 5 player who cleared Rule 5 waivers is offered back (8.6.7).

    The selecting club files. The former club is the one he was selected
    from. If it takes him back it pays the selecting club $50,000 and he
    returns to his former club's roster; ``return_declined`` in the terms
    sends him to the selecting club's non-roster list with no fee instead.
    Either way he lands on a non-roster list (5.4.1.1).
    """
    team = proposal.originating_team
    if team is None:
        return []
    terms = _terms(proposal)
    declined = bool(terms.get("return_declined"))
    books = _Books(proposal)
    applied = []
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        former = asset.to_team_id if asset.to_team_id not in (None, team.id) else _selected_from(player, team)
        _close_waiver(_open_waiver(player, team), models.Waiver.RETURNED)
        if declined or not former:
            if player.team_id == team.id and not player.roster_nonroster:
                _place(player, team, "roster_nonroster")
                applied.append((player, None))
            continue
        former_team = models.Team.objects.get(pk=former)
        if player.team_id == team.id:
            with transaction.atomic():
                models.Contract.objects.filter(player=player, team=team).update(team=former_team)
                # Returned Rule 5 players are non-roster (5.4.1.1).
                _place(player, former_team, "roster_nonroster")
            applied.append((player, None))
        label = _sheet_label(player)
        fee = int(terms.get("return_fee") or RULE5_RETURN_FEE)
        books.add(former, _league_year(), models.ClubLedgerEntry.CASH, label, "Rule 5 return fee", -fee)
        books.add(team.id, _league_year(), models.ClubLedgerEntry.CASH, label, "Rule 5 return fee received", fee)
    books.touch(team.id, _league_year())
    books.save()
    _mark_applied(proposal)
    return applied


def _selected_from(player, team):
    selection = (
        models.TransactionProposal.objects.filter(
            kind="rule5_draft",
            status=models.TransactionProposal.EXECUTED,
            originating_team=team,
            assets__player=player,
        )
        .order_by("-executed_at", "-id")
        .first()
    )
    if selection is None:
        return None
    asset = selection.assets.filter(player=player).first()
    if asset is not None and asset.from_team_id and asset.from_team_id != team.id:
        return asset.from_team_id
    return _terms(selection).get("former_team")


def apply_rule4_selection(proposal):
    """The draftee joins the club's Single-A roster (6.1.3) and counts on the 85-man.

    His signing bonus is not charged here: slot money is the Rule 4
    pick work's job.
    """
    team = proposal.originating_team
    if team is None:
        return []
    applied = []
    for asset in _player_assets(proposal):
        player = asset.player
        player.refresh_from_db()
        if player.team_id is not None:
            continue
        terms = {**_terms(proposal), **_terms(asset)}
        _place(player, team, _level(terms, "roster_singleA"))
        applied.append((player, None))
    _mark_applied(proposal)
    return applied


APPLY = {
    "mlb_signing": apply_signing,
    "in_season_fa": apply_signing,
    "minor_signing": apply_signing,
    "ifa_signing": apply_signing,
    "auction_result": apply_signing,
    "extension": apply_extension,
    "exercise_vesting_option": apply_vesting_exercise,
    "restricted_activate": apply_restricted_activate,
    "foreign_place": apply_foreign_place,
    "foreign_reinstate": apply_foreign_reinstate,
    "retirement": apply_retirement,
    "death": apply_death,
    "waiver_cleared_outright": apply_waiver_cleared,
    "waiver_claimed": apply_waiver_claim,
    "rule5_draft": apply_rule5_selection,
    "waiver_returned_rule5": apply_rule5_return,
    "rule4_draft": apply_rule4_selection,
}

# Kinds that only record a filing. Nothing else changes until another
# filing posts: a request opens a waiver, a qualifying offer waits for
# the player's answer, in limbo starts a seven-day clock.
RECORD_ONLY = frozenset({
    "waiver_request_outright",
    "waiver_request_trade",
    "waiver_request_rule5",
    "qualifying_offer",
    "in_limbo",
})

LEAGUE_KINDS = frozenset(APPLY)


def apply_league_move(proposal):
    apply = APPLY.get(proposal.kind)
    if apply is None:
        return []
    return apply(proposal)
