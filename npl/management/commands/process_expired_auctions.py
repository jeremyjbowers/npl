from django.core.management.base import BaseCommand
from django.utils import timezone
from npl import models
from npl.models import Auction, MLBAuctionBid
import datetime
from decimal import Decimal

import pytz


def _number(value):
    """A whole number stays an int; tenths of a point stay a float."""
    value = Decimal(str(value))
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def close_auction(auction, winner_team, winning_amount, max_bid, how="bid"):
    """File the auction result as a proposal. An in-season dollar auction posts it.

    An in-season free agent signs a one-year contract for the winning
    amount (NPL Rules 7.1), so that result posts at once: he joins the
    club's 40-man with that contract. A points auction is converted to a
    contract on the tender sheet, which the winner owes within 72 hours
    (7.2.1), so it waits for the league office to add the terms and post.
    An IFA auction files an IFA signing for the bonus, which also waits
    for the league office. Either way the auction is closed and points at
    the proposal.
    """
    from npl.transactions.service import _post_proposal, transaction_type_for

    if auction.resulting_proposal_id:
        return auction.resulting_proposal
    in_season = (
        auction.auction_kind == Auction.IN_SEASON
        and auction.bid_unit == Auction.DOLLARS
        and not auction.open_bidding
    )
    ifa = auction.auction_kind == Auction.IFA and auction.open_bidding
    kind = "ifa_signing" if ifa else "auction_result"
    terms = {
        "auction_id": auction.pk,
        "auction_kind": auction.auction_kind,
        "bid_unit": auction.bid_unit,
        "winning_amount": _number(winning_amount),
        "max_bid": _number(max_bid),
    }
    if in_season:
        terms.update({"years": 1, "total": int(winning_amount)})
    if ifa:
        terms.update({"total": int(winning_amount), "bonus": int(winning_amount)})
    if auction.open_bidding and auction.bid_unit == Auction.POINTS:
        terms["points"] = _number(winning_amount)
        terms["minor_league_contract"] = Decimal(str(winning_amount)) < Decimal("11")
        terms["tender_sheet_due"] = (auction.closes + datetime.timedelta(hours=72)).isoformat()
    if how == "nominator":
        terms["won_as_nominator"] = True
    if auction.holding_status:
        terms["holding_status"] = auction.holding_status
        if auction.holding_team_id:
            terms["former_club"] = auction.holding_team.abbreviation or auction.holding_team.short_name
    unit = "points" if auction.bid_unit == Auction.POINTS else "dollars"
    if how == "nominator":
        notes = f"No bids: the nominating club signs him at the minimum, {_number(winning_amount):,} {unit}."
    else:
        notes = f"Won auction with max bid of {_number(max_bid):,}, winning amount {_number(winning_amount):,} ({unit})."
    if auction.open_bidding and auction.bid_unit == Auction.POINTS:
        notes += " Tender sheet due within 72 hours."
    proposal = models.TransactionProposal.objects.create(
        kind=kind,
        transaction_type=transaction_type_for(kind),
        status=models.TransactionProposal.PROPOSED,
        originating_team=winner_team,
        effective_date=auction.closes.date(),
        notes=notes,
        source=models.TransactionProposal.API,
        contract_terms=terms,
    )
    models.TransactionParty.objects.create(
        proposal=proposal,
        team=winner_team,
        role=models.TransactionParty.ORIGINATOR,
        agreement_status=models.TransactionParty.ACCEPTED,
    )
    models.TransactionAsset.objects.create(
        proposal=proposal,
        asset_type="player",
        player=auction.player,
        mlb_id=auction.player.mlb_id if auction.player else None,
        raw_label=auction.player.name if auction.player else "",
        to_team=winner_team,
        amount=int(winning_amount) if (in_season or ifa) else None,
        contract_terms=terms,
    )
    auction.active = False
    auction.resulting_proposal = proposal
    auction.save()
    if in_season:
        _post_proposal(proposal)
        proposal.refresh_from_db()
    return proposal


