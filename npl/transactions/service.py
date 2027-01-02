"""Create and resolve transaction proposals.

Web forms, the JSON API, and MCP tools all call these functions.
Executing a proposal writes the historical Transaction ledger and applies
the roster and the cap. A non-tender, injured list (including a move
between lists and a return), option, purchase, recall, release, in-limbo
assignment, restricted list, decline option, and exercise option post when
the club files them. An MLB signing does not. Trades, signings, and waivers
stay with the directors. Declining an option marks that option year declined.
The salary figure stays written and does not count. He comes off the roster
unless a later guaranteed year still binds him. The buyout is debited from
cash. Exercising a club option locks that year as salary.
"""

import datetime
from decimal import Decimal

from django.utils import timezone

from npl import models
from npl.transactions.catalog import (
    ASSET_CAP,
    ASSET_CARRIED_SALARY,
    ASSET_CASH,
    ASSET_DRAFT_PICK,
    ASSET_FUTURE,
    ASSET_IFA,
    ASSET_LABELS,
    ASSET_PLAYER,
    ASSET_TYPES,
    AUTO_POST,
    FOREIGN_FORM_TO_CODE,
    FORM_TYPE_TO_CODE,
    IL_DESTINATION_LENGTH,
    IL_FORM_TO_CODE,
    KINDS,
    OFFSEASON_FORM_TO_CODE,
    SIGNING_CODES,
    WAIVER_FORM_TO_CODE,
    get_kind,
    rl_rules,
    sheet_asset_qualifier,
    sheet_asset_type,
)


class TransactionError(Exception):
    pass


def teams_for_user(user):
    if not getattr(user, "is_authenticated", False):
        return models.Team.objects.none()
    try:
        owner = user.owner
    except models.Owner.DoesNotExist:
        return models.Team.objects.none()
    return models.Team.objects.filter(owners=owner)


def _require_team(user, team):
    if team is None:
        raise TransactionError("Choose a team.")
    if not teams_for_user(user).filter(pk=team.pk).exists() and not getattr(user, "is_staff", False):
        raise TransactionError("You can only submit transactions for a team you own.")
    if hasattr(team, "can_transact") and not team.can_transact:
        raise TransactionError("This team is frozen until league fees are paid.")
    return team


def _resolve_team(value):
    """A club pk, abbreviation, or short name. Agents know abbreviations, not ids."""
    if value is None or value == "":
        return None
    if isinstance(value, models.Team):
        return value
    text = str(value).strip()
    if text.isdigit():
        found = models.Team.objects.filter(pk=int(text)).first()
        if found is not None:
            return found
    found = models.Team.objects.filter(abbreviation__iexact=text).first()
    if found is None:
        found = models.Team.objects.filter(short_name__iexact=text).first()
    if found is None:
        raise models.Team.DoesNotExist(f"No club matches {text}.")
    return found


def _default_team(user, team):
    """Use the account's only club when the filing does not name one."""
    if team not in (None, ""):
        return team
    clubs = list(teams_for_user(user))
    if len(clubs) == 1:
        return clubs[0]
    if not clubs:
        raise TransactionError("This account does not own a club.")
    labels = ", ".join(club.abbreviation or club.short_name or str(club.pk) for club in clubs)
    raise TransactionError(f"Name the club. This account owns {labels}.")


def _resolve_player(value):
    if value is None or value == "":
        return None
    if isinstance(value, models.Player):
        return value
    return models.Player.objects.get(mlb_id=str(value))


def next_processing_week(on_date=None):
    """Monday a filing made now, or at ``on_date``, is processed.

    The cutoff is Monday at 1:00 PM Eastern. Before it, the filing is on
    that Monday. At or after it, the filing is on the next Monday.
    """
    from npl.transactions.weeks import processing_monday

    return processing_monday(on_date)


def transaction_type_for(code):
    kind = get_kind(code)
    obj, _created = models.TransactionType.objects.get_or_create(
        code=code,
        defaults={
            "transaction_type": kind["label"],
            "category": kind["category"],
            "requires_agreement": kind["requires_agreement"],
            "requires_contract": kind["requires_contract"],
        },
    )
    return obj


def _terms_present(terms):
    if not terms:
        return False
    if not isinstance(terms, dict):
        return True
    return any(value not in (None, "", []) for value in terms.values())


