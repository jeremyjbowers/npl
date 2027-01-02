"""NPL contracts for one player's page.

A player can carry contracts with more than one club (a deal he signed
elsewhere before a trade, say). The page lists every contract that has
salary years, the club he is on now first, then the rest newest first.
"""

from npl import models
from npl.sheetload import (
    CLUB_OPTION,
    PLAYER_OPTION,
    VESTING_OPTION,
    contract_has_buyout,
    non_guaranteed_cell,
    salary_cell_class,
    salary_cell_tag,
)

OPTION_CLASSES = (CLUB_OPTION, VESTING_OPTION, PLAYER_OPTION)


def _year_row(item, league_year, marked_year):
    not_guaranteed = non_guaranteed_cell(item, marked_year)
    tag = salary_cell_tag(item.salary_class)
    return {
        "year": item.year,
        "amount": item.amount,
        "salary_class": item.salary_class,
        "label": item.salary_label,
        "cell_class": "salary-non_guaranteed" if not_guaranteed else salary_cell_class(item.salary_class),
        "tag": ("NG", "Not guaranteed") if not_guaranteed else tag,
        "declined": item.declined,
        "past": bool(league_year) and item.year < int(league_year),
        "league_year": bool(league_year) and item.year == int(league_year),
    }


def contracts_for_player(player, league_year=None, marked_year=None):
    """Display rows for every NPL contract the player has.

    ``marked_year`` is the league year while arbitration and pre-arbitration
    salaries are still unguaranteed (see league_moves.non_guaranteed_window);
    those years are only marked on the contract with his current club.
    """
    if league_year is None:
        league_year = models.LeagueSettings.year()
    contracts = (
        models.Contract.objects.filter(player=player)
        .select_related("team")
        .prefetch_related("contractyear_set")
    )
    out = []
    for contract in contracts:
        years = sorted(contract.contractyear_set.all(), key=lambda item: item.year)
        if not years:
            continue
        current = bool(player.team_id) and contract.team_id == player.team_id
        rows = [_year_row(item, league_year, marked_year if current else None) for item in years]
        ahead = [row for row in rows if not row["declined"] and not row["past"]]
        remaining = [row for row in ahead if row["salary_class"] not in OPTION_CLASSES]
        out.append(
            {
                "team": contract.team,
                "current": current,
                "notes": (contract.notes or "").strip(),
                "terms_pending": contract.terms_pending,
                "buyout_amount": contract.buyout_amount if contract_has_buyout(contract) else None,
                "buyout_terms": (contract.buyout or "").strip(),
                "years": rows,
                "first_year": rows[0]["year"],
                "last_year": rows[-1]["year"],
                "remaining_total": sum(row["amount"] or 0 for row in remaining),
                "remaining_years": len(remaining),
                "option_years": len(ahead) - len(remaining),
            }
        )
    out.sort(key=lambda c: (not c["current"], -c["last_year"]))
    return out
