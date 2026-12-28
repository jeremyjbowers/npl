"""Post a player for open bidding: offseason free agency or IFA.

Directors use this for players nobody nominates, above all the QO, player
option and opt-out players who go up when free agency opens (Rule 5.7.2):

    manage.py post_auction --player 545361 --minimum 286 --holding-team KNG --status qo --opens "2027-01-04 15:00"

--minimum defaults to the calendar minimum in effect on the posting day.
--opens defaults to the next posting slot. --dry-run prints and writes nothing.
"""

import datetime
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from npl import models, open_auctions


class Command(BaseCommand):
    help = (
        "Post a player for open (offseason or IFA) bidding. Arguments: --player (MLB id), --kind (offseason or ifa), "
        "--minimum (default: the calendar minimum), --increment, --opens (Eastern \"YYYY-MM-DD HH:MM\"), "
        "--holding-team (club he stays with if nobody bids), --status (qo, player_option, opt_out), "
        "--nominating-team, and --dry-run, which prints and writes nothing."
    )

    def add_arguments(self, parser):
        parser.add_argument("--player", required=True, help="MLB id")
        parser.add_argument("--kind", default="offseason", choices=["offseason", "ifa"])
        parser.add_argument("--minimum", help="Points (tenths allowed) or dollars")
        parser.add_argument("--increment", help="A fixed raise; points default to the 1/5/10 table")
        parser.add_argument("--opens", help='Eastern time, "YYYY-MM-DD HH:MM". Default: next posting slot')
        parser.add_argument("--holding-team", help="Club abbreviation he stays with if nobody bids")
        parser.add_argument("--status", default="", choices=["", "qo", "player_option", "opt_out"])
        parser.add_argument("--nominating-team", help="Club abbreviation that holds nominator rights")
        parser.add_argument("--dry-run", action="store_true")

    def _team(self, abbreviation):
        if not abbreviation:
            return None
        team = models.Team.objects.filter(abbreviation__iexact=abbreviation).first() or models.Team.objects.filter(
            short_name__iexact=abbreviation
        ).first()
        if team is None:
            raise CommandError(f"No club {abbreviation}.")
        return team

    def handle(self, *args, **options):
        player = models.Player.objects.filter(mlb_id=str(options["player"])).first()
        if player is None:
            raise CommandError("No player with that MLB id.")
        if player.team_id:
            raise CommandError(f"{player.name} is owned.")
        if models.Auction.objects.filter(player=player, active=True, closes__gte=open_auctions.now_eastern()).exists():
            raise CommandError(f"{player.name} already has an open auction.")
        if options["opens"]:
            naive = datetime.datetime.strptime(options["opens"], "%Y-%m-%d %H:%M")
            opens = open_auctions.EASTERN.localize(naive)
        else:
            opens = open_auctions.next_posting_time(options["kind"])
        holding = self._team(options["holding_team"])
        if options["status"] and holding is None:
            raise CommandError("A QO, player option or opt-out posting needs --holding-team.")
        minimum = Decimal(options["minimum"]) if options["minimum"] else None
        increment = Decimal(options["increment"]) if options["increment"] else None
        nominator = self._team(options["nominating_team"])
        summary = (
            f"{player.name}: {options['kind']} opens {open_auctions.format_time(opens)}, minimum "
            f"{minimum if minimum is not None else 'calendar'}"
            f"{', held by ' + holding.short_name if holding else ''}"
        )
        if options["dry_run"]:
            self.stdout.write(f"Would post {summary}")
            return
        try:
            auction = open_auctions.post_auction(
                player,
                options["kind"],
                opens,
                minimum=minimum,
                increment=increment,
                holding_team=holding,
                holding_status=options["status"],
                nominating_team=nominator,
            )
        except open_auctions.BidError as error:
            raise CommandError(str(error))
        self.stdout.write(self.style.SUCCESS(f"Posted auction #{auction.pk}: {summary}; closes {open_auctions.format_time(auction.closes)}"))