def _check_draft_picks(normalized):
    """A traded pick has to belong to the club sending it and still be unused."""
    seen = set()
    for asset in normalized:
        pick = asset.get("draft_pick")
        if pick is None:
            continue
        if asset.get("asset_type") != ASSET_DRAFT_PICK:
            raise TransactionError(f"{pick.label} has to be sent as a draft_pick piece.")
        if pick.pk in seen:
            raise TransactionError(f"{pick.label} is in this trade twice.")
        seen.add(pick.pk)
        if pick.team_id != asset["from_team"].pk:
            holder = pick.team.short_name if pick.team_id else "no club"
            raise TransactionError(f"{pick.label} belongs to {holder}, so that club has to be the one sending it.")
        if pick.is_used:
            raise TransactionError(f"{pick.label} has already been used.")


def _normalize_asset(raw, originating_team, counterparty):
    if not isinstance(raw, dict):
        raise TransactionError("Each asset must be an object.")
    asset_type = raw.get("asset_type") or sheet_asset_type(raw.get("raw_label")) or ASSET_PLAYER
    if asset_type not in ASSET_TYPES:
        raise TransactionError(f"Unknown asset type: {asset_type}")
    player = _resolve_player(raw.get("player"))
    if player is None and raw.get("mlb_id"):
        player = models.Player.objects.filter(mlb_id=str(raw["mlb_id"])).first()
    draft_pick = raw.get("draft_pick")
    if draft_pick not in (None, "") and not isinstance(draft_pick, models.DraftPick):
        pick_id = draft_pick
        try:
            draft_pick = models.DraftPick.objects.filter(pk=int(pick_id)).first()
        except (TypeError, ValueError):
            draft_pick = None
        if draft_pick is None:
            raise TransactionError(f"Draft pick {pick_id} is not on the site. list_pick_inventory gives each pick's id.")
    elif draft_pick == "":
        draft_pick = None
    if draft_pick is not None:
        asset_type = raw.get("asset_type") or ASSET_DRAFT_PICK
    from_team = _resolve_team(raw.get("from_team")) if raw.get("from_team") else originating_team
    to_team = _resolve_team(raw.get("to_team")) if raw.get("to_team") else counterparty
    amount = raw.get("amount")
    if amount in ("", None):
        amount = None
    else:
        amount = int(amount)
    return {
        "asset_type": asset_type,
        "player": player,
        "draft_pick": draft_pick,
        "from_team": from_team,
        "to_team": to_team,
        "mlb_id": raw.get("mlb_id") or (player.mlb_id if player else None),
        "scoresheet_id": raw.get("scoresheet_id") or None,
        "raw_label": raw.get("raw_label") or (player.name if player else None) or (draft_pick.label if draft_pick else None),
        "qualifier": raw.get("qualifier") or sheet_asset_qualifier(raw.get("raw_label")) or "",
        "amount": amount,
        "contract_terms": raw.get("contract_terms") or None,
        "notes": raw.get("notes") or "",
    }


def _explicit_clubs(counterparty_team, counterparty_teams):
    values = []
    if counterparty_team not in (None, ""):
        values.append(counterparty_team)
    extra = counterparty_teams or []
    if isinstance(extra, (str, int)):
        extra = [extra]
    values.extend(extra)
    clubs = []
    seen = set()
    for value in values:
        club = _resolve_team(value)
        if club is None or club.pk in seen:
            continue
        seen.add(club.pk)
        clubs.append(club)
    return clubs


def _trade_parties(origin, explicit, assets):
    """Every club in the deal except the one that filed it."""
    parties = []
    seen = {origin.pk}

    def add(club):
        if club is None or club.pk in seen:
            return
        seen.add(club.pk)
        parties.append(club)

    for club in explicit:
        add(club)
    for asset in assets:
        add(asset.get("from_team"))
        add(asset.get("to_team"))
        for team_id in _payer_team_ids(asset):
            add(_resolve_team(team_id))
    return parties


def _payer_team_ids(asset):
    from npl.transactions.coverage import iter_payer_ids

    return list(iter_payer_ids(asset))


def qualifying_offer_terms(contract_terms=None):
    """A qualifying offer is one guaranteed year at the league's figure.

    The club does not choose the salary: it is the league year's
    ``QualifyingOfferAmount`` (NPL Rules 5.7.1.2), whatever was typed.
    With no amount stored, the terms are left alone and the rules check
    says so.
    """
    year = models.LeagueSettings.year()
    amount = models.QualifyingOfferAmount.amount_for(year)
    terms = dict(contract_terms or {}) if isinstance(contract_terms, dict) else {}
    if amount is None:
        return terms or contract_terms
    terms.update({"years": 1, "start_year": year, "total": amount})
    return terms


