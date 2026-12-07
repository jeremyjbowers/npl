"""Roster flags for filings that post without a director.

A purchase and a departure (non-tender or release) also move cap space.
An injured list, an option, a recall, and a restricted list change the
roster section and leave the cap alone. An in-limbo assignment, a COVID
placement, and a move between injured lists are recorded on the ledger;
the sheet has no separate section for those three. A player already in
the posted state is left alone so a later sheet reload does not apply
the move twice.
"""

from npl import models
from npl.transactions.catalog import rl_rules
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


def _already(proposal, player):
    kind = proposal.kind
    if kind in IL_FLAGS:
        if kind == "il_eos":
            return player.roster_eosIL and not player.roster_40man
        return bool(getattr(player, IL_FLAGS[kind]))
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
    # COVID, a move between lists, and in limbo have no roster section.
    return True


def _place(proposal, player):
    kind = proposal.kind
    if kind in IL_FLAGS:
        for name in IL_ALL:
            setattr(player, name, name == IL_FLAGS[kind])
        player.roster_40man = kind != "il_eos"
        player.roster_status = "MLB" if player.roster_40man else ""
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
    if player.options is None or not (0 < player.options < 99):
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
