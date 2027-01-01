"""Reject filings that the roster, the books, or the published rules cannot support.

Directors still judge close calls. These checks stop filings that are already
false, and filings that miss a rule in section 8 of the NPL Rules. Each of
those messages names the section.
"""

import datetime
import re
from decimal import Decimal, InvalidOperation

from django.utils import timezone

from npl import models
from npl.payroll import refresh_books
from npl.transactions.catalog import SIGNING_CODES
from npl.service_time import has_five_plus_service, mark_five_plus
from npl.sheetload import (
    ARBITRATION,
    CLUB_OPTION,
    GUARANTEED,
    OPTION_CLASSES,
    PLAYER_OPTION,
    PRE_ARB_0,
    PRE_ARB_1,
    PRE_ARB_2,
    VESTING_OPTION,
    cash_is_overdrawn,
    settle_books,
)
from npl.transactions.catalog import IL_DESTINATION_CODE
from npl.transactions.coverage import iter_payer_ids, problems_for_trade
from npl.transactions.pending import (
    FORTY_MAN_ADDS,
    FORTY_MAN_DROPS,
    forty_man_delta,
    money_moves,
    open_proposals,
)
MUST_BE_ON_CLUB = {
    "il_7",
    "il_56",
    "il_eos",
    "il_covid",
    "il_move",
    "il_activate",
    "in_limbo",
    "option_minors",
    "recall_option",
    "purchase_contract",
    "release",
    "contract_amnesty",
    "non_tender",
    "decline_option",
    "exercise_option",
    "restricted_place",
    "restricted_activate",
    "foreign_place",
    "foreign_reinstate",
    "retirement",
    "death",
    "waiver_request_outright",
    "waiver_request_trade",
    "waiver_request_rule5",
    "extension",
}

FREE_AGENT_SIGNINGS = {"mlb_signing", "in_season_fa", "minor_signing", "ifa_signing"}

# Sections 5.1 and 5.3. An extension is guaranteed salary and cannot be nontendered.
TENDER_CLASSES = {ARBITRATION, PRE_ARB_0, PRE_ARB_1, PRE_ARB_2}

IL_ALREADY = {
    "il_7": "roster_7dayIL",
    "il_56": "roster_56dayIL",
    "il_eos": "roster_eosIL",
}

DISPOSING_KINDS = MUST_BE_ON_CLUB | {"trade"}


def evaluate(team, code, assets, contract_terms=None, proposal_id=None, effective_date=None, notes=""):
    """Return human-readable problems. An empty list means the filing can be stored."""
    problems = []
    if code == "trade":
        players = [
            asset.get("player")
            for asset in assets
            if asset.get("asset_type") == "player" and asset.get("player") is not None
        ]
        club_ids = {club.pk for club in _trade_clubs(team, assets)}
        for asset in assets:
            club_ids.update(iter_payer_ids(asset))
        problems.extend(problems_for_trade(assets, club_ids))
    else:
        players = [asset.get("player") for asset in assets if asset.get("player") is not None]
    on_date = effective_date or timezone.localdate()
    problems.extend(_players_on_club(team, code, assets, players))
    problems.extend(_contract_locks(code, players))
    problems.extend(_roster_state(team, code, players, contract_terms))
    problems.extend(_published_rules(team, code, assets, players, on_date, contract_terms, notes))
    problems.extend(_already_pending(team, code, players, proposal_id))
    problems.extend(_money(team, code, assets, contract_terms, proposal_id))
    if code != "trade":
        # A trade over the 40-man limit is a warning, not a block: clubs trade
        # first and then fix their rosters (see roster_warnings).
        problems.extend(_forty_man(team, code, assets, proposal_id, contract_terms))
    if code == "trade":
        for club in _trade_clubs(team, assets):
            if club.pk == team.pk:
                continue
            leaving = [
                asset.get("player")
                for asset in assets
                if asset.get("asset_type") == "player"
                and asset.get("player") is not None
                and asset.get("from_team") is not None
                and asset["from_team"].pk == club.pk
            ]
            problems.extend(_already_pending(club, code, leaving, proposal_id))
            problems.extend(_money(club, code, assets, contract_terms, proposal_id))
    return problems


