"""Load the once-a-year salary file. This is not a scheduled job."""

from django.core.management.base import BaseCommand

from npl import models
from npl.offseason.salary_file import apply_salaries, read_salaries


class Command(BaseCommand):
    help = (
        "Read data/lukas/npl_2027_salaries.csv and, with --confirm, write each "
        "projected 2027 salary onto that player's contract. "
        "Arguments, in order: --year, --confirm. "
        "Without --confirm, nothing is written. "
        "Run it once a year, after scripts/lukas/generate_salaries.py. "
        "It is not a scheduled job. "
        "A roster reload replaces contract rows from the sheet and will overwrite this."
    )

    def add_arguments(self, parser):
        parser.add_argument("--year", type=int, default=None)
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Write the projected salaries. Omit to print the file only.",
        )

    def handle(self, *args, **options):
        rows = read_salaries()
        counts = {}
        for row in rows:
            counts[row["source"]] = counts.get(row["source"], 0) + 1
        self.stdout.write(f"{len(rows)} salaries in the file. {counts}")
        for row in rows:
            amount = row["projected_2027"]
            shown = "blank" if amount is None else f"${amount:,}"
            self.stdout.write(f"{row['name']}: {row['source']} {shown}")
        if not options["confirm"]:
            self.stdout.write("Pass --confirm to write the projected salaries.")
            return
        year = options["year"] if options["year"] is not None else models.LeagueSettings.year()
        result = apply_salaries(rows, year)
        self.stdout.write(
            f"Wrote {result['written']} contract year(s) for {year}. "
            f"Skipped {result['skipped']} blank row(s). "
            f"{result['missing_player']} player(s) are not in the database. "
            f"{result['missing_contract']} player(s) have no contract."
        )
