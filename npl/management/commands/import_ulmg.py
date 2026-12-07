"""Read MLB status, projections, fielding, and season stats from ULMG into NPL."""

from django.core.management.base import BaseCommand, CommandError

from npl.ulmg_import import database_url, fetch_rows, import_rows


class Command(BaseCommand):
    help = (
        "Copy ULMG stat seasons onto NPL players matched by MLB id. "
        "Includes Steamer and OOPSY projections and FanGraphs fielding. "
        "The current MLB roster line is written on the player, and blank "
        "player details are filled when ULMG has them. College, high school, "
        "NPB, and KBO players with no MLB id are not created or updated. "
        "Optional arguments, in order: --dry-run, --years."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many players would change without writing.",
        )
        parser.add_argument(
            "--years",
            nargs="*",
            type=int,
            help="Only copy these seasons. The current status line is the latest of this set.",
        )

    def handle(self, *args, **options):
        url = database_url()
        if not url:
            raise CommandError(
                "Set ULMG_DATABASE_URL to the ULMG Postgres connection string. "
                "The command reads that database, then writes only to NPL."
            )

        years = options.get("years") or None
        self.stdout.write("Reading ULMG player seasons...")
        rows = fetch_rows(url, years=years)
        summary = import_rows(rows, dry_run=options["dry_run"])

        season_verb = "Would create" if options["dry_run"] else "Seasons created"
        refresh_verb = "Would refresh" if options["dry_run"] else "Seasons refreshed"
        player_verb = "Would update players" if options["dry_run"] else "Players updated"
        self.stdout.write(
            f"ULMG players read: {summary['ulmg_players']}\n"
            f"Matched to NPL: {summary['matched']}\n"
            f"Unmatched: {summary['skipped']}\n"
            f"Status rows: {summary['status']}\n"
            f"Stat lines: {summary['stat_lines']}\n"
            f"Projection seasons: {summary['projections']}\n"
            f"{season_verb}: {summary['seasons_created']}\n"
            f"{refresh_verb}: {summary['seasons_refreshed']}\n"
            f"{player_verb}: {summary['updated']}"
        )