def roster_warnings(team, code, assets, contract_terms=None, proposal_id=None):
    """Roster limits a filing would break without blocking it.

    Only trades. A club may trade itself over the 40-man and then has to
    get back to 40 by waiving, releasing or reclassifying players. Every
    other filing over the limit is still refused by ``evaluate``.
    """
    if code != "trade":
        return []
    warnings = []
    for club in _trade_clubs(team, assets):
        net = _forty_man_net(club, code, assets, proposal_id, contract_terms)
        if net is None or net <= 40:
            continue
        extra = net - 40
        them = "a player" if extra == 1 else f"{extra} players"
        warnings.append(
            f"This trade would put {club.short_name} at {net} players on the 40-man, over the limit of 40. "
            f"{club.short_name} must remove {them} before the roster deadline."
        )
    return warnings


def _trade_clubs(team, assets):
    clubs = {team.pk: team}
    for asset in assets:
        for key in ("from_team", "to_team"):
            club = asset.get(key)
            if club is not None:
                clubs[club.pk] = club
    return list(clubs.values())


def assert_legal(team, code, assets, contract_terms=None, proposal_id=None, effective_date=None, notes=""):
    from npl.transactions.service import TransactionError

    problems = evaluate(
        team,
        code,
        assets,
        contract_terms=contract_terms,
        proposal_id=proposal_id,
        effective_date=effective_date,
        notes=notes,
    )
    if problems:
        raise TransactionError(" ".join(problems))


def _players_on_club(team, code, assets, players):
    problems = []
    if code in FREE_AGENT_SIGNINGS:
        for player in players:
            if player.team_id:
                club = player.team.short_name if player.team_id else "another club"
                problems.append(f"{player.name} is already on {club}. A signing is for a free agent.")
    if code == "extension":
        for player in players:
            if player.team_id != team.id:
                problems.append(f"{player.name} is not under contract to {team.short_name}.")
    if code == "trade":
        for asset in assets:
            if asset.get("asset_type") != "player":
                continue
            player = asset.get("player")
            if player is None:
                continue
            origin = asset.get("from_team") or team
            if player.team_id and player.team_id != origin.id:
                problems.append(f"{player.name} is not on {origin.short_name}.")
    if code in MUST_BE_ON_CLUB and code != "extension":
        if (
            code
            in {
                "release",
                "contract_amnesty",
                "non_tender",
                "decline_option",
                "exercise_option",
                "retirement",
                "death",
                "option_minors",
                "recall_option",
                "purchase_contract",
            }
            and not players
        ):
            problems.append("Name the player.")
        for player in players:
            if player.team_id != team.id:
                problems.append(f"{player.name} is not on {team.short_name}.")
    if code == "rule4_draft":
        for player in players:
            if player.team_id:
                problems.append(f"{player.name} is already on a club.")
    return problems


def _il_destination(contract_terms):
    if not isinstance(contract_terms, dict):
        return ""
    return str(contract_terms.get("il_destination") or "").strip()


