"""Apply a posted filing to the roster and the cap, in ledger order.

Purchases and non-tenders already apply when they post. A release uses
that same departure. A decline marks the option year, stops counting that
salary, takes him off the roster unless a later guaranteed year binds
him, and debits the buyout from cash. An exercise locks a club option as
salary. An amnesty takes him off the club and deletes his contract
(``amnesty``). A trade moves its players, contracts, picks, carried salary, cap
space, cash, and IFA pool space (``trade_moves``). The other filings in
``AUTO_POST`` use the assignment flags.
``manifest_executed_moves`` walks executed proposals from oldest to
newest so a later recall is not undone by an earlier option, and so a
sheet reload does not put a posted move back. League-office roster
corrections (``roster_corrections``) replay in the same timeline.
"""

from django.db.models import Q

from npl import models
from npl.payroll import refresh_all
from npl.transactions.assignments import apply_assignment
from npl.transactions.catalog import AUTO_POST
from npl.transactions.nontenders import apply_non_tender, apply_release
from npl.transactions.purchases import apply_purchase


def apply_posted(proposal):
    """Roster and cap for this proposal. Other kinds return nothing."""
    kind = proposal.kind
    if kind == "purchase_contract":
        return apply_purchase(proposal)
    if kind == "non_tender":
        return apply_non_tender(proposal)
    if kind == "release":
        return apply_release(proposal)
    if kind == "contract_amnesty":
        from npl.transactions.amnesty import apply_amnesty

        return apply_amnesty(proposal)
    if kind == "decline_option":
        from npl.transactions.declines import apply_decline

        return apply_decline(proposal)
    if kind == "exercise_option":
        from npl.transactions.exercises import apply_exercise

        return apply_exercise(proposal)
    if kind == "trade":
        from npl.transactions.trade_moves import apply_trade

        return apply_trade(proposal)
    return apply_assignment(proposal)


def manifest_executed_moves():
    """Reapply every posted filing that goes through without a director.

    Oldest first. A player already in the posted state is skipped by the
    apply function, so a second run does not charge or credit the cap again.
    A decline is marked again on the contract year a contract load just wrote.
    """
    # A trade replays only when this site applied it. Trades posted before
    # that are already on the club sheets.
    proposals = (
        models.TransactionProposal.objects.filter(
            Q(kind__in=AUTO_POST)
            | Q(kind="contract_amnesty")
            | Q(kind="trade", books_applied_at__isnull=False),
            status=models.TransactionProposal.EXECUTED,
        )
        .order_by("executed_at", "id")
    )
    # League-office roster corrections replay in the same time order, so a
    # later filing is not undone by an earlier correction or the reverse.
    from npl.transactions.roster_corrections import reapply

    corrections = models.RosterCorrection.objects.select_related("player").order_by("created", "id")
    timeline = [(proposal.executed_at, 0, proposal) for proposal in proposals]
    timeline += [(correction.created, 1, correction) for correction in corrections]
    timeline.sort(key=lambda row: (row[0] is None, row[0] or 0, row[1], row[2].pk))
    applied = []
    for _when, source, item in timeline:
        if source == 1:
            if reapply(item):
                applied.append(("roster_correction", item.player, None))
            continue
        for player, salary in apply_posted(item):
            applied.append((item.kind, player, salary))
    # A contract reload can change payroll without any move applying here.
    refresh_all()
    return applied
