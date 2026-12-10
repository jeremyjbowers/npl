"""Roster flags for filings that post without a director.

A purchase and a departure (non-tender or release) also move cap space.
An injured list, an option, a recall, and a restricted list change the
roster section and leave the cap alone. COVID has no roster section of
its own: he stays on the 40-man, and a move onto COVID clears the other
injured-list flags. A move stores its destination on the proposal and
sets that list. Activation clears the injured-list flags and returns him
to the 40-man. An in-limbo assignment is recorded on the ledger and does
not change a roster section. A player already in the posted state is left
alone so a later sheet reload does not apply the move twice.
"""

from npl import models
from npl.transactions.catalog import IL_DESTINATION_CODE, rl_rules
from npl.transactions.purchases import MINOR_ASSIGNMENT

IL_FLAGS = {
    "il_7": "roster_7dayIL",
    "il_56": "roster_56dayIL",
    "il_eos": "roster_eosIL",
}
IL_ALL = ("roster_7dayIL", "roster_56dayIL", "roster_eosIL")

ASSIGNMENT_KINDS = frozenset({
    "il_7",
    "il_56",
    "il_eos",
    "il_covid",
    "il_move",
    "il_activate",
    "option_minors",
    "recall_option",
    "restricted_place",
    "in_limbo",
})


def apply_assignment(proposal):
    """Put each player in the section this filing names.

    Returns (player, None). None means the cap did not move.
    """
    if proposal.kind not in ASSIGNMENT_KINDS or not proposal.originating_team_id:
        return []
    team = models.Team.objects.get(pk=proposal.originating_team_id)
    applied = []
    for asset in proposal.assets.select_related("player").all():
        player = asset.player
        if player is None or asset.asset_type != "player":
            continue
        player.refresh_from_db()
        if player.team_id != team.id:
            continue
        if _already(proposal, player):
            continue
        if not _place(proposal, player):
            continue
        player.save()
        applied.append((player, None))
    return applied


def _destination(proposal):
    terms = proposal.contract_terms or {}
    if not isinstance(terms, dict):
        return ""
    return str(terms.get("il_destination") or "").strip()


def _on_destination(player, destination):
    """True when his flags already match that injured list."""
    code = IL_DESTINATION_CODE.get(destination, "")
    if code == "il_covid":
        return player.roster_40man and not any(getattr(player, name) for name in IL_ALL)
    if code == "il_eos":
        return player.roster_eosIL and not player.roster_40man
    flag = IL_FLAGS.get(code)
    if not flag:
        return False
    return bool(getattr(player, flag)) and player.roster_40man


def _set_destination(player, destination):
    code = IL_DESTINATION_CODE[destination]
    for name in IL_ALL:
        setattr(player, name, False)
    flag = IL_FLAGS.get(code)
    if flag:
        setattr(player, flag, True)
    player.roster_40man = code != "il_eos"
    player.roster_status = "MLB" if player.roster_40man else ""


def _already(proposal, player):
    kind = proposal.kind
    if kind in IL_FLAGS:
        if kind == "il_eos":
            return player.roster_eosIL and not player.roster_40man
        return bool(getattr(player, IL_FLAGS[kind]))
    if kind == "il_covid":
        return _on_destination(player, "covid")
    if kind == "il_move":
        destination = _destination(proposal)
        if destination not in IL_DESTINATION_CODE:
            return True
        return _on_destination(player, destination)
    if kind == "il_activate":
        return not any(getattr(player, name) for name in IL_ALL)
    if kind == "option_minors":
        return bool(player.roster_tripleA_option)
    if kind == "recall_option":
        return player.roster_40man and not player.roster_tripleA_option
    if kind == "restricted_place":
        if not player.roster_restricted:
            return False
        if _counts_on_forty(proposal):
            return True
        return not player.roster_40man
    # In limbo has no roster section.
    return True


def _place(proposal, player):
    kind = proposal.kind
    if kind in IL_FLAGS:
        for name in IL_ALL:
            setattr(player, name, name == IL_FLAGS[kind])
        player.roster_40man = kind != "il_eos"
        player.roster_status = "MLB" if player.roster_40man else ""
        return True
    if kind == "il_covid":
        _set_destination(player, "covid")
        return True
    if kind == "il_move":
        destination = _destination(proposal)
        if destination not in IL_DESTINATION_CODE:
            return False
        _set_destination(player, destination)
        return True
    if kind == "il_activate":
        if not any(getattr(player, name) for name in IL_ALL):
            return False
        for name in IL_ALL:
            setattr(player, name, False)
        player.roster_40man = True
        player.roster_status = "MLB"
        return True
    if kind == "option_minors":
        player.roster_40man = True
        player.roster_tripleA = True
        player.roster_tripleA_option = True
        player.roster_status = "MINORS"
        for name in ("roster_doubleA", "roster_singleA", "roster_nonroster", *IL_ALL):
            setattr(player, name, False)
        _spend_option(proposal, player)
        return True
    if kind == "recall_option":
        if not player.roster_tripleA_option:
            return False
        player.roster_40man = True
        player.roster_status = "MLB"
        for name in MINOR_ASSIGNMENT:
            setattr(player, name, False)
        return True
    if kind == "restricted_place":
        player.roster_restricted = True
        if not _counts_on_forty(proposal):
            player.roster_40man = False
        return True
    return False


def _spend_option(proposal, player):
    """Use one option year, once.

    The year spent is stored on the proposal. A later recall clears the
    option flag, and a sheet reload can put the old year count back. Setting
    the stored count again does not spend a second year.
    """
    recorded = (proposal.contract_terms or {}).get("options_after")
    if recorded is not None:
        player.options = recorded
        return
    if player.options is None:
        player.options = 3
    if not (0 < player.options < 99):
        return
    player.options -= 1
    terms = dict(proposal.contract_terms or {})
    terms["options_after"] = player.options
    proposal.contract_terms = terms
    proposal.save(update_fields=["contract_terms", "last_modified"])


def _counts_on_forty(proposal):
    stint = proposal.restricted_stints.order_by("id").first()
    rules = rl_rules(stint.rl_type if stint is not None else "")
    return bool(rules.get("counts_against_40"))