def _roster_state(team, code, players, contract_terms=None):
    problems = []
    for player in players:
        if player.team_id != team.id and code not in FREE_AGENT_SIGNINGS | {"trade", "rule4_draft", "rule5_draft"}:
            continue
        if code == "option_minors":
            if not player.roster_40man:
                problems.append(
                    f"{player.name} is not on the 40-man, so he cannot be optioned. NPL Rules 8.3.1."
                )
            elif player.options is not None and player.options >= 99:
                problems.append(
                    f"{player.name} is a veteran and cannot be optioned. The only assignment to the minors is outright waivers. NPL Rules 8.3.3."
                )
            elif _options_left(player) <= 0 and _on_active_roster(player):
                problems.append(
                    f"{player.name} has no options left and is on the active roster. The only assignment to the minors is outright waivers. NPL Rules 8.3.3."
                )
            elif player.roster_tripleA_option:
                problems.append(f"{player.name} is already on option. NPL Rules 8.3.1.")
        elif code == "recall_option":
            if not player.roster_tripleA_option:
                problems.append(f"{player.name} is not on optional assignment.")
        elif code == "purchase_contract":
            if player.roster_40man:
                problems.append(f"{player.name} is already on the 40-man.")
        elif code in IL_ALREADY and getattr(player, IL_ALREADY[code], False):
            problems.append(f"{player.name} is already on that injured list.")
        elif code == "il_activate" and not _on_il(player):
            problems.append(f"{player.name} is not on an injured list.")
        elif code == "il_move" and not _on_il(player):
            problems.append(f"{player.name} is not on an injured list to move.")
        elif code == "il_move":
            flag = IL_ALREADY.get(IL_DESTINATION_CODE.get(_il_destination(contract_terms), ""))
            if flag and getattr(player, flag, False):
                problems.append(f"{player.name} is already on that injured list.")
        elif code in {"il_7", "il_56", "il_eos", "il_covid"} and not (
            player.roster_40man or _on_il(player)
        ):
            problems.append(f"{player.name} has to be on the 40-man or an injured list.")
        elif code == "restricted_activate" and not player.roster_restricted:
            problems.append(f"{player.name} is not on the restricted list.")
        elif code == "restricted_place" and player.roster_restricted:
            problems.append(f"{player.name} is already on the restricted list.")
        elif code == "foreign_reinstate" and not player.roster_foreign:
            problems.append(f"{player.name} is not on the foreign list.")
    return problems


def _already_pending(team, code, players, proposal_id):
    if code not in DISPOSING_KINDS or not players:
        return []
    wanted = {player.pk for player in players}
    problems = []
    for proposal in open_proposals():
        if proposal_id and proposal.id == proposal_id:
            continue
        if proposal.kind not in DISPOSING_KINDS and proposal.kind != "trade":
            continue
        for asset in proposal.assets.all():
            if asset.asset_type != "player" or asset.player_id not in wanted:
                continue
            if proposal.kind == "trade" and asset.from_team_id not in {None, team.id}:
                continue
            name = asset.player.name if asset.player_id else "That player"
            problems.append(
                f"{name} is already in proposal #{proposal.id} ({proposal.kind_label}), which has not been processed."
            )
            wanted.discard(asset.player_id)
    return problems


def _money(team, code, assets, contract_terms, proposal_id):
    pending = {"cash": 0, "cap": 0, "ifa": 0}
    for proposal in open_proposals():
        if proposal_id and proposal.id == proposal_id:
            continue
        for team_id, field, delta in money_moves(
            proposal.kind,
            proposal.originating_team,
            [
                {
                    "asset_type": asset.asset_type,
                    "player": asset.player,
                    "from_team": asset.from_team,
                    "to_team": asset.to_team,
                    "amount": asset.amount,
                    "contract_terms": asset.contract_terms,
                }
                for asset in proposal.assets.all()
            ],
            proposal.contract_terms,
        ):
            if team_id == team.id:
                pending[field] += delta
    incoming = {"cash": 0, "cap": 0, "ifa": 0}
    for team_id, field, delta in money_moves(code, team, assets, contract_terms):
        if team_id == team.id:
            incoming[field] += delta
    problems = []
    if team.ifa is not None and team.ifa + pending["ifa"] + incoming["ifa"] < 0:
        short = abs(team.ifa + pending["ifa"] + incoming["ifa"])
        problems.append(
            f"This would leave {team.short_name} ${short:,} short of IFA pool space after other pending proposals. NPL Rules 8.7.4."
        )
    cap_delta = pending["cap"] + incoming["cap"]
    cash_delta = pending["cash"] + incoming["cash"]
    refresh_books(team)
    if team.cap_space is not None and team.cash is not None:
        settled = settle_books(team.cap_space, team.cash, cap_delta, cash_delta)
        if cash_is_overdrawn(team.cash, settled["cash_after"]):
            if settled["luxury_tax"]:
                problems.append(
                    f"This would put {team.short_name} ${abs(settled['cap_after']):,} over the cap. "
                    f"The luxury tax is paid 1:1 from cash reserves and would overdraw cash by ${abs(settled['cash_after']):,}."
                )
            else:
                problems.append(
                    f"This would leave {team.short_name} ${abs(settled['cash_after']):,} short of cash after other pending proposals. NPL Rules 8.7.5.1."
                )
    elif team.cash is not None and cash_is_overdrawn(team.cash, team.cash + cash_delta):
        problems.append(
            f"This would leave {team.short_name} ${abs(team.cash + cash_delta):,} short of cash after other pending proposals. NPL Rules 8.7.5.1."
        )
    return problems


