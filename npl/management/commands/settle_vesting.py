"""Apply vesting marks that are already written on the contract terms."""

from django.core.management.base import BaseCommand

from npl.transactions.vesting import MET, MISSED, settle_known_vests


class Command(BaseCommand):
    help = (
        "Lock a vesting year whose contract terms say it vested, and turn a "
        "vesting year whose terms say it did not vest into a club option. "
        "A condition such as 'Vests with 50 IP' is not a result and is left alone. "
        "Does not read stats, does not read the Google sheet, does not set which "
        "club a player is on, and does not create players. Takes no arguments."
    )

    def handle(self, *args, **options):
        changed = settle_known_vests()
        if not changed:
            self.stdout.write("No vesting year has a marked result.")
            return
        word = "year" if len(changed) == 1 else "years"
        self.stdout.write(f"Settled {len(changed)} vesting {word}.")
        for year, result in changed:
            player = year.contract.player
            name = player.name if player.name else player.mlb_id
            if result == MET:
                outcome = "locked as salary"
            elif result == MISSED:
                outcome = "club option"
            else:
                outcome = result
            self.stdout.write(f"  {name} {year.year} — {outcome}")
