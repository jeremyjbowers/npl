"""Open proposals that have not been processed on Monday.

Roster rows and club finances still show the official club. These helpers
describe the overlay: who would leave, and how cash, cap space, and IFA
pool space would move.
"""

from npl import models
from npl.transactions.catalog import (
    ASSET_CAP,
    ASSET_CARRIED_SALARY,
    ASSET_CASH,
    ASSET_COVERAGE,
    ASSET_IFA,
    ASSET_PLAYER,
    IL_DESTINATION_CODE,
    SIGNING_CODES,
)

OPEN_STATUSES = (
    models.TransactionProposal.DRAFT,
    models.TransactionProposal.PROPOSED,
    models.TransactionProposal.AWAITING,
    models.TransactionProposal.AGREED,
)

# A player in one of these filings is leaving the club if the proposal clears.
# The phrase is the hover title. The mark is the two or three letters on the row.
DEPARTURE_KINDS = {
    "trade": "Pending trade",
    "release": "Pending release",
    "contract_amnesty": "Pending contract amnesty",
    "non_tender": "Pending non-tender",
    "waiver_request_outright": "Pending outright waivers",
    "waiver_request_trade": "Pending trade waivers",
    "waiver_request_rule5": "Pending Rule 5 waivers",
    "foreign_place": "Pending foreign list",
    "retirement": "Pending retirement",
    "death": "Pending removal",
}

DEPARTURE_MARKS = {
    "trade": "tr",
    "release": "rel",
    "contract_amnesty": "amn",
    "non_tender": "nt",
    "waiver_request_outright": "ow",
    "waiver_request_trade": "tw",
    "waiver_request_rule5": "r5",
    "foreign_place": "fl",
    "retirement": "ret",
    "death": "dth",
}

FORTY_MAN_ADDS = {"purchase_contract", "mlb_signing", "in_season_fa"}
FORTY_MAN_DROPS = {
    "release",
    "contract_amnesty",
    "non_tender",
    "retirement",
    "death",
    "foreign_place",
    "waiver_request_outright",
}


def open_proposals():
    return list(
        models.TransactionProposal.objects.filter(status__in=OPEN_STATUSES)
        .select_related("originating_team")
        .prefetch_related("assets__player", "assets__from_team", "assets__to_team")
    )


def _signing_cap_hit(assets, contract_terms):
    if isinstance(contract_terms, dict) and contract_terms.get("total"):
        return int(contract_terms["total"])
    for asset in assets:
        terms = asset.get("contract_terms") or {}
        if isinstance(terms, dict) and terms.get("total"):
            return int(terms["total"])
        if asset.get("amount"):
            return int(asset["amount"])
    return 0


def _current_salary(player, team):
    """This year's salary, or zero when that year is not on file.

    The proposals list asks for this on every open release, nontender, and
    purchase while it builds the page. Read the amount alone. A declined
    option year does not count.
    """
    contract_id = (
        models.Contract.objects.filter(player=player, team=team)
        .values_list("pk", flat=True)
        .first()
    )
    if not contract_id:
        return 0
    amount = (
        models.ContractYear.objects.filter(
            contract_id=contract_id,
            year=models.LeagueSettings.year(),
            declined=False,
        )
        .values_list("amount", flat=True)
        .first()
    )
    return amount or 0


def has_league_year_salary(player, team):
    """Whether he has a league-year contract year with this club.

    A declined year counts: the club decided that year, so a purchase must
    not write a second one over it.
    """
    return models.ContractYear.objects.filter(
        contract__player=player,
        contract__team=team,
        year=models.LeagueSettings.year(),
    ).exists()


def purchase_salary(player, team):
    """What a purchase adds to the cap: his league-year salary.

    A minor leaguer with no league-year salary on file is purchased at the
    league minimum (2027: $780,000).
    """
    if has_league_year_salary(player, team):
        return _current_salary(player, team)
    from npl.offseason.outrights import minimum_salary

    minimum, _source = minimum_salary()
    return minimum or 0