def create_proposal(
    *,
    user,
    team,
    code,
    assets=None,
    counterparty_team=None,
    counterparty_teams=None,
    notes="",
    source="web",
    effective_date=None,
    contract_terms=None,
    waiver_type=None,
    veteran_disposition="",
    service_class="",
    rl_type="",
    limbo_reason="",
):
    kind = get_kind(code)
    team = _require_team(user, _resolve_team(_default_team(user, team)))
    explicit = _explicit_clubs(counterparty_team, counterparty_teams)
    if any(club.pk == team.pk for club in explicit):
        raise TransactionError("The other clubs have to be different from yours.")
    default_dest = explicit[0] if len(explicit) == 1 else None
    normalized = [
        _normalize_asset(asset, team, default_dest) for asset in (assets or [])
    ]
    parties = _trade_parties(team, explicit, normalized) if code == "trade" else []
    if code == "trade":
        if not normalized:
            raise TransactionError(
                "A trade needs at least one piece: a player, a pick, cash, cap space, IFA pool space, carried salary, or a player to be named later."
            )
        if not parties:
            raise TransactionError("A trade needs another club.")
        involved = set()
        for asset in normalized:
            if asset.get("from_team") is None or asset.get("to_team") is None:
                raise TransactionError("Say which club sends each piece, and which club receives it.")
            if asset["from_team"].pk == asset["to_team"].pk:
                raise TransactionError("A piece cannot be sent to the club that is sending it.")
            involved.add(asset["from_team"].pk)
            involved.add(asset["to_team"].pk)
            involved.update(_payer_team_ids(asset))
        if team.pk not in involved:
            raise TransactionError("Your club has to send or receive something in the trade.")
        _check_draft_picks(normalized)
        for club in parties:
            if club.pk not in involved:
                raise TransactionError(
                    f"{club.short_name} is named in the trade, but nothing is sent or received."
                )
    if code in SIGNING_CODES:
        has_player = any(asset["player"] or asset["raw_label"] for asset in normalized)
        has_money = _terms_present(contract_terms) or any(
            asset["amount"] is not None or _terms_present(asset["contract_terms"])
            for asset in normalized
        )
        if not has_player or not has_money:
            raise TransactionError("A signing needs a player and contract terms or an amount.")
    if code.startswith("waiver_request") or waiver_type:
        players = [asset["player"] for asset in normalized if asset["player"]]
        if not players or any(player.team_id != team.id for player in players):
            raise TransactionError("A waiver request needs a player on your team.")
    if code == "in_limbo":
        limbo_players = [asset["player"] for asset in normalized if asset["player"]]
        if not limbo_players:
            raise TransactionError("An in-limbo assignment needs a player on your team.")

    if code == "qualifying_offer":
        contract_terms = qualifying_offer_terms(contract_terms)

    from npl.transactions.rules import assert_legal

    for asset in normalized:
        player = asset.get("player")
        if player is not None and getattr(player, "pk", None):
            player.refresh_from_db()

    assert_legal(
        team,
        code,
        normalized,
        contract_terms=contract_terms,
        effective_date=effective_date,
        notes=notes,
    )

    if kind["requires_agreement"]:
        status = models.TransactionProposal.AWAITING
    else:
        status = models.TransactionProposal.PROPOSED

    proposal = models.TransactionProposal.objects.create(
        kind=code,
        transaction_type=transaction_type_for(code),
        status=status,
        submitted_by=user if getattr(user, "is_authenticated", False) else None,
        originating_team=team,
        effective_date=effective_date,
        processing_week=next_processing_week(),
        notes=notes or "",
        source=source,
        contract_terms=contract_terms,
    )
    models.TransactionParty.objects.create(
        proposal=proposal,
        team=team,
        role=models.TransactionParty.ORIGINATOR,
        agreement_status=models.TransactionParty.ACCEPTED,
        agreed_by=user if getattr(user, "is_authenticated", False) else None,
        agreed_at=timezone.now(),
    )
    for club in parties:
        models.TransactionParty.objects.create(
            proposal=proposal,
            team=club,
            role=models.TransactionParty.COUNTERPARTY,
            agreement_status=models.TransactionParty.PENDING,
        )
    for asset in normalized:
        models.TransactionAsset.objects.create(proposal=proposal, **asset)

    if code.startswith("waiver_request") or waiver_type:
        player = next((asset["player"] for asset in normalized if asset["player"]), None)
        placed = effective_date or timezone.localdate()
        models.Waiver.objects.create(
            proposal=proposal,
            player=player,
            placing_team=team,
            waiver_type=waiver_type or _waiver_type_for(code),
            status=models.Waiver.OPEN,
            salary=next((asset["amount"] for asset in normalized if asset["amount"]), None),
            mls_snapshot=(player.mls_time if player else "") or "",
            options_remaining=player.options if player else None,
            veteran_disposition=veteran_disposition or "",
            service_class=service_class or "",
            placed_on=placed,
            opens=timezone.now(),
        )
    if code == "in_limbo":
        player = next((asset["player"] for asset in normalized if asset["player"]), None)
        placed = effective_date or timezone.localdate()
        models.InLimboAssignment.objects.create(
            proposal=proposal,
            player=player,
            team=team,
            placed_on=placed,
            deadline=placed + datetime.timedelta(days=7),
            reason=limbo_reason or "",
            notes=notes or "",
        )
    if code == "restricted_place":
        player = next((asset["player"] for asset in normalized if asset["player"]), None)
        if player:
            rules = rl_rules(rl_type)
            models.RestrictedListStint.objects.create(
                proposal=proposal,
                player=player,
                team=team,
                rl_type=rl_type or "",
                counts_against_40=rules.get("counts_against_40", False),
                accrues_service=rules.get("accrues_service", False),
                accrues_salary=rules.get("accrues_salary", False),
                placed_on=effective_date or timezone.localdate(),
                notes=notes or "",
            )
    if code in AUTO_POST:
        _post_proposal(proposal)
    return proposal


