"""Reapply roster and cap for filings that post without a director."""

from collections import defaultdict

from django.core.management.base import BaseCommand

from npl.transactions.moves import manifest_executed_moves

LABELS = {
    "purchase_contract": "purchase",
    "non_tender": "non-tender",
    "release": "release",
    "option_minors": "option",
    "recall_option": "recall",
    "il_7": "7-day IL",
    "il_56": "56-day IL",
    "il_eos": "end-of-season IL",
    "restricted_place": "restricted list",
    "trade": "traded player",
    "roster_correction": "roster correction",
}


class Command(BaseCommand):
    help = (
        "Reapply roster and cap effects from filings that post without a director. "
        "New posts already apply when the club files them; use this after deploy to fix "
        "ledger moves that posted before that code shipped, or whenever books drift. "
        "The transaction ledger is the source of truth when roster sheets are not reloaded. "
        "Takes no arguments."
    )

    def handle(self, *args, **options):
        grouped = defaultdict(list)
        for kind, player, salary in manifest_executed_moves():
            grouped[kind].append((player, salary))
        for kind, applied in grouped.items():
            self._report(LABELS.get(kind, kind), applied)
        if not grouped:
            self.stdout.write("Every posted filing already matches the ledger.")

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