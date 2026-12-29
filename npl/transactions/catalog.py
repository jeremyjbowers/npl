"""Canonical NPL transaction kinds.

Sheet labels from the 2025 and 2026 transaction logs are aliases. The rules
chapters (contracts, amateur acquisition, free agency, transaction types) and
the other workbook tabs (waivers, Rule 4, Rule 5, IL, restricted list, free
agents) decide which fields each kind carries.
"""

ASSET_PLAYER = "player"
ASSET_DRAFT_PICK = "draft_pick"
ASSET_CASH = "cash"
ASSET_CAP = "cap_space"
ASSET_IFA = "ifa_pool"
ASSET_CARRIED_SALARY = "carried_salary"
ASSET_COVERAGE = "coverage"
ASSET_FUTURE = "future_considerations"

ASSET_TYPES = (
    ASSET_PLAYER,
    ASSET_DRAFT_PICK,
    ASSET_CASH,
    ASSET_CAP,
    ASSET_IFA,
    ASSET_CARRIED_SALARY,
    ASSET_COVERAGE,
    ASSET_FUTURE,
)

ASSET_LABELS = {
    ASSET_PLAYER: "Player",
    ASSET_DRAFT_PICK: "Draft pick",
    ASSET_CASH: "Cash",
    ASSET_CAP: "Cap space",
    ASSET_IFA: "IFA pool space",
    ASSET_CARRIED_SALARY: "Carried salary",
    ASSET_COVERAGE: "Salary coverage",
    ASSET_FUTURE: "PTBNL",
}

# Categories used by the catalog. Auction results stay on /auctions/;
# the kind exists so the category is addressable from the API.
CATEGORIES = ("roster", "contract", "waiver", "trade", "auction", "draft")

SHEET_ASSET_LABELS = {
    "cash reserves": ASSET_CASH,
    "cash": ASSET_CASH,
    "cash considerations": ASSET_CASH,
    "ifa cap space": ASSET_IFA,
    "ifa": ASSET_IFA,
    "ifa pool $": ASSET_IFA,
    "ifa pool space": ASSET_IFA,
    "cap space": ASSET_CAP,
    "cap": ASSET_CAP,
    "payroll cap": ASSET_CAP,
    "draft pick": ASSET_DRAFT_PICK,
    "r5 draft pick": ASSET_DRAFT_PICK,
    "future considerations": ASSET_FUTURE,
    "ptbnl": ASSET_FUTURE,
    "player to be named later": ASSET_FUTURE,
    "carried salary": ASSET_CARRIED_SALARY,
    "carried salary obligation": ASSET_CARRIED_SALARY,
}

# code, label, category, agreement, contract terms, manager-initiable
_KIND_ROWS = (
    ("il_7", "IL: 7 Day", "roster", False, False, True),
    ("il_56", "IL: 56 Day", "roster", False, False, True),
    ("il_eos", "IL: End of Season", "roster", False, False, True),
    ("il_covid", "IL: COVID", "roster", False, False, True),
    ("il_move", "IL: Move", "roster", False, False, True),
    ("il_activate", "IL: Activate", "roster", False, False, True),
    ("in_limbo", "In Limbo Assignment", "roster", False, False, True),
    ("option_minors", "Option to Minors", "roster", False, False, True),
    ("recall_option", "Recall Option", "roster", False, False, True),
    ("purchase_contract", "Contract: Purchased", "roster", False, True, True),
    ("release", "Release", "roster", False, False, True),
    ("non_tender", "Non-Tender", "contract", False, False, True),
    ("restricted_place", "Restricted List", "roster", False, False, True),
    ("restricted_activate", "Restricted List: Activate", "roster", False, False, True),
    ("foreign_place", "Foreign List", "roster", False, False, True),
    ("foreign_reinstate", "Reinstate: Foreign List", "roster", False, False, True),
    ("retirement", "Retirement", "roster", False, False, True),
    ("death", "Death", "roster", False, False, True),
    ("mlb_signing", "MLB Signing", "contract", False, True, True),
    ("in_season_fa", "In Season FA", "contract", False, True, True),
    ("minor_signing", "Minor League Signing", "contract", False, True, True),
    ("ifa_signing", "IFA Signing", "contract", False, True, True),
    ("extension", "Extension", "contract", False, True, True),
    ("exercise_option", "Exercise Option", "contract", False, True, True),
    ("exercise_vesting_option", "Exercise Vesting Option", "contract", False, True, True),
    ("decline_option", "Decline Option", "contract", False, True, True),
    ("qualifying_offer", "Qualifying Offer", "contract", False, True, True),
    # Dropped with no penalty. The contract is voided, not bought out.
    # A new owner's privilege, so the league office files it, not the club.
    ("contract_amnesty", "Contract Amnesty", "contract", False, False, False),
    ("waiver_request_outright", "Waiver Request: Outright", "waiver", False, False, True),
    ("waiver_request_trade", "Waiver Request: Trade", "waiver", False, False, True),
    ("waiver_cleared_outright", "Cleared: OR Waivers", "waiver", False, False, False),
    ("waiver_claimed", "Claimed: OR Waivers", "waiver", False, False, True),
    ("waiver_request_rule5", "Rule 5 Waiver Request", "waiver", False, False, True),
    ("waiver_returned_rule5", "Returned: Rule 5 Waivers", "waiver", False, False, False),
    ("rule5_draft", "Rule 5 Draft", "draft", False, False, False),
    ("rule4_draft", "Rule 4 Draft", "draft", False, True, False),
    ("auction_result", "Auction Result", "auction", False, True, False),
    ("trade", "Trade", "trade", True, False, True),
)

