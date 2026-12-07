"""Print the pre-arbitration raises from Lukas's 2026 schedule."""

from django.core.management.base import BaseCommand

from npl import models
from npl.offseason.raises import project_raises, write_raises


class Command(BaseCommand):
    help = (
        "List the pre-arbitration raise for each player who has a salary in "
        "--from-year and none in --to-year. "
        "Under one year: 5 percent. One to two years: 10 percent. "
        "Two years up to the Super Two line: 15 percent. "
        "At least the new league minimum. "
        "Assigned-outright and non-roster players under Super Two stay at the "
        "current salary, or the new minimum if that is higher. "
        "Arbitration players are named and not priced. "
        "Arguments, in order: --from-year, --to-year, --confirm. "
        "Without --confirm, nothing is written. "
        "A roster reload replaces contract rows from the sheet."
    )

    def add_arguments(self, parser):
        parser.add_argument("--from-year", type=int, default=None)
        parser.add_argument("--to-year", type=int, default=None)
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Write the pre-arbitration years. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        to_year = options["to_year"] if options["to_year"] is not None else models.LeagueSettings.year()
        from_year = options["from_year"] if options["from_year"] is not None else to_year - 1
        projected = project_raises(from_year, to_year)
        cutoff = projected["super_two"]
        cutoff_text = "none" if cutoff is None else f"{cutoff:.3f}"
        self.stdout.write(
            f"Super Two line {cutoff_text}. New minimum ${projected['minimum']:,}."
        )
        raises = 0
        arbitration = 0
        for row in projected["rows"]:
            player = row["player"]
            if row["arbitration"]:
                arbitration += 1
                self.stdout.write(
                    f"{player.name}: service {row['service']:.3f}, "
                    f"${row['prior']:,} — arbitration, not priced"
                )
                continue
            raises += 1
            self.stdout.write(
                f"{player.name}: service {row['service']:.3f}, "
                f"${row['prior']:,} -> ${row['salary']:,}"
            )
        if not projected["rows"]:
            self.stdout.write("No pre-arbitration raises to project.")
            return
        self.stdout.write(f"{raises} pre-arbitration raise(s), {arbitration} arbitration player(s).")
        if not options["confirm"]:
            self.stdout.write("Pass --confirm to write the pre-arbitration years.")
            return
        written = write_raises(projected, to_year)
        self.stdout.write(f"Wrote {written} contract year(s) for {to_year}.")