def _contract_locks(code, players):
    """Offseason signings and unresolved options cannot be traded yet."""
    if code != "trade":
        return []
    problems = []
    season_year = models.LeagueSettings.year()
    locked_until = datetime.date(season_year, 6, 1)
    today = timezone.localdate()
    for player in players:
        if player.offseason_fa and today < locked_until:
            problems.append(
                f"{player.name} signed as an offseason free agent and cannot be traded until June 1."
            )
        current = models.ContractYear.objects.filter(
            contract__player=player,
            contract__team_id=player.team_id,
            year=season_year,
            salary_class__in=OPTION_CLASSES,
            declined=False,
        ).first()
        if current is not None:
            problems.append(
                f"{player.name} has an unresolved {current.salary_label.lower()} for {season_year} and cannot be traded until it is exercised or declined."
            )
    return problems


def _forty_man(team, code, assets, proposal_id, contract_terms=None):
    net = _forty_man_net(team, code, assets, proposal_id, contract_terms)
    if net is not None and net > 40:
        return [f"This would put {team.short_name} at {net} players on the 40-man. The limit is 40."]
    return []


def _forty_man_net(team, code, assets, proposal_id, contract_terms=None):
    """The club's 40-man count after this filing and the open ones, or None when it adds nobody."""
    il_codes = {"il_7", "il_56", "il_eos", "il_covid", "il_move", "il_activate"}
    if code not in FORTY_MAN_ADDS | FORTY_MAN_DROPS | {"trade"} | il_codes:
        return None
    current = models.Player.objects.filter(team=team, roster_40man=True).count()
    pending = 0
    for proposal in open_proposals():
        if proposal_id and proposal.id == proposal_id:
            continue
        if proposal.originating_team_id != team.id and proposal.kind != "trade":
            continue
        pending += forty_man_delta(
            proposal.kind,
            team,
            [
                {
                    "asset_type": asset.asset_type,
                    "player": asset.player,
                    "from_team": asset.from_team,
                    "to_team": asset.to_team,
                }
                for asset in proposal.assets.all()
            ],
            contract_terms=proposal.contract_terms,
        )
    delta = forty_man_delta(code, team, assets, contract_terms=contract_terms)
    net = current + pending + delta
    # Removals (non-tender, release, outright waiver, end-of-season IL) are how a club gets back to 40.
    # A move or a return that leaves the 40-man count alone is not a new add.
    if delta <= 0 and code in {"il_7", "il_56", "il_eos", "il_covid", "il_move", "il_activate"}:
        return None
    if delta < 0:
        return None
    return net


def _options_left(player):
    # A blank sheet cell is stored as None. That prospect still has the
    # three option years a new roster player starts with.
    if player.options is None:
        return 3
    if player.options >= 99:
        return 0
    return player.options


def _on_il(player):
    return bool(player.roster_7dayIL or player.roster_56dayIL or player.roster_eosIL)


def _on_active_roster(player):
    """On the active major-league roster, rather than already in the minors."""
    if not player.roster_40man:
        return False
    return not (
        player.roster_tripleA
        or player.roster_tripleA_option
        or player.roster_doubleA
        or player.roster_singleA
        or player.roster_nonroster
    )


def _major_league_contract(player):
    """A player who cannot be dealt after the July 31 deadline. NPL Rules 8.7.2."""
    if player.roster_foreign or player.roster_retired:
        return False
    if player.roster_doubleA or player.roster_singleA or player.roster_nonroster:
        return False
    if player.roster_tripleA and not player.roster_40man and not player.roster_tripleA_option:
        return False
    return bool(
        player.roster_40man
        or player.roster_tripleA_option
        or player.roster_outrighted
        or _on_il(player)
    )


