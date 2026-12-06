"""Five-year players in the minors elect free agency at the end of the year."""

from django.core.management.base import BaseCommand
from django.db.models import Q

from npl import models

MINOR_ASSIGNMENTS = ("roster_outrighted", "roster_tripleA", "roster_tripleA_option")


def veterans_in_the_minors():
    """5+ service players a club sent to Triple-A or tried to outright.

    A five-year player still on the major-league roster is not in this list.
    Under five years, an outright can clear and he stays in the organization.
    """
    minors = Q()
    for field in MINOR_ASSIGNMENTS:
        minors |= Q(**{field: True})
    return (
        models.Player.objects.filter(five_plus_service=True)
        .filter(minors)
        .exclude(team=None)
        .select_related("team")
        .order_by("team__abbreviation", "name", "mlb_id")
    )


def describe(player):
    club = player.team.abbreviation if player.team_id else "no club"
    spots = [name for name in MINOR_ASSIGNMENTS if getattr(player, name)]
    return f"{player.name} ({player.mlb_id}) — {club} — {', '.join(spots)}"


def elect(player):
    for field in models.Player._meta.fields:
        if field.name.startswith("roster_"):
            setattr(player, field.name, False)
    player.team = None
    player.is_owned = False
    player.save()


class Command(BaseCommand):
    help = (
        "List players with five or more years of service who are in Triple-A "
        "or assigned outright. They elect free agency at the end of the year. "
        "Arguments, in order: --confirm. "
        "Without --confirm, nothing is changed. "
        "With --confirm, they come off the club. "
        "reload_sheets puts them back until the roster sheet moves those rows. "
        "The five-year flag stays set so a repurchase still refuses an outright."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Take these players off their clubs. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        players = list(veterans_in_the_minors())
        if not players:
            self.stdout.write("No five-year players are in the minors.")
            return
        for player in players:
            self.stdout.write(describe(player))
        if not options["confirm"]:
            self.stdout.write(f"{len(players)} player(s). Pass --confirm to take them off their clubs.")
            return
        for player in players:
            elect(player)
        self.stdout.write(f"Elected free agency: {len(players)}.")