KINDS = {
    code: {
        "code": code,
        "label": label,
        "category": category,
        "requires_agreement": agreement,
        "requires_contract": contract,
        "manager_can_initiate": initiate,
        "effect": "",
    }
    for code, label, category, agreement, contract, initiate in _KIND_ROWS
}

KINDS["contract_amnesty"]["effect"] = (
    "Dropped without penalty. The contract is voided. Filed by the league office for a new owner. "
    "He leaves the club as a free agent and his contract years from the league year on are deleted (seasons already played stay), "
    "with no termination pay, buyout, or cash charge. Carried salary on him is removed too."
)
KINDS["exercise_option"]["effect"] = (
    "Offseason only. Posts when the club files it. Locks a club option as salary for that year. "
    "A vesting year whose terms say it did not vest is a club option. "
    "The amount does not change. He stays on the roster. The buyout is not charged."
)
KINDS["decline_option"]["effect"] = (
    "Offseason only. Posts when the club files it. Declines a club option. "
    "A vesting year whose terms say it did not vest is a club option. "
    "The year is marked declined. The salary figure stays written and does not count. "
    "He comes off the roster unless a later guaranteed year still binds him. "
    "The buyout is debited from cash once, as a cash ledger line naming him and the filing. "
    "A player option is not declined."
)
KINDS["release"]["effect"] = (
    "Posts when the club files it. He leaves the club. The club still owes his guaranteed salary "
    "and player-option years, and a club or vesting option's buyout is debited from cash. "
    "A minor-league contract costs nothing. Arbitration and pre-arbitration salary owes termination pay: "
    "30/187 of the salary by the season's first termination-pay date, 45/187 by the second, then the full salary. "
    "A club carrying part of that salary pays the termination pay first."
)
KINDS["non_tender"]["effect"] = (
    "Offseason only. Arbitration or pre-arbitration. A guaranteed year after this season "
    "is an extension and cannot be nontendered. A one-year deal for the season that just ended can. "
    "The club is absolved of the salary. There is no cap or cash cost."
)

