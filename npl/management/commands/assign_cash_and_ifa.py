"""Set opening cash and IFA from last year's straight record."""

from django.core.management.base import BaseCommand, CommandError

from npl import models
from npl.allotment import AllotmentError, assign_opening_money


class Command(BaseCommand):
    help = (
        "Set each club's opening cash and IFA pool from last year's simulated "
        "winning percentage. Arguments, in order: --year. "
        "Three tiers of eight: $5,750,000, $5,250,000, and $4,750,000. "
        "The worst record gets the largest amount. Cash and IFA are the same. "
        "Division place and playoff results are ignored. "
        "This replaces both numbers, so run it once when the year opens, before trades. "
        "A Key-tab reload copies cash and IFA off the sheet and will overwrite this."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--year",
            type=int,
            default=None,
            help="The season being funded. Records come from the year before.",
        )

    def handle(self, *args, **options):
        funded = options["year"] if options["year"] is not None else models.LeagueSettings.year()
        prior = models.Season.objects.filter(year=funded - 1).order_by("-is_current", "id").first()
        if prior is None:
            raise CommandError(f"No season is stored for {funded - 1}.")
        records = list(
            models.SimTeamSeason.objects.filter(season=prior, team__active=True).select_related("team")
        )
        try:
            assigned = assign_opening_money(funded, records)
        except AllotmentError as exc:
            raise CommandError(str(exc)) from exc
        for row in assigned:
            self.stdout.write(
                f"{row['team'].abbreviation}: {row['wins']}-{row['losses']} "
                f"${row['amount']:,} cash and IFA"
            )