_CITATION = re.compile(r"https?://\S+", re.IGNORECASE)


def _has_citation(contract_terms, assets, notes=""):
    parts = [notes or ""]
    if isinstance(contract_terms, dict):
        parts.append(str(contract_terms.get("source_url") or ""))
        parts.append(str(contract_terms.get("text") or ""))
    for asset in assets:
        parts.append(str(asset.get("notes") or ""))
        terms = asset.get("contract_terms") or {}
        if isinstance(terms, dict):
            parts.append(str(terms.get("source_url") or ""))
    return _CITATION.search(" ".join(parts)) is not None


def _published_rules(team, code, assets, players, on_date, contract_terms=None, notes=""):
    """Section 8 checks that do not depend on a director's judgment."""
    problems = []
    destination = IL_DESTINATION_CODE.get(_il_destination(contract_terms), "") if code == "il_move" else ""
    if code == "il_move" and any(_on_il(player) for player in players) and not destination:
        problems.append("Choose the injured list he is moving to.")
    listed = destination or code
    if listed == "il_eos" and not _has_citation(contract_terms, assets, notes):
        problems.append(
            "End-of-season IL needs a note with a URL explaining why this player will not return this season."
        )
    if code == "foreign_place" and not _has_citation(contract_terms, assets, notes):
        problems.append(
            "A foreign-list assignment needs a note with a URL showing the player is playing in a foreign league."
        )
    problems.extend(_calendar_rules(code, players, on_date))
    problems.extend(_trade_asset_rules(assets, on_date))
    if listed == "il_56":
        count = models.Player.objects.filter(team=team, roster_40man=True).count()
        if count != 40:
            problems.append(
                f"A player may not be placed on the 56-day IL unless the 40-man contains 40 players. {team.short_name} has {count}. NPL Rules 8.2.1."
            )
    if code == "il_activate":
        for player in players:
            if player.roster_eosIL and on_date.month in range(3, 10):
                problems.append(
                    f"{player.name} is on the end-of-season IL and cannot be activated for the rest of the season. NPL Rules 8.2.1."
                )
    if code == "waiver_request_outright":
        for player in players:
            if not player.roster_40man:
                problems.append(
                    f"{player.name} is not on the 40-man. Outright waivers remove a player from the 40-man. NPL Rules 8.8.2.1."
                )
            elif has_five_plus_service(player):
                mark_five_plus(player)
                if player.pk and player.five_plus_service:
                    player.save(update_fields=["five_plus_service", "last_modified"])
                problems.append(
                    f"{player.name} has five or more years of service and will not accept an outright assignment. "
                    "Release him or send him through Triple-A. He elects free agency at the end of the year."
                )
    if code == "foreign_place":
        for player in players:
            if not _major_league_contract(player):
                problems.append(
                    f"{player.name} is on a minor-league contract. He stays on the 85-man unless he is released. NPL Rules 8.1.2."
                )
    if code == "option_minors":
        for player in players:
            if _on_il(player):
                problems.append(
                    f"{player.name} is on the injured list and cannot be sent to the minors. NPL Rules 8.2."
                )
    if code == "non_tender":
        problems.extend(_nontender_contract(team, players))
    if code == "decline_option":
        problems.extend(_decline_option(team, players))
    if code == "exercise_option":
        problems.extend(_exercise_option(team, players))
    if code == "rule5_draft":
        forty = models.Player.objects.filter(team=team, roster_40man=True).count()
        if forty >= 40:
            problems.append(
                f"{team.short_name} has a full 40-man and cannot make a Rule 5 selection. NPL Rules 8.6.4."
            )
        rostered = models.Player.objects.filter(team=team).count()
        if rostered >= 85:
            problems.append(
                f"{team.short_name} has a full 85-man and cannot make a Rule 5 selection. NPL Rules 8.6.4."
            )
    if code == "trade":
        for asset in assets:
            if asset.get("asset_type") != "carried_salary":
                continue
            giver = asset.get("from_team") or team
            refresh_books(giver)
            amount = asset.get("amount") or 0
            if giver.carried_salary is not None and amount > giver.carried_salary:
                problems.append(
                    f"{giver.short_name} does not have ${amount:,} of carried salary on the books. NPL Rules 8.7.5.2.4."
                )
    return problems


