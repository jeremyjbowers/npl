from django.conf import settings
from django.core.management.base import BaseCommand

from npl import models, utils
from npl.books import _player_for, apply_roster_service, apply_service_counts
from npl.sheetload import parse_service_sheet, parse_team_sheet


def _on_club(row):
    """A sheet row updates a player only when he already belongs to a club.

    A missing player is not created. A free agent, including a non-tender
    who is on the site and off the sheet, is not given a club.
    """
    player = _player_for(row)
    if player is None or not player.team_id:
        return None
    return player


class Command(BaseCommand):
    help = (
        "Put MLS, Opt, and the status tag back to each team tab. Takes no arguments. "
        "A graduation year such as 2028 clears a copied service figure, its day counts, "
        "and a status tag the sheet does not list. A blank service cell is left alone. "
        "Day counts for everyone else come from the Service Time tab and do not replace "
        "MLS or Opt. Only a player who already has a club is written. "
        "Does not create players, does not change which club a player is on, "
        "and does not reload contracts or turn sheet reloads back on."
    )

    def handle(self, *args, **options):
        restored = 0
        for team in models.Team.objects.filter(active=True).exclude(tab_id="").exclude(tab_id__isnull=True):
            grid = utils.get_sheet(settings.ROSTER_SHEET_ID, f"{team.tab_id}!A:V", value_cutoff=None)
            if not grid:
                self.stdout.write(f"No sheet for {team}")
                continue
            parsed = parse_team_sheet(grid, include_without_contract=True)
            count = 0
            for row in parsed.get("players") or []:
                player = _on_club(row)
                if player is None:
                    continue
                if apply_roster_service(player, row):
                    count += 1
            restored += count
            self.stdout.write(f"{team.short_name}: {count} roster service rows")

        service = utils.get_sheet(settings.ROSTER_SHEET_ID, "Service Time!A:R", value_cutoff=None)
        if service:
            for record in parse_service_sheet(service):
                player = _on_club(record)
                if player is None:
                    continue
                apply_service_counts(player, record)
            self.stdout.write(f"Service time rows: {len(service) - 1}")
        self.stdout.write(f"Restored {restored} players")
