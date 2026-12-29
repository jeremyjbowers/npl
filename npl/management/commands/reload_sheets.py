import traceback

from django.apps import apps
from django.db import connection
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.conf import settings

from npl import models, utils
from npl.payroll import deferred_refresh, refresh_all
from npl.transactions.moves import manifest_executed_moves


STEPS = (
    "load_mlb_rosters",
    "initial_load_teams",
    "initial_load_npl_roster_sheet",
    "initial_load_contracts",
    "initial_load_transactions",
)


class Command(BaseCommand):
    help = (
        "Reload MLB rosters, then teams, roster sheets, contracts, and archived transactions. "
        "Takes no arguments. "
        "A failed step is reported, and the later steps still run."
    )

    def handle(self, *args, **options):
        failed = []
        with deferred_refresh(refresh_at_end=False):
            for name in STEPS:
                try:
                    call_command(name)
                except Exception:
                    failed.append(name)
                    traceback.print_exc()
            # The sheet load above writes the workbook back over the roster and
            # the cap. Posted filings are the source of truth, oldest first, so
            # a reload does not undo a move that already posted.
            manifest_executed_moves()
        # Payroll and cap space come from the contracts and ledger, never the sheet.
        refresh_all()
        if failed:
            raise CommandError(
                "These steps failed, and the rest still ran: " + ", ".join(failed) + "."
            )