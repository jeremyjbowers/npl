"""Fill blank NPL service time on unowned players from the sheet's Free Agents tab."""

from django.core.management.base import BaseCommand
from django.db import transaction

from npl import free_agent_mls


class Command(BaseCommand):
    help = (
        "Dry run unless --confirm. Fill blank MLS on unowned players from the league sheet's "
        "2027 Free Agents tab (a decimal sets MLS and service time; a year sets the MLS year). "
        "Replaces a site figure only with a larger sheet figure (MLS only goes up), and writes short ones (9.09) as x.xxx (9.090). Lists blanks left over: players never on an NPL "
        "club (the page shows 0.000) and players with an NPL history for staff to settle. --names caps the names printed per group."
    )

    def add_arguments(self, parser):
        parser.add_argument("--confirm", action="store_true", help="Write the changes.")
        parser.add_argument("--names", type=int, default=15, help="Most names to print per group.")

    def handle(self, *args, **options):
        from npl import free_agents

        payload = free_agents.load_free_agent_sheet()
        if payload.get("error"):
            self.stderr.write(payload["error"])
            return
        result = free_agent_mls.plan(payload)
        limit = options["names"]
        for player, value in result["raises"][:limit]:
            self.stdout.write(f"  up {player.mls_time} -> {value}  {player.name} ({player.mlb_id})")
        for player, value in result["short"][:limit]:
            self.stdout.write(f"  x.xxx {player.mls_time} -> {value}  {player.name} ({player.mlb_id})")
        for player, value in result["fills"][:limit]:
            self.stdout.write(f"  MLS {value}  {player.name} ({player.mlb_id})")
        for player, value in result["years"][:limit]:
            self.stdout.write(f"  year {value}  {player.name} ({player.mlb_id})")
        self.stdout.write("NPL history, no figure on the sheet:")
        for player in result["leftovers"][:limit]:
            self.stdout.write(f"  {player.name} ({player.mlb_id})")
        if options["confirm"]:
            with transaction.atomic():
                free_agent_mls.apply(result)
        # Last, so a job log that keeps only the tail still has it.
        verb = "Filled" if options["confirm"] else "Would fill"
        self.stdout.write(
            f"{verb}: MLS {len(result['fills'])}, MLS year {len(result['years'])}, "
            f"x.xxx format {len(result['short'])}, raised to the sheet {len(result['raises'])}. "
            f"Still blank: never on an NPL club {len(result['never_npl'])}, "
            f"NPL history {len(result['leftovers'])}."
        )

