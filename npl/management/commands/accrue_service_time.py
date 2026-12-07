"""Write MLS from the roster days already stored on each player."""

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from npl.models import Player, Season
from npl.offseason.service_accrual import (
    accrual_matches,
    plan_service_accrual,
    write_service_accrual,
)

SKIP_TEXT = {
    "no-start": (
        "start-of-season service is blank and an MLS figure is already stored"
    ),
    "overflow": "the MLS figure does not fit the service-time field",
}


class Command(BaseCommand):
    help = (
        "Once in the offseason, set each player's MLS and options from the "
        "roster days already stored on him. "
        "A service year is 172 days. Days are the thousandths: 85 days is 0.085. "
        "mlb_days is time on the active roster. option_days is time on option. "
        "An option under 21 days counts as major-league service and does not "
        "spend an option. Five years sets options to 99. "
        "Start-of-season service is sos_service_years and sos_service_days, "
        "and sos_service_days is a day count. "
        "Players with no MLB or option day counts are left as they are. "
        "A current 30-man flag is not a season of days. "
        "When option_used is already set on an option of at least 21 days, "
        "that option is already reflected in the options count. "
        "Arguments, in order: --confirm. "
        "Without --confirm, nothing is written. "
        "The current season phase has to be the offseason. "
        "Running it again writes the same figures."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Write MLS, options, and the five-year flag. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        phase = Season.league_phase()
        if phase != Season.OFFSEASON:
            season = Season.current()
            label = season.get_phase_display() if season is not None else phase
            raise CommandError(
                "Service time is applied once in the offseason, from the roster "
                f"days already stored on each player. The current phase is {label}."
            )

        players = (
            Player.objects.filter(Q(mlb_days__isnull=False) | Q(option_days__isnull=False))
            .order_by("name", "mlb_id")
        )
        if not players.exists():
            self.stdout.write("No players have MLB or option day counts. Nothing to apply.")
            return

        pending = 0
        unchanged = 0
        skipped = 0
        for player in players:
            plan = plan_service_accrual(player)
            if plan is None:
                continue
            if plan["action"] == "skip":
                skipped += 1
                reason = SKIP_TEXT.get(plan["reason"], plan["reason"])
                self.stdout.write(f"{player.name}: {reason}. Skipped.")
                continue
            if accrual_matches(player, plan):
                unchanged += 1
                continue
            pending += 1
            before = "blank" if player.service_time is None else f"{player.service_time:.3f}"
            self.stdout.write(
                f"{player.name}: service {before} -> {plan['mls_time']}, "
                f"options {player.options} -> {plan['options']}, "
                f"option used {plan['option_used']}"
            )
        self.stdout.write(
            f"{pending} player(s) to update, {unchanged} already current, {skipped} skipped."
        )
        if pending == 0:
            return
        if not options["confirm"]:
            self.stdout.write("Pass --confirm to write service time.")
            return
        written = 0
        for player in players:
            plan = plan_service_accrual(player)
            if plan is None or plan["action"] != "apply" or accrual_matches(player, plan):
                continue
            write_service_accrual(player, plan)
            written += 1
        self.stdout.write(f"Wrote service time for {written} player(s).")
