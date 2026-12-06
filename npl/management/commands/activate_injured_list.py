"""Take every injured-list player off the IL for the offseason."""

from django.core.management.base import BaseCommand
from django.db.models import Q

from npl import models


# Same section titles initial_load_npl_roster_sheet reads from the team tabs.
IL_SECTIONS = (
    ("roster_7dayIL", "7-DAY INJURED LIST"),
    ("roster_56dayIL", "56-DAY INJURED LIST"),
    ("roster_eosIL", "END OF SEASON INJURED LIST"),
)


def injured_players():
    """Players the roster sheet currently has in an injured-list section."""
    flags = Q()
    for field, _title in IL_SECTIONS:
        flags |= Q(**{field: True})
    return (
        models.Player.objects.filter(flags)
        .select_related("team")
        .order_by("team__abbreviation", "name", "mlb_id")
    )


def section_names(player):
    return [title for field, title in IL_SECTIONS if getattr(player, field)]


def describe(player):
    club = player.team.abbreviation if player.team_id else "no club"
    sections = ", ".join(section_names(player))
    return f"{player.name} ({player.mlb_id}) — {club} — {sections}"


class Command(BaseCommand):
    help = (
        "List players on the 7-day, 56-day, or end-of-season injured list and name the sheet section. "
        "Arguments, in order: --confirm. "
        "Without --confirm, nothing is changed. "
        "With --confirm, those three flags are cleared and open injured-list stints are closed. "
        "reload_sheets puts the flags back until the roster sheet moves those rows."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Clear the injured-list flags and close open stints. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        players = list(injured_players())
        if not players:
            self.stdout.write("No players are on an injured list.")
            return

        for player in players:
            self.stdout.write(describe(player))

        note = (
            "The roster sheet still has these players in the injured-list sections named above. "
            "reload_sheets will put the flags back until those rows move."
        )
        if not options["confirm"]:
            self.stdout.write(
                f"{len(players)} players. Pass --confirm to clear the flags and close open injured-list stints."
            )
            self.stdout.write(note)
            return

        ids = [player.mlb_id for player in players]
        for player in players:
            player.roster_7dayIL = False
            player.roster_56dayIL = False
            player.roster_eosIL = False
            level = player.set_player_level()
            models.Player.objects.filter(pk=player.pk).update(
                roster_7dayIL=False,
                roster_56dayIL=False,
                roster_eosIL=False,
                player_level=level,
            )
        closed = models.InjuredListStint.objects.filter(player_id__in=ids, active_stint=True).update(
            active_stint=False
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Cleared {len(players)} players and closed {closed} open injured-list stints."
            )
        )
        self.stdout.write(note)