def close_open_auction(auction):
    """Close an offseason or IFA auction. Returns (proposal or None, message)."""
    from npl import open_auctions

    team, amount, how = open_auctions.result_for(auction)
    if how in ("bid", "nominator"):
        state = open_auctions.standing(auction)
        top = state["leader_bid"].value() if state["leader_bid"] else amount
        proposal = close_auction(auction, team, amount, top, how=how)
        label = open_auctions.format_amount(auction, amount)
        if how == "nominator":
            auction.result_note = f"{team.short_name} (nominator, no bids) at {label}"
        else:
            auction.result_note = f"{team.short_name} at {label}"
        auction.save(update_fields=["result_note", "last_modified"])
        return proposal, auction.result_note
    if how == "stays":
        auction.result_note = f"No bids: stays with {team.short_name} ({auction.get_holding_status_display()})"
    else:
        auction.result_note = "No bids: unsigned"
    auction.active = False
    auction.save(update_fields=["active", "result_note", "last_modified"])
    return None, auction.result_note


class Command(BaseCommand):
    help = (
        "Process expired auctions and determine winners. "
        "Optional argument: --dry-run, which prints the result and writes nothing."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what would be processed without making changes',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        
        # Get current time in EST
        est = pytz.timezone('US/Eastern')
        now = datetime.datetime.now(est)
        
        # Find expired auctions that haven't been processed
        expired_auctions = Auction.objects.filter(
            closes__lt=now,
            active=True,
            is_nomination=False  # Only process actual auctions, not nominations
        )
        
        if not expired_auctions.exists():
            self.stdout.write(self.style.SUCCESS('No expired auctions to process.'))
            return
        
        self.stdout.write(f'Found {expired_auctions.count()} expired auctions to process.')
        
        for auction in expired_auctions:
            self.process_auction(auction, dry_run)
    
    def process_auction(self, auction, dry_run):
        """Process a single expired auction"""
        self.stdout.write(f'\nProcessing auction: {auction.player.name} (closed {auction.closes})')
        if auction.open_bidding:
            if dry_run:
                from npl import open_auctions

                team, amount, how = open_auctions.result_for(auction)
                self.stdout.write(f'  Result: {how} {team.short_name if team else "-"} {amount if amount is not None else ""}')
                return
            proposal, message = close_open_auction(auction)
            suffix = f' (proposal #{proposal.pk}, waits for the league office)' if proposal else ''
            self.stdout.write(self.style.SUCCESS(f'  ✓ {message}{suffix}'))
            return
        
        # Get all bids for this auction
        bids = MLBAuctionBid.objects.filter(auction=auction).order_by('-max_bid')
        
        if not bids.exists():
            self.stdout.write(f'  No bids found - auction ends with no winner')
            if not dry_run:
                auction.active = False
                auction.save()
            return
        
        # Determine winner and winning amount
        winning_bid_info = auction.winning_bid()
        winner_team_id = winning_bid_info['team_id']
        winning_amount = winning_bid_info['winning_amount']
        max_bid = winning_bid_info['bid']
        
        if winner_team_id:
            from npl.models import Team
            winner_team = Team.objects.get(pk=winner_team_id)
            
            self.stdout.write(f'  Winner: {winner_team.full_name}')
            self.stdout.write(f'  Max bid: ${max_bid:,}')
            self.stdout.write(f'  Winning amount: ${winning_amount:,}')
            
            if not dry_run:
                proposal = close_auction(auction, winner_team, winning_amount, max_bid)
                if proposal.status == proposal.EXECUTED:
                    self.stdout.write(self.style.SUCCESS(
                        f'  ✓ Posted auction result #{proposal.pk}: one-year contract, on the 40-man'
                    ))
                else:
                    self.stdout.write(self.style.SUCCESS(
                        f'  ✓ Filed auction result #{proposal.pk} for the league office to add contract terms'
                    ))
        else:
            self.stdout.write(f'  No winner determined')
            if not dry_run:
                auction.active = False
                auction.save()
    
    def create_friday_auctions(self, dry_run):
        """
        Helper method to create weekly auctions that expire on Fridays at 3 PM EST
        This would typically be called by a separate command or cron job
        """
        est = pytz.timezone('US/Eastern')
        now = datetime.datetime.now(est)
        
        # Find next Friday at 3 PM EST
        days_until_friday = (4 - now.weekday()) % 7  # 4 = Friday
        if days_until_friday == 0 and now.hour >= 15:  # If it's Friday after 3 PM
            days_until_friday = 7  # Next Friday
        
        next_friday = now + datetime.timedelta(days=days_until_friday)
        auction_close_time = next_friday.replace(hour=15, minute=0, second=0, microsecond=0)
        
        self.stdout.write(f'Next auction close time: {auction_close_time}')
        
        # This is where you would create new auctions for free agents
        # Implementation depends on your specific business logic for which players to auction 