def _waiver_type_for(code):
    return {
        "waiver_request_outright": models.Waiver.OUTRIGHT,
        "waiver_request_trade": models.Waiver.TRADE,
        "waiver_request_rule5": models.Waiver.RULE5,
    }.get(code, models.Waiver.OUTRIGHT)


def _party_for_user(proposal, user, role=None):
    teams = teams_for_user(user)
    parties = proposal.parties.filter(team__in=teams)
    if role:
        parties = parties.filter(role=role)
    party = parties.first()
    if party is None and not getattr(user, "is_staff", False):
        raise TransactionError("This proposal is for another team.")
    return party


def agree(user, proposal):
    if proposal.status != models.TransactionProposal.AWAITING:
        raise TransactionError("This proposal is not waiting on an agreement.")
    party = proposal.parties.filter(
        team__in=teams_for_user(user),
        role=models.TransactionParty.COUNTERPARTY,
        agreement_status=models.TransactionParty.PENDING,
    ).first()
    if party is None:
        raise TransactionError("Your team does not have a pending agreement on this proposal.")
    party.agreement_status = models.TransactionParty.ACCEPTED
    party.agreed_by = user
    party.agreed_at = timezone.now()
    party.save()
    if not proposal.parties.filter(agreement_status=models.TransactionParty.PENDING).exists():
        proposal.status = models.TransactionProposal.AGREED
        proposal.save(update_fields=["status", "last_modified"])
    return proposal


def decline(user, proposal):
    party = proposal.parties.filter(
        team__in=teams_for_user(user),
        role=models.TransactionParty.COUNTERPARTY,
        agreement_status=models.TransactionParty.PENDING,
    ).first()
    if party is None:
        raise TransactionError("Your team cannot decline this proposal.")
    party.agreement_status = models.TransactionParty.DECLINED
    party.agreed_by = user
    party.agreed_at = timezone.now()
    party.save()
    proposal.status = models.TransactionProposal.REJECTED
    proposal.save(update_fields=["status", "last_modified"])
    return proposal


def withdraw(user, proposal):
    if proposal.status not in (
        models.TransactionProposal.PROPOSED,
        models.TransactionProposal.AWAITING,
        models.TransactionProposal.DRAFT,
        models.TransactionProposal.AGREED,
    ):
        raise TransactionError("This proposal can no longer be withdrawn.")
    _party_for_user(proposal, user, role=models.TransactionParty.ORIGINATOR)
    proposal.status = models.TransactionProposal.WITHDRAWN
    proposal.save(update_fields=["status", "last_modified"])
    waiver = getattr(proposal, "waiver", None)
    if waiver and waiver.status == models.Waiver.OPEN:
        waiver.status = models.Waiver.WITHDRAWN
        waiver.save(update_fields=["status", "last_modified"])
    return proposal


