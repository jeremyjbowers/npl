from collections import Counter

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db_transaction

from npl import models, utils
from npl.transactions.catalog import get_kind, normalize_sheet_type
from npl.transactions.commit_check import log_bounds
from npl.transactions.clubs import franchise_number
from npl.transactions.trades import persist_archive_trades
from npl.transactions.sheet_rows import default_archive_years, parse_transaction_row


def read_tab(title):
    """Rows of one transaction tab, or None when the workbook has no such tab."""
    from googleapiclient.errors import HttpError

    try:
        return utils.get_sheet(settings.LEAGUE_SHEET_ID, f"{title}!A:H", value_cutoff=None) or []
    except HttpError as error:
        status = getattr(getattr(error, "resp", None), "status", None)
        if str(status) == "400" and "Unable to parse range" in str(error):
            return None
        raise


class Command(BaseCommand):
    help = (
        "Load archived transactions from the league-year sheet and the two years before, then put trade lines back under their trades. "
        "Optional argument: --year, which can be repeated. "
        "The default is the league year and the two years before it. A missing tab is skipped."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--year",
            action="append",
            type=int,
            dest="years",
            help="Sheet year to load. Repeat for more than one. Default: the league year and the two years before.",
        )

    def handle(self, *args, **options):
        years = options["years"] or list(default_archive_years())

        # Read every tab before touching the ledger. A tab that is missing
        # is skipped; any other read error stops here, so a failed read can
        # never leave the site with no archived transactions.
        tabs = []
        for year in years:
            title = f"{year} Transactions"
            rows = read_tab(title)
            if rows is None:
                self.stdout.write(f"{title}: no such tab, skipped.")
                continue
            tabs.append((year, title, rows))
        if not tabs:
            raise CommandError(
                "None of the transaction tabs could be read, so the archived transactions were left as they were."
            )

        loaded = 0
        skipped = 0
        unmatched = Counter()
        unknown_types = Counter()
        with db_transaction.atomic():
            deleted, _ = models.Transaction.objects.filter(is_archive_transaction=True).delete()
            if deleted:
                self.stdout.write(f"Removed {deleted} previously archived transactions.")
            for year, title, rows in tabs:
                window_start, window_end = log_bounds(year)
                year_loaded = 0
                for row in rows:
                    payload = parse_transaction_row(row)
                    if payload is None:
                        skipped += 1
                        continue
                    if payload["date"] < window_start or payload["date"] > window_end:
                        skipped += 1
                        continue
                    code = normalize_sheet_type(payload["raw_transaction_type"])
                    if code:
                        kind = get_kind(code)
                        transaction_type, _ = models.TransactionType.objects.get_or_create(
                            code=code,
                            defaults={
                                "transaction_type": kind["label"],
                                "category": kind["category"],
                                "requires_agreement": kind["requires_agreement"],
                                "requires_contract": kind["requires_contract"],
                            },
                        )
                    else:
                        unknown_types[payload["raw_transaction_type"]] += 1
                        transaction_type, _ = models.TransactionType.objects.get_or_create(
                            transaction_type=payload["raw_transaction_type"]
                        )
                    if payload["raw_team"] and franchise_number(payload["raw_team"]) is None:
                        unmatched[payload["raw_team"]] += 1
                    if payload["raw_acquiring_team"] and franchise_number(payload["raw_acquiring_team"]) is None:
                        unmatched[payload["raw_acquiring_team"]] += 1
                    transaction = models.Transaction(**payload)
                    transaction.transaction_type = transaction_type
                    transaction.save()
                    year_loaded += 1
                loaded += year_loaded
                self.stdout.write(f"{title}: {year_loaded} transactions.")

            # The delete above cut every archived trade off from its pieces.
            # Put the new rows back under those trades (or new ones).
            trades = persist_archive_trades()
            self.stdout.write(
                f"Trades: {trades['reattached']} reattached, {trades['trades']} created, "
                f"{trades['receipts']} ledger lines attached."
            )

        self.stdout.write(self.style.SUCCESS(f"Loaded {loaded} archived transactions."))
        if unknown_types:
            self.stdout.write("Unrecognized transaction labels:")
            for label, count in unknown_types.most_common():
                self.stdout.write(f"  {count:5} {label}")
        if unmatched:
            self.stdout.write("Club names that are not one of the 24 franchises:")
            for label, count in unmatched.most_common():
                self.stdout.write(f"  {count:5} {label}")
        else:
            self.stdout.write("Every club name matched a franchise number.")
