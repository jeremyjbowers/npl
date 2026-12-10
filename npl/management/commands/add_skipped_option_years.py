"""Write option years the contract load skipped on a blank first cell."""

from django.conf import settings
from django.core.management.base import BaseCommand

from npl import models, utils
from npl.books import add_missing_option_years
from npl.sheetload import parse_team_sheet


class Command(BaseCommand):
    help = (
        "Write a club, player, or vesting option year that the contract load skipped "
        "because the foreign list leaves the first cell blank, when that year is not already stored. "
        "A year that is already stored is left alone, including one a posted decline marked. "
        "Does not set which club a player is on, does not delete contract years, "
        "and does not reload the roster. Takes no arguments."
    )

    def handle(self, *args, **options):
        added = 0
        for team in models.Team.objects.filter(active=True).exclude(tab_id="").exclude(tab_id__isnull=True):
            grid = utils.get_sheet_grid(settings.ROSTER_SHEET_ID, f"{team.tab_id}!A:V")
            if not grid:
                self.stdout.write(f"No sheet for {team.short_name}")
                continue
            wrote, skipped = add_missing_option_years(team, parse_team_sheet(grid))
            added += len(wrote)
            self.stdout.write(f"{team.short_name}: {len(wrote)} option year{'s' if len(wrote) != 1 else ''}")
            for year in wrote:
                player = year.contract.player
                label = year.salary_label or year.salary_class
                self.stdout.write(f"  {player.name} — {year.year} {label.lower()} ${year.amount:,}")
            for name in skipped:
                self.stdout.write(f"  skipped {name} — no player on the site")
        self.stdout.write(f"Wrote {added} option year{'s' if added != 1 else ''}")