def execute_proposal(user, proposal):
    if not getattr(user, "is_staff", False):
        raise TransactionError("Only directors can post a proposal to the transaction ledger.")
    return _post_proposal(proposal)


def _post_proposal(proposal):
    if proposal.status == models.TransactionProposal.EXECUTED:
        raise TransactionError("This proposal is already on the ledger.")
    if proposal.status in (
        models.TransactionProposal.REJECTED,
        models.TransactionProposal.DENIED,
        models.TransactionProposal.WITHDRAWN,
        models.TransactionProposal.VOIDED,
    ):
        raise TransactionError("This proposal is closed.")
    if proposal.parties.filter(agreement_status=models.TransactionParty.PENDING).exists():
        raise TransactionError("Every club in the trade still needs to agree.")

    txn_type = proposal.transaction_type or transaction_type_for(proposal.kind)
    when = proposal.effective_date or timezone.localdate()
    from npl.transactions.impact import lines_for_proposal

    impact = " ".join(lines_for_proposal(proposal))
    trade = _open_trade(proposal, when)
    for asset in proposal.assets.all():
        player_label = asset.raw_label
        if asset.player:
            player_label = asset.player.name
        elif asset.asset_type == ASSET_CASH:
            player_label = player_label or "Cash Reserves"
        elif asset.asset_type == ASSET_IFA:
            player_label = player_label or "IFA Cap Space"
        elif asset.asset_type == ASSET_CAP:
            player_label = player_label or "Cap space"
        elif asset.asset_type == ASSET_CARRIED_SALARY:
            player_label = player_label or "Carried salary"
        elif asset.asset_type == ASSET_DRAFT_PICK:
            player_label = player_label or "Draft Pick"
        elif asset.asset_type == ASSET_FUTURE:
            player_label = player_label or "Future Considerations"
        ledger = models.Transaction.objects.create(
            date=when,
            player=asset.player,
            mlb_id=asset.mlb_id,
            raw_player=player_label,
            team=asset.from_team or proposal.originating_team,
            acquiring_team=asset.to_team,
            transaction_type=txn_type,
            raw_transaction_type=txn_type.transaction_type,
            cash_considerations=asset.amount,
            notes=asset.notes or proposal.notes,
            impact_summary=impact,
            proposal=proposal,
            trade=trade,
        )
        asset.executed_transaction = ledger
        asset.save(update_fields=["executed_transaction", "last_modified"])

    _open_stint(proposal, when)
    from npl.transactions.moves import apply_posted

    # A decline and an exercise apply once here. A second decline pass would
    # take the next option year on the same contract.
    apply_posted(proposal)
    proposal.status = models.TransactionProposal.EXECUTED
    proposal.executed_at = timezone.now()
    proposal.save(update_fields=["status", "executed_at", "last_modified"])
    return proposal


def _open_trade(proposal, when):
    """A trade is one record. The ledger lines posted under it are the receipts."""
    if proposal.kind != "trade":
        return None
    trade = models.Trade(date=when)
    trade.save()
    clubs = [proposal.originating_team]
    for party in proposal.parties.select_related("team"):
        if party.team_id and party.team_id != proposal.originating_team_id:
            clubs.append(party.team)
    if clubs:
        trade.teams.add(*clubs)
    return trade


