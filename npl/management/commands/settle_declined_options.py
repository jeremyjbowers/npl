"""Settle option declines that posted before the roster and cap followed."""

from django.core.management.base import BaseCommand

from npl.transactions.declines import heal_posted_declines


class Command(BaseCommand):
    help = (
        "Settle decline-option filings that already posted. "
        "The option year is already declined, so this takes him off the roster "
        "stops counting that salary, and debits the buyout from cash, once, without filing again. "
        "A guaranteed year after the declined year keeps him on the roster. "
        "Does not read the Google sheet, does not set which club a player is on, "
        "does not create players, and does not reload the roster. Takes no arguments."
    )

    def handle(self, *args, **options):
        applied = heal_posted_declines()
        if not applied:
            self.stdout.write("Every posted decline already matches the roster.")
            return
        word = "option" if len(applied) == 1 else "options"
        self.stdout.write(f"Settled {len(applied)} declined {word}.")
        for player, salary, stayed, buyout in applied:
            name = player.name if player.name else player.mlb_id
            if stayed:
                line = f"  {name} — stays on the roster, a later guaranteed year still binds him"
            else:
                line = f"  {name} — off the roster"
            if salary:
                line += f", ${int(salary):,} back to cap space"
            if buyout:
                line += f", ${int(buyout):,} buyout from cash"
            self.stdout.write(line)