def money_moves(code, team, assets, contract_terms=None):
    """Dollar moves as (team_id, field, delta). Field is cash, cap, or ifa."""
    moves = []
    for asset in assets:
        amount = asset.get("amount")
        if not amount:
            continue
        amount = int(amount)
        kind = asset.get("asset_type")
        origin = asset.get("from_team")
        dest = asset.get("to_team")
        if kind == ASSET_CASH:
            if origin is not None:
                moves.append((origin.id, "cash", -amount))
            if dest is not None:
                moves.append((dest.id, "cash", amount))
        elif kind == ASSET_IFA:
            if origin is not None:
                moves.append((origin.id, "ifa", -amount))
            if dest is not None:
                moves.append((dest.id, "ifa", amount))
        elif kind == ASSET_CAP:
            if origin is not None:
                moves.append((origin.id, "cap", -amount))
            if dest is not None:
                moves.append((dest.id, "cap", amount))
        elif kind == ASSET_CARRIED_SALARY:
            if origin is not None:
                moves.append((origin.id, "cap", amount))
            if dest is not None:
                moves.append((dest.id, "cap", -amount))
        elif kind == ASSET_COVERAGE:
            # The sending club pays the salary. The receiving club is relieved.
            if origin is not None:
                moves.append((origin.id, "cap", -amount))
            if dest is not None:
                moves.append((dest.id, "cap", amount))
    if code == "trade":
        for asset in assets:
            if asset.get("asset_type") != ASSET_PLAYER:
                continue
            moves.extend(_player_coverage_moves(asset))
            moves.extend(_traveling_credit_moves(asset))
    if code in SIGNING_CODES and code != "ifa_signing":
        hit = _signing_cap_hit(assets, contract_terms)
        if hit and team is not None:
            moves.append((team.id, "cap", -hit))
    if code == "ifa_signing":
        bonus = _signing_cap_hit(assets, contract_terms)
        if bonus and team is not None:
            moves.append((team.id, "ifa", -bonus))
    # Purchasing a minor-league contract brings that salary onto the cap.
    # He is already on the club, so this is the first time the salary counts.
    if code == "purchase_contract" and team is not None:
        for asset in assets:
            player = asset.get("player")
            if player is None:
                continue
            salary = purchase_salary(player, team)
            if salary:
                moves.append((team.id, "cap", -salary))
    # A nontender and an amnesty take the salary off the books. Amnesty
    # does not add a penalty on top of voiding the contract. A nontender
    # absolves the salary the same way: the obligation returns to cap space,
    # and there is no cash charge. NPL Rules 8.4.2.
    # A release frees only what is not guaranteed: guaranteed salary stays on
    # the payroll and an option buyout comes out of cash (8.4.1.1).
    if code in ("release", "contract_amnesty", "non_tender") and team is not None:
        for asset in assets:
            player = asset.get("player")
            if player is None:
                continue
            salary = _current_salary(player, team)
            if code == "release":
                from npl.transactions.league_moves import league_year_release_charge, release_obligations

                salary -= league_year_release_charge(player, team)
                buyout = sum(
                    -amount
                    for _year, book, _label, amount, *_rest in release_obligations(player, team)
                    if book == models.ClubLedgerEntry.CASH
                )
                if buyout:
                    moves.append((team.id, "cash", -buyout))
            if salary:
                moves.append((team.id, "cap", salary))
    # Declining the league-year option returns that amount to cap space
    # and debits the buyout from cash, once per contract.
    if code == "decline_option" and team is not None:
        from npl.transactions.declines import buyout_debit_for_decline, cap_relief_for_decline

        for asset in assets:
            player = asset.get("player")
            if player is None:
                continue
            salary = cap_relief_for_decline(player, team)
            if salary:
                moves.append((team.id, "cap", salary))
            buyout = buyout_debit_for_decline(player, team)
            if buyout:
                moves.append((team.id, "cash", -buyout))
    return moves


def _payer_id(value):
    if hasattr(value, "pk"):
        return value.pk
    return int(value)


def _player_coverage_moves(asset):
    """Move this year's salary off the sender's cap and onto whoever covers it.

    The salary is on the sender's books today. What he keeps paying stays there.
    The rest leaves his cap and hits the club that covers it.
    """
    origin = asset.get("from_team")
    terms = asset.get("contract_terms") or {}
    if origin is None or not isinstance(terms, dict):
        return []
    moves = []
    for row in terms.get("coverage") or []:
        try:
            year = int(row.get("year"))
        except (TypeError, ValueError):
            continue
        if year != models.LeagueSettings.year():
            continue
        salary = int(row.get("salary") or 0)
        if not salary:
            continue
        paid_by_sender = 0
        for payer in row.get("payers") or []:
            try:
                team_id = _payer_id(payer.get("team"))
                dollars = int(payer.get("amount") or 0)
            except (TypeError, ValueError):
                continue
            if team_id == origin.id:
                paid_by_sender += dollars
            elif dollars:
                moves.append((team_id, "cap", -dollars))
        relief = salary - paid_by_sender
        if relief:
            moves.append((origin.id, "cap", relief))
    return moves


def _traveling_credit_moves(asset):
    """A carried-salary credit the sender holds for him goes with him (this year's)."""
    from npl.payroll import player_credits

    player = asset.get("player")
    origin = asset.get("from_team")
    dest = asset.get("to_team")
    if player is None or origin is None or dest is None or player.team_id != origin.id:
        return []
    year = models.LeagueSettings.year()
    moves = []
    for entry in player_credits(player, origin.id, year):
        if entry.year != year:
            continue
        # The credit lowered the sender's payroll; it now lowers the receiver's.
        moves.append((origin.id, "cap", entry.amount))
        moves.append((dest.id, "cap", -entry.amount))
    return moves


