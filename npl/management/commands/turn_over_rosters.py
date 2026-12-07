"""Open the next season and write the contract years it is missing."""

from django.core.management.base import BaseCommand, CommandError

from npl import models
from npl.offseason.salary_file import SALARY_FILE, SALARY_FILE_YEAR
from npl.offseason.turnover import apply_turnover, plan_turnover


class Command(BaseCommand):
    help = (
        "Move the current season forward one year and write the contract years that year is missing. "
        "Arguments, in order: --from-year, --to-year, --confirm. "
        "Defaults are the year before the league year, then the league year. "
        "Pre-arbitration salaries are the raises from project_pre_arb_raises. "
        "Arbitration salaries are data/lukas/npl_2027_salaries.csv, and only when the new year is 2027. "
        "A long-term contract keeps the salary already stored on the new year. "
        "The season change is what advances it. "
        "A year that is already stored is left alone, so a second run does not raise anyone again. "
        "Without --confirm, nothing is written. "
        "This does not read the roster sheet, assign cash or IFA, elect veteran free agents, "
        "or take other free agents off rosters."
    )

    def add_arguments(self, parser):
        parser.add_argument("--from-year", type=int, default=None)
        parser.add_argument("--to-year", type=int, default=None)
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Open the year and write the missing contract years. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        to_year = options["to_year"] if options["to_year"] is not None else models.LeagueSettings.year()
        from_year = options["from_year"] if options["from_year"] is not None else to_year - 1
        if to_year != from_year + 1:
            raise CommandError(
                f"Turnover moves one year. {from_year} to {to_year} is not one year."
            )
        plan = plan_turnover(from_year, to_year)
        for line in _lines(plan):
            self.stdout.write(line)
        if not plan["writable"]:
            self.stdout.write("Nothing was written.")
            return
        if not options["confirm"]:
            self.stdout.write("Pass --confirm to write the missing contract years.")
            return
        result = apply_turnover(plan)
        if result["year"] == "incremented":
            self.stdout.write(f"Made {to_year} the current season.")
        self.stdout.write(
            f"Wrote {result['raises']} pre-arbitration contract year(s) and "
            f"{result['arbitration']['written']} arbitration contract year(s)."
        )
        if result["raises"] == 0 and result["arbitration"]["written"] == 0 and result["year"] != "incremented":
            self.stdout.write("Nothing new was written.")


def _lines(plan):
    to_year = plan["to_year"]
    current = plan["current"]
    if plan["year_action"] == "increment":
        if current is None:
            yield f"No season is current. Turnover would make {to_year} current."
        else:
            yield f"Season {current.year} is current. Turnover would make {to_year} current."
    elif plan["year_action"] == "already":
        yield f"{to_year} is already the current season."
    else:
        yield (
            f"The current season is {current.year}. "
            f"Turnover from {plan['from_year']} to {to_year} did not change it."
        )

    cutoff = plan["super_two"]
    cutoff_text = "none" if cutoff is None else f"{cutoff:.3f}"
    yield f"Super Two line {cutoff_text}. New minimum ${plan['minimum']:,}."

    if not plan["writable"]:
        yield "Contract years were not changed."
        return

    if plan["pre_arb"]:
        for row in plan["pre_arb"]:
            player = row["player"]
            yield (
                f"{player.name}: pre-arb service {row['service']:.3f}, "
                f"${row['prior']:,} -> ${row['salary']:,}"
            )
    else:
        yield "No pre-arbitration raises to write."

    if plan["file_year"]:
        counts = plan["arbitration_counts"]
        for row in plan["arbitration_rows"]:
            yield (
                f"{row['name']}: arbitration ${row['projected_2027']:,} "
                f"from {SALARY_FILE.name}"
            )
        yield (
            f"Arbitration file: {len(plan['arbitration_rows'])} to write, "
            f"{counts['already']} already on a contract, "
            f"{counts['missing_player']} not in the database, "
            f"{counts['missing_contract']} with no contract."
        )
        for row in plan["unpriced"]:
            player = row["player"]
            yield (
                f"{player.name}: arbitration, service {row['service']:.3f}, "
                f"no price in {SALARY_FILE.name}"
            )
    else:
        yield (
            f"{SALARY_FILE.name} is the {SALARY_FILE_YEAR} arbitration run. "
            f"It was not written onto {to_year}."
        )

    if plan["long_term"]:
        for row in plan["long_term"]:
            player = row.contract.player
            yield (
                f"{player.name}: long-term {row.year} ${row.amount:,} "
                f"({row.salary_label}) already on the contract"
            )
    else:
        yield f"No long-term contract has a {to_year} salary and a later year."

    for contract in plan["gaps"]:
        name = contract.player.name if contract.player_id else "Unknown"
        yield (
            f"{name}: long-term deal has a year after {to_year} and no {to_year} salary. "
            "Left unchanged."
        )
