"""Take two offseason free-agent groups off their clubs."""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import Exists, OuterRef

from npl import models
from npl.offseason.outrights import mls_service, reached_three_years, standing_purchase


SIX_YEARS = Decimal("6.000")


def release_candidates(year=None):
    """Players who leave a club under the two rules that are fully specified.

    A player with no contract year in the league year and service of 6.000 or
    more, and a player in the ASSIGNED OUTRIGHT section with service of 3.000
    or more. The Triple-A group that has been outrighted at 5.000 is not
    included: the sheet has no marker for a prior outright.
    """
    year = models.LeagueSettings.year() if year is None else int(year)
    has_year = models.ContractYear.objects.filter(contract__player_id=OuterRef("pk"), year=year)
    players = models.Player.objects.select_related("team").annotate(has_league_year=Exists(has_year))
    veterans = {
        player.mlb_id: player
        for player in players.filter(has_league_year=False, service_time__gte=SIX_YEARS)
    }
    outright = {}
    for player in players.filter(roster_outrighted=True).exclude(team=None):
        if not reached_three_years(player) or standing_purchase(player):
            continue
        outright[player.mlb_id] = player
    rows = []
    for mlb_id in set(veterans) | set(outright):
        player = veterans.get(mlb_id) or outright[mlb_id]
        reasons = []
        if mlb_id in veterans:
            reasons.append(f"no {year} contract year and service {player.service_time} (6.000 or more)")
        if mlb_id in outright:
            reasons.append(f"assigned outright and service {mls_service(player)} (3.000 or more)")
        rows.append((player, reasons))
    rows.sort(
        key=lambda item: (
            item[0].team.abbreviation if item[0].team_id else "",
            item[0].name or "",
            item[0].mlb_id,
        )
    )
    return year, rows


def describe(player, reasons):
    club = player.team.abbreviation if player.team_id else "no club"
    return f"{player.name} ({player.mlb_id}) — {club} — {'; '.join(reasons)}"


class Command(BaseCommand):
    help = (
        "List players who are offseason free agents under two roster rules. "
        "One group has no contract year in the league year and service of 6.000 or more. "
        "The other is assigned outright with service of 3.000 or more, "
        "unless a purchase in this league year's log still stands. "
        "Arguments, in order: --confirm. "
        "Without --confirm, nothing is changed. "
        "With --confirm, the club assignment is cleared. "
        "The roster sheet is not read. A player who already has no club is not put back on one."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Clear the club assignment. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        year, rows = release_candidates()
        if not rows:
            self.stdout.write(f"No players meet the {year} free-agent rules.")
            return

        for player, reasons in rows:
            self.stdout.write(describe(player, reasons))

        note = "The roster sheet is not read. A player who already has no club is not put back on one."
        if not options["confirm"]:
            self.stdout.write(f"{len(rows)} players. Pass --confirm to clear the club assignment.")
            self.stdout.write(note)
            return

        ids = [player.mlb_id for player, _reasons in rows]
        models.Player.objects.filter(pk__in=ids).update(team=None, is_owned=False)
        self.stdout.write(self.style.SUCCESS(f"Cleared the club assignment for {len(rows)} players."))
        self.stdout.write(note)
