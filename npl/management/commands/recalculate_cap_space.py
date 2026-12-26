from django.core.management.base import BaseCommand

from npl.payroll import refresh_all


class Command(BaseCommand):
    help = (
        "Work out every active club's payroll and cap space from its contracts, its ledger, "
        "and the season's salary cap, and store them. Optional --year (default: the league year), then --dry-run to print without saving."
    )

    def add_arguments(self, parser):
        parser.add_argument("--year", type=int, default=None)
        parser.add_argument("--dry-run", action="store_true", help="Print the figures without saving them.")

    def handle(self, *args, **options):
        if options["dry_run"]:
            from npl import models
            from npl.payroll import club_books

            for team in models.Team.objects.filter(active=True).order_by("id"):
                books = club_books(team, options["year"])
                self._line(team, books, team.cap_space)
            return
        for team, books in refresh_all(options["year"]):
            self._line(team, books, None)

    def _line(self, team, books, before):
        cap = "no cap stored" if books["cap_space"] is None else f"${books['cap_space']:,}"
        was = "" if before is None else f" (stored: ${before:,})"
        self.stdout.write(
            f"{team.short_name} {books['year']}: payroll ${books['mlb_payroll']:,}, cap space {cap}{was}"
        )