def open_option_year(player, team):
    """The earliest club, player, or vesting option this club has not declined."""
    if player is None or team is None:
        return None
    return _open_year(player, team, OPTION_CLASSES)


def open_club_option_year(player, team):
    """The earliest club option this club has not declined."""
    if player is None or team is None:
        return None
    return _open_year(player, team, (CLUB_OPTION,))


def _open_year(player, team, salary_classes):
    return (
        models.ContractYear.objects.filter(
            contract__player=player,
            contract__team_id=team.id,
            year__gte=models.LeagueSettings.year(),
            salary_class__in=salary_classes,
            declined=False,
        )
        .select_related("contract")
        .order_by("year")
        .first()
    )


def _decline_option(team, players):
    """A decline needs an open club option. A missed vest is one. A player option is not."""
    return _club_option_filing(team, players, "decline")


def _exercise_option(team, players):
    """An exercise locks a club option. A missed vest is one. A player option is not."""
    return _club_option_filing(team, players, "exercise")


def _club_option_filing(team, players, verb):
    """Shared gate for decline and exercise.

    A vest marked met is locked as salary before the filing is refused.
    A vest with no result stays vesting and is refused. A missed vest has
    already become a club option.
    """
    from npl.transactions.vesting import MET, settle_known_vests, vest_result

    met = set()
    for player in players:
        if player.team_id != team.id:
            continue
        vesting = _open_year(player, team, (VESTING_OPTION,))
        if vesting is not None and vest_result(vesting.contract.notes) == MET:
            met.add(player.mlb_id)
    settle_known_vests(team)
    problems = []
    for player in players:
        if player.team_id != team.id:
            continue
        if player.mlb_id in met:
            problems.append(f"{player.name}'s vest was met, so that year is locked as salary.")
            continue
        if open_club_option_year(player, team) is not None:
            continue
        if _open_year(player, team, (PLAYER_OPTION,)) is not None:
            problems.append(
                f"{player.name} has a player option. The club does not {verb} it. "
                "He is posted with the qualifying-offer free agents."
            )
            continue
        vesting = _open_year(player, team, (VESTING_OPTION,))
        if vesting is not None and vest_result(vesting.contract.notes) is None:
            problems.append(
                f"{player.name}'s vesting terms are not marked, so the year is not a club option yet."
            )
            continue
        problems.append(f"{player.name} does not have a club option to {verb}.")
    return problems


def _nontender_contract(team, players):
    """Arbitration and pre-arbitration only. A later guaranteed year stays.

    NPL Rules 8.4.2, 5.1, 5.3, and 7.1. The league-year column is the season
    that just ended. A one-year guarantee for that season, including an
    in-season free-agent deal, does not cover the contract being tendered.
    A guaranteed year after it is an extension. A renewal already written
    for a player on the foreign list is still that one-year tender. Missing
    contract years are left for directors.
    """
    problems = []
    season_year = models.LeagueSettings.year()
    for player in players:
        if not (player.roster_40man or player.roster_outrighted or player.roster_foreign):
            problems.append(
                f"{player.name} is not on the 40-man, assigned outright, or on the foreign list. "
                "A nontender is for an arbitration or pre-arbitration contract. NPL Rules 8.4.2."
            )
            continue
        years = list(
            models.ContractYear.objects.filter(
                contract__player=player,
                contract__team_id=team.id,
                year__gte=season_year,
            ).order_by("year")
        )
        if not years:
            continue
        if any(year.salary_class == GUARANTEED and year.year > season_year for year in years):
            problems.append(
                f"{player.name} has a guaranteed contract and cannot be nontendered. "
                "An extension is guaranteed salary. NPL Rules 8.4.2."
            )
            continue
        # Nothing is written for a later year. He is still under club control
        # for a tender, so the finished year's guarantee does not block it.
        if not any(year.year > season_year for year in years) and _under_tender_control(player):
            continue
        if any(year.salary_class == GUARANTEED for year in years):
            problems.append(
                f"{player.name} has a guaranteed contract and cannot be nontendered. "
                "An extension is guaranteed salary. NPL Rules 8.4.2."
            )
            continue
        earliest = years[0]
        if earliest.salary_class not in TENDER_CLASSES:
            label = earliest.salary_label or earliest.salary_class
            problems.append(
                f"{player.name} is not on an arbitration or pre-arbitration contract ({label}). "
                "NPL Rules 8.4.2."
            )
    return problems