def _open_stint(proposal, when):
    player = None
    asset = proposal.assets.filter(player__isnull=False).first()
    if asset:
        player = asset.player
    if proposal.kind in ("il_7", "il_56", "il_eos", "il_covid") and player:
        if models.InjuredListStint.objects.filter(proposal=proposal).exists():
            return
        length = {"il_7": "7", "il_56": "56", "il_eos": "eos", "il_covid": "covid"}[proposal.kind]
        models.InjuredListStint.objects.filter(
            player=player, team=proposal.originating_team, active_stint=True
        ).update(active_stint=False)
        models.InjuredListStint.objects.create(
            proposal=proposal,
            player=player,
            team=proposal.originating_team,
            length=length,
            placed_on=when,
            notes=proposal.notes,
        )
    if proposal.kind == "il_move" and player:
        length = IL_DESTINATION_LENGTH.get((proposal.contract_terms or {}).get("il_destination") or "")
        if length:
            models.InjuredListStint.objects.filter(
                player=player, team=proposal.originating_team, active_stint=True
            ).update(length=length)
    if proposal.kind == "il_activate":
        models.InjuredListStint.objects.filter(
            player=player, team=proposal.originating_team, active_stint=True
        ).update(active_stint=False)
    if proposal.kind == "restricted_place" and player:
        if not models.RestrictedListStint.objects.filter(proposal=proposal).exists():
            rules = rl_rules((proposal.contract_terms or {}).get("rl_type"))
            models.RestrictedListStint.objects.create(
                proposal=proposal,
                player=player,
                team=proposal.originating_team,
                rl_type=(proposal.contract_terms or {}).get("rl_type") or "",
                counts_against_40=rules.get("counts_against_40", False),
                accrues_service=rules.get("accrues_service", False),
                accrues_salary=rules.get("accrues_salary", False),
                placed_on=when,
                notes=proposal.notes,
            )
    if proposal.kind == "restricted_activate" and player:
        models.RestrictedListStint.objects.filter(
            player=player, team=proposal.originating_team, active_stint=True
        ).update(active_stint=False)


def claim_waiver(user, waiver, notes="", team=None):
    if team is not None:
        team = _resolve_team(team)
    else:
        team = teams_for_user(user).exclude(pk=waiver.placing_team_id).first()
    if team is None:
        raise TransactionError("Claiming a player requires a team.")
    _require_team(user, team)
    if waiver.status != models.Waiver.OPEN:
        raise TransactionError("This waiver is no longer open.")
    if waiver.placing_team_id == team.id:
        raise TransactionError("The club that placed the waiver cannot claim it.")
    claim, created = models.WaiverClaim.objects.get_or_create(
        waiver=waiver,
        team=team,
        defaults={"notes": notes or ""},
    )
    if not created and notes:
        claim.notes = notes
        claim.save(update_fields=["notes", "last_modified"])
    return claim


def submit_draft_pick(user, session, player):
    if session.status != models.DraftSession.OPEN_STATUS:
        raise TransactionError("This draft is not open.")
    pick = session.current_pick
    if pick is None:
        raise TransactionError("No pick is on the clock.")
    if pick.team_id and not teams_for_user(user).filter(pk=pick.team_id).exists():
        raise TransactionError("The club on the clock submits this pick.")
    player = _resolve_player(player)
    if player is None:
        raise TransactionError("Name the player being selected.")
    code = "rule5_draft" if session.draft_type == models.DraftSession.RULE5 else "rule4_draft"
    amount = session.selection_fee or None
    terms = None
    if code == "rule4_draft":
        terms = {"slot_year": session.year}
    proposal = create_proposal(
        user=user,
        team=pick.team,
        code=code,
        source=models.TransactionProposal.API,
        notes=pick.slug or "",
        assets=[
            {
                "asset_type": ASSET_PLAYER,
                "player": player,
                "from_team": pick.original_team or pick.team,
                "to_team": pick.team,
                "draft_pick": pick,
                "amount": amount,
                "contract_terms": terms,
                "raw_label": player.name,
            }
        ],
    )
    # Record the selection on the pick. DraftPick.save() also moves the player
    # onto the club, so this update leaves roster changes for the directors.
    models.DraftPick.objects.filter(pk=pick.pk).update(player=player, player_name=player.name)
    _advance_draft(session, pick)
    return proposal


def _advance_draft(session, pick):
    following = models.DraftPick.objects.filter(
        year=session.year, season=session.half, player__isnull=True
    ).exclude(pk=pick.pk)
    if session.draft_type in ("aa", "open", "balance"):
        following = following.filter(draft_type=session.draft_type)
    following = following.order_by("draft_round", "pick_number", "id")
    nxt = None
    for candidate in following:
        if (candidate.draft_round or 0, candidate.pick_number or 0, candidate.id) > (
            pick.draft_round or 0,
            pick.pick_number or 0,
            pick.id,
        ):
            nxt = candidate
            break
    session.current_pick = nxt
    if nxt is None:
        session.status = models.DraftSession.COMPLETE
    session.save(update_fields=["current_pick", "status", "last_modified"])


