"""Bring releases, non-tenders, declines, and amnesties posted before PR 158 up to the rules.

Before December 28, 2026 the site posted these without two effects:

- A release gave back the player's whole salary. The releasing club still
  owes guaranteed and player-option years, a club or vesting option's
  buyout, and termination pay on a non-guaranteed salary released after
  the non-tender deadline (NPL Rules 8.4.1.1, 8.4.2.1).
- Carried salary on a player who was non-tendered, had his option
  declined, was amnestied, or was released with termination pay stayed on
  both clubs' books (8.7.5.2.2-3, and the league office's amnesty ruling).

``--dry-run`` lists each player, club, and dollar change and writes
nothing. Without it the same changes are stored on each proposal, so a
sheet reload replays them like a filing posted today. A proposal that was
already corrected, or posted after the fix, is skipped.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from npl import models
from npl.transactions.league_moves import (
    _sheet_label,
    _terms,
    _carried_line,
    note_carried_wipe,
    record_release,
    release_obligations,
    releases_with_termination_pay,
    write_release_books,
)

WIPE_KINDS = ("non_tender", "decline_option", "contract_amnesty")


def _on_date(proposal):
    if proposal.effective_date:
        return proposal.effective_date
    if proposal.executed_at:
        return proposal.executed_at.date()
    return None


def _carried_lines(player, from_year):
    label = _sheet_label(player)
    if not label:
        return []
    return [
        line
        for line in models.ClubLedgerEntry.objects.filter(
            book=models.ClubLedgerEntry.PAYROLL, label=label, year__gte=int(from_year)
        ).select_related("team")
        if _carried_line(line.label, line.detail)
    ]


def _money(amount):
    sign = "-" if amount < 0 else "+"
    return f"{sign}${abs(int(amount)):,}"


def plan():
    """[(proposal, player, kind, [change sentences], apply)] for every posted move to correct."""
    league_year = models.LeagueSettings.year()
    teams = {team.pk: team.short_name for team in models.Team.objects.all()}
    found = []
    proposals = (
        models.TransactionProposal.objects.filter(
            kind__in=("release", *WIPE_KINDS), status=models.TransactionProposal.EXECUTED
        )
        .select_related("originating_team")
        .order_by("executed_at", "id")
    )
    for proposal in proposals:
        terms = _terms(proposal)
        team = proposal.originating_team
        if team is None:
            continue
        for asset in proposal.assets.select_related("player").filter(asset_type="player"):
            player = asset.player
            if player is None or player.team_id == team.id:
                continue
            key = str(player.pk)
            changes = []
            if proposal.kind == "release":
                if key in (terms.get("release_owed") or {}):
                    continue
                rows = release_obligations(player, team, _on_date(proposal))
                for year, book, detail, amount, team_id in rows:
                    where = "cash" if book == models.ClubLedgerEntry.CASH else f"{year} payroll"
                    changes.append(f"{teams.get(team_id, team_id)} {where} {_money(amount)} ({detail})")
                wipe = releases_with_termination_pay(rows)
            else:
                if key in (terms.get("carried_wiped") or {}):
                    continue
                wipe = True
            if wipe:
                for line in _carried_lines(player, league_year):
                    changes.append(
                        f"{line.team.short_name} {line.year} payroll {_money(-line.amount)} (carried salary removed: {line.detail})"
                    )
            if changes:
                found.append((proposal, player, changes))
    return found


def apply(proposal, player):
    team = proposal.originating_team
    league_year = models.LeagueSettings.year()
    with transaction.atomic():
        if proposal.kind == "release":
            record_release(proposal, player, team)
            write_release_books(proposal)
        else:
            note_carried_wipe(proposal, player, league_year)


class Command(BaseCommand):
    help = (
        "Correct releases, non-tenders, declined options, and amnesties posted before the "
        "December 2026 ledger fix. --dry-run lists each player, club, and dollar change and writes nothing."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="List the changes and write nothing.")

    def handle(self, *args, **options):
        rows = plan()
        if not rows:
            self.stdout.write("Nothing to correct.")
            return
        for proposal, player, changes in rows:
            self.stdout.write(
                f"#{proposal.pk} {proposal.kind_label} "
                f"{player.name} ({proposal.originating_team.short_name}, {_on_date(proposal)}):"
            )
            for change in changes:
                self.stdout.write(f"    {change}")
            if not options["dry_run"]:
                apply(proposal, player)
        verb = "Would correct" if options["dry_run"] else "Corrected"
        self.stdout.write(f"{verb} {len(rows)} posted moves.")