# Lowercased labels from the 2025 and 2026 transaction tabs.
SHEET_ALIASES = {
    "trade": "trade",
    "option to aaa": "option_minors",
    "option to minors": "option_minors",
    "release": "release",
    "il: 7 day": "il_7",
    "recall option": "recall_option",
    "il: activate": "il_activate",
    "activate": "il_activate",
    "contract: purchased": "purchase_contract",
    "contract purchased": "purchase_contract",
    "mlb signing": "mlb_signing",
    "contract: mlb signing": "mlb_signing",
    "free agent signing": "mlb_signing",
    "non-tender": "non_tender",
    "nontender": "non_tender",
    "cleared: or waivers": "waiver_cleared_outright",
    "waivers: cleared": "waiver_cleared_outright",
    "in season fa": "in_season_fa",
    "ifa signing": "ifa_signing",
    "waiver request: outright": "waiver_request_outright",
    "outright waivers": "waiver_request_outright",
    "il: 56 day": "il_56",
    "56 day il": "il_56",
    "minor league signing": "minor_signing",
    "minors signing": "minor_signing",
    "il: eos": "il_eos",
    "eos il": "il_eos",
    "il: end of season": "il_eos",
    "claimed: or waivers": "waiver_claimed",
    "waiver claim": "waiver_claimed",
    "waivers: claimed": "waiver_claimed",
    "waivers claim": "waiver_claimed",
    "waiver request: claim": "waiver_claimed",
    "extension": "extension",
    "contract: extension": "extension",
    "qualifying offer": "qualifying_offer",
    "contract: qualifying offer": "qualifying_offer",
    "decline option": "decline_option",
    "decline an option": "decline_option",
    "contract: decline option": "decline_option",
    "contract: decline an option": "decline_option",
    "option declined": "decline_option",
    "restricted list": "restricted_place",
    "restricted list: place": "restricted_place",
    "foreign list": "foreign_place",
    "exercise option": "exercise_option",
    "contract: exercise option": "exercise_option",
    "contract: exercise vesting option": "exercise_vesting_option",
    "contract amnesty": "contract_amnesty",
    "rl: activate": "restricted_activate",
    "restricted list - activate": "restricted_activate",
    "restricted list: activate": "restricted_activate",
    "rule 5 waiver request": "waiver_request_rule5",
    "waiver request: rule 5": "waiver_request_rule5",
    "waivers: rule 5": "waiver_request_rule5",
    "reinstate: foreign list": "foreign_reinstate",
    "retirement": "retirement",
    "returned: rule 5 waivers": "waiver_returned_rule5",
    "r5 waiver request: cleared/returned": "waiver_returned_rule5",
    "r5 waiver request: cleared": "waiver_returned_rule5",
    "r5 waiver request: returned": "waiver_returned_rule5",
    "rule 5 draft": "rule5_draft",
    "death": "death",
}

FORM_TYPE_TO_CODE = {
    "injured_list": "il_7",
    "option_minors": "option_minors",
    "purchase_contract": "purchase_contract",
    "recall_option": "recall_option",
    "release_player": "release",
    "non_tender": "non_tender",
    "decline_option": "decline_option",
    "exercise_option": "exercise_option",
    "waiver_request": "waiver_request_outright",
    "waiver_claim": "waiver_claimed",
    "restricted_list": "restricted_place",
    "limbo_assignment": "in_limbo",
}

# These post when the club files them. A director does not approve them.
# Injured-list filings include a placement, a move between lists, a COVID
# placement, and a return from the IL. A decline marks the option year,
# stops counting that salary, and takes him off the roster unless a later
# guaranteed year still binds him, and debits the buyout from cash. An
# exercise locks a club option as salary for that year.
AUTO_POST = frozenset({
    "non_tender",
    "il_7",
    "il_56",
    "il_eos",
    "il_covid",
    "il_move",
    "il_activate",
    "option_minors",
    "purchase_contract",
    "recall_option",
    "release",
    "in_limbo",
    "restricted_place",
    "decline_option",
    "exercise_option",
})

IL_FORM_TO_CODE = {
    "7-day": "il_7",
    "56-day": "il_56",
    "60-day": "il_56",
    "15-day": "il_7",
    "eos": "il_eos",
    "covid": "il_covid",
    "moving": "il_move",
    "activate": "il_activate",
}

# The list a move lands on. The form stores this; it is not typed into the notes.
IL_DESTINATIONS = ("7-day", "56-day", "eos", "covid")

IL_DESTINATION_CODE = {
    "7-day": "il_7",
    "56-day": "il_56",
    "eos": "il_eos",
    "covid": "il_covid",
}

IL_DESTINATION_LABELS = {
    "7-day": "7-day IL",
    "56-day": "56-day IL",
    "eos": "End-of-season IL",
    "covid": "COVID IL",
}

IL_DESTINATION_LENGTH = {
    "7-day": "7",
    "56-day": "56",
    "eos": "eos",
    "covid": "covid",
}