def proposal_to_dict(proposal):
    from npl.transactions.impact import lines_for_proposal
    from npl.transactions.present import review_warnings

    waiver = getattr(proposal, "waiver", None)
    return {
        "id": proposal.id,
        "kind": proposal.kind,
        "kind_label": proposal.kind_label,
        "status": proposal.status,
        "source": proposal.source,
        "team_id": proposal.originating_team_id,
        "team": proposal.originating_team.short_name,
        "effective_date": _iso(proposal.effective_date),
        "processing_week": _iso(proposal.processing_week),
        "notes": proposal.notes,
        "impact": lines_for_proposal(proposal),
        "warnings": review_warnings(proposal),
        "contract_terms": proposal.contract_terms,
        "flagged": proposal.flagged,
        "flag_note": proposal.flag_note if proposal.flagged else "",
        "deny_note": proposal.deny_note or "",
        "parties": [
            {
                "team_id": party.team_id,
                "team": party.team.short_name,
                "role": party.role,
                "agreement_status": party.agreement_status,
            }
            for party in proposal.parties.select_related("team")
        ],
        "assets": [
            {
                "id": asset.id,
                "asset_type": asset.asset_type,
                "player_id": asset.player_id,
                "player": asset.player.name if asset.player else asset.raw_label,
                "mlb_id": asset.mlb_id,
                "from_team_id": asset.from_team_id,
                "to_team_id": asset.to_team_id,
                "amount": asset.amount,
                "draft_pick_id": asset.draft_pick_id,
                "contract_terms": asset.contract_terms,
                "notes": asset.notes,
                "transaction_id": asset.executed_transaction_id,
            }
            for asset in proposal.assets.select_related("player")
        ],
        "waiver_id": waiver.id if waiver else None,
    }


def _iso(value):
    if value is None:
        return None
    return value.isoformat()


def list_kinds():
    return list(KINDS.values())


def waiver_to_dict(waiver):
    player = waiver.player
    placing = waiver.placing_team
    return {
        "id": waiver.id,
        "waiver_type": waiver.waiver_type,
        "status": waiver.status,
        "player": player.mlb_id if player else None,
        "player_name": player.name if player else None,
        "placing_team": placing.abbreviation if placing else None,
        "placing_team_name": placing.short_name if placing else None,
        "salary": waiver.salary,
        "clears_on": waiver.clears_on.isoformat() if waiver.clears_on else None,
        "closes": waiver.closes.isoformat() if waiver.closes else None,
    }


def open_waivers():
    rows = models.Waiver.objects.filter(status=models.Waiver.OPEN).select_related(
        "player", "placing_team"
    )
    return [waiver_to_dict(row) for row in rows]


def visible_proposals(user):
    teams = teams_for_user(user)
    return (
        models.TransactionProposal.objects.filter(parties__team__in=teams)
        .distinct()
        .select_related("originating_team")
        .prefetch_related("parties__team", "assets")
        .order_by("-created", "-id")
    )


def _piece_from_form(cleaned, number):
    """One explicitly assigned trade piece. Blank rows are skipped."""
    prefix = f"piece_{number}"
    kind = (cleaned.get(f"{prefix}_kind") or "").strip()
    if not kind:
        return None
    player = cleaned.get(f"{prefix}_player")
    label = (cleaned.get(f"{prefix}_label") or "").strip() or ASSET_LABELS.get(kind, kind)
    asset = {
        "asset_type": kind,
        "from_team": cleaned.get(f"{prefix}_from"),
        "to_team": cleaned.get(f"{prefix}_to"),
        "raw_label": player.name if isinstance(player, models.Player) and kind == ASSET_PLAYER else label,
    }
    amount = cleaned.get(f"{prefix}_amount")
    if amount not in (None, ""):
        asset["amount"] = int(amount)
    if kind == ASSET_PLAYER and isinstance(player, models.Player):
        asset["player"] = player
    return asset