def _listed_code(code, contract_terms):
    """The injured-list kind a move lands on. Other filings keep their own code."""
    if code != "il_move" or not isinstance(contract_terms, dict):
        return code
    key = str(contract_terms.get("il_destination") or "").strip()
    return IL_DESTINATION_CODE.get(key, code)


def forty_man_delta(code, team, assets, contract_terms=None):
    """How this filing would change the club's 40-man count."""
    delta = 0
    listed = _listed_code(code, contract_terms)
    if code in FORTY_MAN_ADDS:
        players = [
            asset.get("player")
            for asset in assets
            if asset.get("asset_type") == "player" and asset.get("player") is not None
        ]
        if not players:
            delta += 1
        for player in players:
            if not player.roster_40man or player.team_id != team.id:
                delta += 1
    if listed == "il_eos":
        for asset in assets:
            player = asset.get("player")
            if (
                player is not None
                and player.roster_40man
                and not player.roster_eosIL
                and player.team_id == team.id
            ):
                delta -= 1
    if listed in {"il_7", "il_56", "il_covid", "il_activate"} or code == "il_activate":
        for asset in assets:
            player = asset.get("player")
            if (
                player is not None
                and not player.roster_40man
                and player.team_id == team.id
            ):
                delta += 1
    if code in FORTY_MAN_DROPS:
        for asset in assets:
            player = asset.get("player")
            if player is not None and player.roster_40man and player.team_id == team.id:
                delta -= 1
    if code == "decline_option":
        from npl.transactions.declines import decline_leaves_roster

        for asset in assets:
            player = asset.get("player")
            if player is None or not player.roster_40man or player.team_id != team.id:
                continue
            if decline_leaves_roster(player, team):
                delta -= 1
    # A restricted-list player may not have roster_40man set; nontender still removes him.
    if code == "non_tender":
        for asset in assets:
            player = asset.get("player")
            if player is None or player.team_id != team.id or player.roster_40man:
                continue
            if player.roster_restricted or player.roster_outrighted:
                delta -= 1
    if code == "trade":
        for asset in assets:
            if asset.get("asset_type") != ASSET_PLAYER:
                continue
            player = asset.get("player")
            if player is None or not player.roster_40man:
                continue
            origin = asset.get("from_team")
            dest = asset.get("to_team")
            if origin is not None and origin.id == team.id:
                delta -= 1
            if dest is not None and dest.id == team.id and player.team_id != team.id:
                delta += 1
    return delta


def _blank_money():
    return {"cash": 0, "cap": 0, "ifa": 0}


def money_for_teams(proposals):
    """team id -> cash/cap/ifa deltas from every open proposal."""
    totals = {}
    for proposal in proposals:
        for team_id, field, delta in money_moves(
            proposal.kind,
            proposal.originating_team,
            [_asset_dict(asset) for asset in proposal.assets.all()],
            proposal.contract_terms,
        ):
            bucket = totals.setdefault(team_id, _blank_money())
            bucket[field] += delta
    return totals


def hints_for_team(team, proposals):
    """player id -> the open proposal that would take him off this club."""
    hints = {}
    for proposal in proposals:
        if proposal.kind not in DEPARTURE_KINDS:
            continue
        for asset in proposal.assets.all():
            if asset.asset_type != ASSET_PLAYER:
                continue
            player = asset.player
            if player is None or player.team_id != team.id:
                continue
            origin = asset.from_team
            if proposal.kind == "trade" and (origin is None or origin.id != team.id):
                continue
            if player.pk in hints:
                continue
            hints[player.pk] = {
                "proposal_id": proposal.id,
                "label": DEPARTURE_KINDS[proposal.kind],
                "mark": DEPARTURE_MARKS[proposal.kind],
                "url": f"/transactions/proposals/{proposal.id}/",
            }
    return hints


def annotate_players(players, hints):
    marked = list(players)
    for player in marked:
        hint = hints.get(player.pk)
        if hint:
            player.pending_hint = hint
    return marked


def _asset_dict(asset):
    return {
        "asset_type": asset.asset_type,
        "player": asset.player,
        "from_team": asset.from_team,
        "to_team": asset.to_team,
        "amount": asset.amount,
        "contract_terms": asset.contract_terms,
    }


def attach_money(team, totals):
    """Set pending_* attributes used by the team cards and the club page."""
    bucket = totals.get(team.id) or _blank_money()
    team.pending_cash_delta = bucket["cash"] or None
    team.pending_cap_delta = bucket["cap"] or None
    team.pending_ifa_delta = bucket["ifa"] or None
    team.pending_cash_after = None if team.cash is None or not bucket["cash"] else team.cash + bucket["cash"]
    team.pending_cap_after = None if team.cap_space is None or not bucket["cap"] else team.cap_space + bucket["cap"]
    team.pending_ifa_after = None if team.ifa is None or not bucket["ifa"] else team.ifa + bucket["ifa"]
    return team
