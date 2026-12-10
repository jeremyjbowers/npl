"""Apply a posted filing to the roster and the cap, in ledger order.

Purchases and non-tenders already apply when they post. A release uses
that same departure. The other filings in ``AUTO_POST`` use the assignment
flags, except a decline option, which only marks the contract year.
``manifest_executed_moves`` walks executed proposals from oldest to
newest so a later recall is not undone by an earlier option, and so a
sheet reload does not put a posted move back.
"""

from npl import models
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
    if kind == "decline_option":
        _restore_declined_option(proposal)
        return []
    return apply_assignment(proposal)


def _restore_declined_option(proposal):
    """Mark the open option year declined. The salary figure stays as written.

    The contract load deletes every year and writes the sheet back, so a
    reload has to mark the new year. ``manifest_executed_moves`` only
    passes filings that already posted.
    """
    from npl.transactions.service import _mark_declined_option

    _mark_declined_option(proposal)


def manifest_executed_moves():
    """Reapply every posted filing that goes through without a director.

    Oldest first. A player already in the posted state is skipped by the
    apply function, so a second run does not charge or credit the cap again.
    A decline is marked on the contract year the sheet load just wrote.
    """
    proposals = (
        models.TransactionProposal.objects.filter(
            kind__in=AUTO_POST,
            status=models.TransactionProposal.EXECUTED,
        )
        .order_by("executed_at", "id")
    )
    applied = []
    for proposal in proposals:
        for player, salary in apply_posted(proposal):
            applied.append((proposal.kind, player, salary))
    return applied
