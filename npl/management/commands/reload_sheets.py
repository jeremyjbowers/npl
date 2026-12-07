import traceback

from django.apps import apps
from django.db import connection
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.conf import settings

from npl import models, utils
from npl.transactions.nontenders import manifest_executed_non_tenders
from npl.transactions.purchases import manifest_executed_purchases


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
        for name in STEPS:
            try:
                call_command(name)
            except Exception:
                failed.append(name)
                traceback.print_exc()
        # The sheet predates ledger moves directors already posted. Put approved
        # purchases back on the 40-man, and keep approved non-tenders off the club.
        manifest_executed_purchases()
        manifest_executed_non_tenders()
        if failed:
            raise CommandError(
                "These steps failed, and the rest still ran: " + ", ".join(failed) + "."
            )