# Restricted-list tab. Counts against the 40-man, accrues service, accrues salary.
RL_TYPES = {
    "RES": {"label": "Restricted List", "counts_against_40": False, "accrues_service": False, "accrues_salary": False},
    "DV": {"label": "Domestic Violence Suspension", "counts_against_40": False, "accrues_service": False, "accrues_salary": False},
    "PED": {"label": "Performance Enhancing Drug Suspension", "counts_against_40": False, "accrues_service": False, "accrues_salary": False},
    "Bet": {"label": "Betting Suspension", "counts_against_40": False, "accrues_service": False, "accrues_salary": False},
    "Pat": {"label": "Paternity Leave", "counts_against_40": True, "accrues_service": True, "accrues_salary": True},
    "FMEL": {"label": "Family Medical Emergency List", "counts_against_40": True, "accrues_service": True, "accrues_salary": True},
    "Ber": {"label": "Bereavement List", "counts_against_40": True, "accrues_service": True, "accrues_salary": True},
    "Temp": {"label": "Pending final suspension details", "counts_against_40": False, "accrues_service": True, "accrues_salary": True},
}

# STA column on free-agent pools and rosters. "OR" means never previously outrighted.
STA_CODES = ("QO", "OR", "R5", "ORFA", "OR, R5")

WAIVER_SERVICE_CLASSES = (
    ("under_3_outrighted", "Under 3 years, previously outrighted"),
    ("under_3_never_outrighted", "Under 3 years, never outrighted (STA is OR)"),
    ("super2_to_4_171", "Super Two through 4.171 years"),
    ("five_plus", "5 or more years"),
)

FA_POOLS = (
    ("mlb_current", "MLB free agents who entered this year or were in an in-season auction"),
    ("milb_current", "Free agents with no MLB service time who entered this year"),
    ("mlb_prior", "Earlier MLB free agents with no auction activity"),
    ("milb_prior", "Earlier free agents who had no MLB service time when released"),
)

RULE5_OUTCOMES = ("open", "selected", "pass", "skip", "ineligible")

WAIVER_FORM_TO_CODE = {
    "outright": "waiver_request_outright",
    "trade": "waiver_request_trade",
    "release": "release",
    "rule5": "waiver_request_rule5",
}

OFFSEASON_FORM_TO_CODE = {
    "signing": "mlb_signing",
    "trade": "trade",
    "extension": "extension",
    "minor_league_contract": "minor_signing",
    "invitation": "minor_signing",
    "other": "mlb_signing",
}

FOREIGN_FORM_TO_CODE = {
    "foreign": "foreign_place",
    "retirement": "retirement",
    "death": "death",
}

SIGNING_CODES = ("mlb_signing", "in_season_fa", "minor_signing", "ifa_signing", "extension")


def get_kind(code):
    try:
        return KINDS[code]
    except KeyError:
        raise KeyError(f"Unknown transaction kind: {code}")


def normalize_sheet_type(raw):
    """Map a transaction-log label to a canonical code, or None if it is noise."""
    if raw is None:
        return None
    key = " ".join(str(raw).strip().lower().split())
    if not key or key == "ss":
        return None
    if key in KINDS:
        return key
    return SHEET_ALIASES.get(key)


def _sheet_key(player_cell):
    if not player_cell:
        return ""
    return " ".join(str(player_cell).strip().lower().split())


def sheet_asset_type(player_cell):
    return SHEET_ASSET_LABELS.get(_sheet_key(player_cell))


def sheet_asset_qualifier(player_cell):
    """Rule 5 picks are logged as their own Player cell, separate from a Rule 4 pick."""
    key = _sheet_key(player_cell)
    if key == "r5 draft pick":
        return "rule5"
    if key == "draft pick":
        return "rule4"
    return ""


def rl_rules(code):
    return RL_TYPES.get(code or "", {})


def manager_kinds():
    return [kind for kind in KINDS.values() if kind["manager_can_initiate"]]


def club_can_file(kind):
    """True for a move a club files. Drafts and auction bids are left out."""
    if not isinstance(kind, dict):
        kind = get_kind(kind)
    return bool(kind["manager_can_initiate"]) and kind["category"] not in {"draft", "auction"}


def fileable_kinds():
    return [kind for kind in KINDS.values() if club_can_file(kind)]


CLUB_FILING_REFUSAL = (
    "A club cannot file that move here. Draft selections, auction bids, "
    "and league-office posts are left out. list_transaction_kinds lists the "
    "moves a club can file, including a nontender, a trade, an option, and a recall."
)


def kinds_by_category():
    grouped = {}
    for kind in KINDS.values():
        grouped.setdefault(kind["category"], []).append(kind)
    return grouped