def _under_tender_control(player):
    """Arbitration or pre-arbitration. Six years of service is free agency."""
    service = _service_years(player)
    if service is None:
        return False
    return service < 6


def _service_years(player):
    if player.service_time is not None:
        return Decimal(player.service_time)
    text = (player.mls_time or "").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def contract_signings_closed_reason():
    """Why a contract signing cannot be filed, or None when a director has opened them.

    That covers a free-agent deal, an IFA signing, and an offseason transaction.
    The offseason phase does not open these. A nontender still follows the phase.
    A calendar date is not the switch.
    """
    if models.LeagueSettings.signings_are_open():
        return None
    return (
        "Contract signings are closed. "
        "A director has to open them before a club can file a free-agent deal, an IFA signing, or an offseason transaction."
    )


def mlb_signing_closed_reason():
    return contract_signings_closed_reason()


def _calendar_rules(code, players, on_date):
    """Season phase is set by directors. Dates are not used for these gates."""
    del on_date
    phase = models.Season.league_phase()
    problems = []
    il_placement = {"il_7", "il_56", "il_eos", "il_covid", "il_move"}
    if code in il_placement and phase != models.Season.REGULAR:
        problems.append(
            "There is no injured list outside the regular season. NPL Rules 8.2."
        )
    if code == "option_minors" and phase != models.Season.REGULAR:
        problems.append(
            "Players may not be optioned in the postseason or the offseason. NPL Rules 8.3.2.1."
        )
    if code == "non_tender" and phase != models.Season.OFFSEASON:
        problems.append("Players can be nontendered in the offseason only. NPL Rules 8.4.2.")
    if code in ("decline_option", "exercise_option") and phase != models.Season.OFFSEASON:
        problems.append("An option can be declined or exercised in the offseason only.")
    if code in SIGNING_CODES:
        closed = contract_signings_closed_reason()
        if closed:
            problems.append(closed)
    if code == "purchase_contract" and not models.LeagueSettings.purchases_are_open():
        problems.append(
            "Contract purchases are closed. A director has to open them again."
        )
    if code == "qualifying_offer" and not models.LeagueSettings.option_decisions_are_open():
        problems.append(
            "Qualifying offers and option decisions are closed. A director has to open them again."
        )
    if code == "qualifying_offer":
        year = models.LeagueSettings.year()
        if models.QualifyingOfferAmount.amount_for(year) is None:
            problems.append(
                f"No qualifying offer amount is set for {year}. "
                "A director has to set it under Qualifying offer amounts before clubs can file one. NPL Rules 5.7.1.2."
            )
    if code == "trade" and phase == models.Season.POSTSEASON:
        for player in players:
            if _major_league_contract(player):
                problems.append(
                    f"{player.name} is on a major-league contract and cannot be traded in the postseason. NPL Rules 8.7.2."
                )
    return problems


def _trade_asset_rules(assets, on_date):
    problems = []
    for asset in assets:
        kind = asset.get("asset_type")
        label = asset.get("raw_label") or ""
        if kind == "draft_pick":
            years = [int(year) for year in re.findall(r"20\d{2}", label)]
            if any(year >= on_date.year + 2 for year in years):
                problems.append(
                    f"Only picks for the next upcoming draft may be dealt. NPL Rules 8.7.1. ({label})"
                )
        player = asset.get("player")
        if kind == "future_considerations" and player is not None and player.roster_40man:
            problems.append(
                f"{player.name} is on the 40-man. A player to be named later cannot be on the 40-man. NPL Rules 8.7.1."
            )
    return problems
