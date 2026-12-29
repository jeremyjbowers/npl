"""Keep the buyout on decline filings that posted before the site stored it."""

from django.core.management.base import BaseCommand

from npl.transactions.declines import record_posted_buyouts


class Command(BaseCommand):
    help = (
        "For each posted decline-option filing whose buyout is not stored on the filing: "
        "when its cash ledger line ('Buyout, declined YYYY option (proposal #N)') is already "
        "on the ledger, store the amount on the filing so a sheet reload writes the line "
        "again, and leave cash alone. A filing with no line is listed and left alone, "
        "unless --charge-missing is given, which writes the line and debits cash once. "
        "A filing whose contract_terms has buyout_hold set is skipped. "
        "Does not read the Google sheet and does not change any roster."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--charge-missing",
            action="store_true",
            help="Write the cash line and debit the buyout for filings that have no line yet.",
        )

    def handle(self, *args, **options):
        recorded, charged, missing = record_posted_buyouts(
            charge_missing=options["charge_missing"]
        )
        for title, rows in (
            ("Stored, line already on the ledger, cash unchanged", recorded),
            ("Charged, line written and cash debited", charged),
            ("No line yet, left alone (use --charge-missing)", missing),
        ):
            if not rows:
                continue
            self.stdout.write(f"{title}:")
            for proposal, player, amount in rows:
                club = proposal.originating_team.short_name if proposal.originating_team else ""
                name = player.name or player.mlb_id
                self.stdout.write(f"  proposal #{proposal.pk} {club}: {name}, ${int(amount):,}")
        if not (recorded or charged or missing):
            self.stdout.write("Every posted decline buyout is already stored.")
