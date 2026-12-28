from django.core.management.base import BaseCommand
from django.utils import timezone
from npl import models
from npl.models import Auction, MLBAuctionBid
import datetime
import pytz


def close_auction(auction, winner_team, winning_amount, max_bid):
    """File the auction result as a proposal. An in-season dollar auction posts it.

    An in-season free agent signs a one-year contract for the winning
    amount (NPL Rules 7.1), so that result posts at once: he joins the
    club's 40-man with that contract. A points auction is converted to a
    contract on the tender sheet, and an IFA or minor-league auction has
    its own terms, so those wait for the league office to add the terms
    and post. Either way the auction is closed and points at the proposal.
    """
    from npl.transactions.service import _post_proposal, transaction_type_for

    if auction.resulting_proposal_id:
        return auction.resulting_proposal
    in_season = auction.auction_kind == Auction.IN_SEASON and auction.bid_unit == Auction.DOLLARS
    terms = {
        "auction_id": auction.pk,
        "auction_kind": auction.auction_kind,
        "bid_unit": auction.bid_unit,
        "winning_amount": int(winning_amount),
        "max_bid": int(max_bid),
    }
    if in_season:
        terms.update({"years": 1, "total": int(winning_amount)})
    proposal = models.TransactionProposal.objects.create(
        kind="auction_result",
        transaction_type=transaction_type_for("auction_result"),
        status=models.TransactionProposal.PROPOSED,
        originating_team=winner_team,
        effective_date=auction.closes.date(),
        notes=f"Won auction with max bid of {max_bid:,}, winning amount {winning_amount:,} ({auction.bid_unit}).",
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
        amount=int(winning_amount) if in_season else None,
        contract_terms=terms,
    )
    auction.active = False
    auction.resulting_proposal = proposal
    auction.save()
    if in_season:
        _post_proposal(proposal)
        proposal.refresh_from_db()
    return proposal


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