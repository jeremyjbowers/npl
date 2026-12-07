"""Reapply roster and cap for executed purchases and non-tenders."""

from django.core.management.base import BaseCommand

from npl.transactions.departures import manifest_executed_departures
from npl.transactions.purchases import manifest_executed_purchases


class Command(BaseCommand):
    help = (
        "Reapply roster and cap effects from executed purchases and club departures "
        "(non-tender, release, contract amnesty, retirement, death). "
        "New posts already apply on approval; use this after deploy to fix ledger moves "
        "that posted before that code shipped, or whenever books drift. "
        "The transaction ledger is the source of truth when roster sheets are not reloaded. "
        "Takes no arguments."
    )

    def handle(self, *args, **options):
        purchases = manifest_executed_purchases()
        departures = manifest_executed_departures()
        self._report("purchase", purchases)
        self._report("departure", departures)
        if not purchases and not departures:
            self.stdout.write("Every executed purchase and departure already matches the ledger.")

    def _report(self, label, applied):
        count = len(applied)
        if not count:
            return
        word = label if count == 1 else f"{label}s"
        self.stdout.write(f"Reapplied {count} executed {word}.")
        for player, salary in applied:
            name = player.name if player.name else player.mlb_id
            if salary:
                self.stdout.write(f"  {name} — ${int(salary):,}")
            else:
                self.stdout.write(f"  {name}")