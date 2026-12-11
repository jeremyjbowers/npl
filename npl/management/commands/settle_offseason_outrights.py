"""Apply the offseason outright rule to players already assigned outright."""

from django.core.management.base import BaseCommand

from npl.offseason.outrights import apply_decision, describe, plan_outrights, threshold_line


class Command(BaseCommand):
    help = (
        "List players assigned outright and apply the offseason service rule. "
        "Service is the stored MLS figure. 172 days is 1.000, so 3.000 is three years and zero days. "
        "Under 3.000 he stays on the club and on the 85-man, and comes off the 40-man. "
        "He moves to the non-roster, and his salary comes off the cap, only when he has no guaranteed salary, "
        "is under Super Two, and is under twice the league minimum. "
        "A guaranteed salary, or a salary at or over twice the minimum, stays on the cap and he stays outrighted. "
        "At 3.000 or more he leaves the club, unless a purchase in this league year's log still stands. "
        "That purchase stays the thing that puts him on the 40-man. No purchase is filed. "
        "Leaving the club does not change the cap. "
        "A player with no club is left off the club. "
        "Arguments, in order: --confirm. "
        "Without --confirm, nothing is changed. "
        "The roster sheet is not read."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Apply the outright rule. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        self.stdout.write(threshold_line())
        decisions = plan_outrights()
        if not decisions:
            self.stdout.write("No outrighted players are on a club.")
            return
        for decision in decisions:
            self.stdout.write(describe(decision))
        if not options["confirm"]:
            self.stdout.write(f"{len(decisions)} player(s). Pass --confirm to apply the outright rule.")
            return
        counts = {"drop_forty": 0, "non_roster": 0, "free_agent": 0, "purchased": 0}
        for decision in decisions:
            written = apply_decision(decision)
            if written in counts:
                counts[written] += 1
        self.stdout.write(
            self.style.SUCCESS(
                f"Cleared the 40-man flag for {counts['drop_forty']} outrighted player(s) under 3.000. Their salaries stay. "
                f"Moved {counts['non_roster']} player(s) to the non-roster and took their salaries off the cap. "
                f"Took {counts['free_agent']} player(s) off their clubs. "
                f"Left {counts['purchased']} purchased player(s) on the 40-man."
            )
        )
