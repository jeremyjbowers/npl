"""Moves a club has in flight, for the Transactions tab on its team page.

Open proposals (trades where the club is either side, plus its own filings)
are shown to every signed-in reader, as the roster's grey pending rows
already are. Nominations and bids follow the site-auctions switch: staff
only until directors open site auctions. A club's own auction bids
and maximums are shown only to that club's owners: in-season bids are blind
and open auctions hide who is bidding.
"""

from django.db.models import Q

from npl import models
from npl.transactions.pending import OPEN_STATUSES
from npl.transactions.present import filing_headline

TP = models.TransactionProposal


def auctions_visible(user):
    """Site auctions are staff-only until directors open them (LeagueSettings.site_auctions_public).

    Falls back to staff-only where the switch isn't deployed yet.
    """
    try:
        from npl.auctions import site_auctions_visible
    except ImportError:
        return bool(getattr(user, "is_staff", False))
    return site_auctions_visible(user)
Party = models.TransactionParty


def proposal_status(proposal, team):
    """Who the filing is waiting on, in a few words."""
    if proposal.flagged:
        return "Returned to the club to fix"
    if proposal.status == TP.DRAFT:
        return "Draft, not sent"
    if proposal.status == TP.AWAITING:
        waiting = [
            party.team
            for party in proposal.parties.all()
            if party.role == Party.COUNTERPARTY and party.agreement_status == Party.PENDING and party.team_id
        ]
        if any(club.pk == team.pk for club in waiting):
            return "Waiting on this club to agree"
        if waiting:
            return "Waiting on " + ", ".join(club.short_name for club in waiting)
        return "Waiting on the other club"
    return "Waiting on the league office (Monday)"


def open_proposals_for(team, include_drafts=False):
    statuses = [status for status in OPEN_STATUSES if include_drafts or status != TP.DRAFT]
    proposals = (
        TP.objects.filter(Q(originating_team=team) | Q(parties__team=team), status__in=statuses)
        .distinct()
        .select_related("originating_team")
        .prefetch_related("parties__team", "assets__player", "assets__from_team", "assets__to_team")
        .order_by("-created")
    )
    rows = []
    for proposal in proposals:
        rows.append(
            {
                "proposal": proposal,
                "headline": filing_headline(proposal)["text"],
                "status": proposal_status(proposal, team),
            }
        )
    return rows


def open_nominations_for(team):
    from django.utils import timezone

    from npl import open_auctions

    nominations = list(
        models.PlayerNomination.objects.filter(nominating_team=team, auction__closes__gt=timezone.now())
        .select_related("auction", "auction__player")
        .order_by("auction__closes")
    )
    for nomination in nominations:
        nomination.closes_display = open_auctions.format_time(nomination.auction.closes)
    return nominations


def open_bids_for(team):
    """The club's bids on auctions that have not closed. Owners only."""
    from django.utils import timezone

    from npl import open_auctions

    bids = (
        models.MLBAuctionBid.objects.filter(team=team, auction__closes__gt=timezone.now())
        .select_related("auction", "auction__player")
        .order_by("auction__closes")
    )
    rows = []
    for bid in bids:
        auction = bid.auction
        row = {
            "auction": auction,
            "kind": auction.get_auction_kind_display(),
            "max_bid": open_auctions.format_amount(auction, bid.value()),
            "closes": open_auctions.format_time(auction.closes),
            "price": None,
            "leading": None,
        }
        if auction.open_bidding:
            standing = open_auctions.standing(auction)
            row["price"] = open_auctions.format_amount(auction, standing["price"])
            row["leading"] = bool(standing["leader"] and standing["leader"].pk == team.pk)
        rows.append(row)
    return rows