def submit_from_form(user, form_type, cleaned, source="web"):
    """Turn a web-form payload into a proposal. The form type is the step-1 key."""
    team = _resolve_team(cleaned.get("team"))
    notes = _first(
        cleaned,
        "notes",
        "purpose",
        "reason",
        "details",
        "injury_description",
        "transaction_details",
        "claim_details",
        "contract_details",
    )
    source_url = (cleaned.get("source_url") or "").strip()
    if source_url and source_url not in (notes or ""):
        notes = f"{notes}\n{source_url}".strip() if notes else source_url
    effective = cleaned.get("effective_date") or cleaned.get("retroactive_date")
    if form_type == "injured_list":
        effective = next_processing_week()
    player = cleaned.get("player")
    if isinstance(player, str):
        player = None

    if form_type == "trade":
        return create_proposal(
            user=user,
            team=team,
            code="trade",
            assets=cleaned.get("pieces") or [],
            counterparty_teams=cleaned.get("counterparty_teams") or [],
            notes=cleaned.get("notes") or "",
            source=source,
            effective_date=effective,
        )

    if form_type in ("signing", "ifa_signing"):
        code = cleaned.get("signing_kind") or ("ifa_signing" if form_type == "ifa_signing" else "mlb_signing")
        terms = {
            "years": cleaned.get("years") or None,
            "total": cleaned.get("total_amount") or None,
            "points": _decimal(cleaned.get("points")),
            "level": cleaned.get("contract_level") or None,
            "text": cleaned.get("transaction_details") or cleaned.get("notes") or "",
        }
        raw_label = cleaned.get("player_name") or None
        if isinstance(cleaned.get("player"), models.Player):
            player = cleaned["player"]
            raw_label = player.name
        else:
            player = None
        amount = cleaned.get("total_amount") or cleaned.get("amount")
        return create_proposal(
            user=user,
            team=team,
            code=code,
            assets=[
                {
                    "asset_type": ASSET_PLAYER,
                    "player": player,
                    "raw_label": raw_label,
                    "from_team": team,
                    "amount": int(amount) if amount else None,
                    "contract_terms": terms,
                }
            ],
            notes=notes or "",
            source=source,
            effective_date=effective,
            contract_terms=terms,
        )

    if form_type == "waiver_claim" and isinstance(cleaned.get("player"), models.Player):
        open_waiver = models.Waiver.objects.filter(
            player=cleaned["player"], status=models.Waiver.OPEN
        ).first()
        if open_waiver:
            claim_waiver(user, open_waiver, team=team, notes=notes or "")
            return open_waiver.proposal

    code = _code_from_form(form_type, cleaned)
    assets = []
    if isinstance(cleaned.get("player"), models.Player):
        assets.append(
            {
                "asset_type": ASSET_PLAYER,
                "player": cleaned["player"],
                "from_team": team,
                "notes": notes or "",
            }
        )
    terms = None
    if cleaned.get("contract_details") or cleaned.get("transaction_details"):
        terms = {"text": cleaned.get("contract_details") or cleaned.get("transaction_details")}
    if source_url:
        terms = dict(terms or {})
        terms["source_url"] = source_url
    if form_type == "injured_list" and cleaned.get("il_type") == "moving":
        terms = dict(terms or {})
        terms["il_destination"] = cleaned.get("il_destination") or ""
    return create_proposal(
        user=user,
        team=team,
        code=code,
        assets=assets,
        notes=notes or "",
        source=source,
        effective_date=effective,
        contract_terms=terms,
        waiver_type=cleaned.get("waiver_type") if form_type == "waiver_request" else None,
        veteran_disposition=cleaned.get("veteran_disposition") or "",
        service_class=cleaned.get("service_class") or "",
        rl_type=cleaned.get("reason") if form_type == "restricted_list" else "",
        limbo_reason=cleaned.get("assignment_reason") or "",
    )


def _code_from_form(form_type, cleaned):
    if form_type == "injured_list":
        return IL_FORM_TO_CODE.get(cleaned.get("il_type"), "il_7")
    if form_type == "waiver_request":
        mapped = WAIVER_FORM_TO_CODE.get(cleaned.get("waiver_type"), "waiver_request_outright")
        if mapped == "release":
            return "release"
        return mapped
    if form_type == "offseason":
        return OFFSEASON_FORM_TO_CODE.get(cleaned.get("transaction_type"), "mlb_signing")
    if form_type == "foreign_retirement":
        return FOREIGN_FORM_TO_CODE.get(cleaned.get("transaction_reason"), "retirement")
    if form_type not in FORM_TYPE_TO_CODE:
        raise TransactionError("That transaction type is not available yet.")
    return FORM_TYPE_TO_CODE[form_type]


def _first(cleaned, *keys):
    for key in keys:
        value = cleaned.get(key)
        if value:
            return value
    return ""


def _decimal(value):
    if value in (None, ""):
        return None
    return str(Decimal(value))
