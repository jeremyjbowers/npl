"""Load Rule 4 draft picks and slot values from the league's draft sheet.

    python manage.py load_rule4_picks --year 2027
    python manage.py load_rule4_picks --year 2027 --dry-run

Safe to run again: picks are matched on the sheet's DPID column, so a rerun
only changes picks whose club, number, or slot changed on the sheet. Rosters
and cash are not read from the sheet.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from npl import draft_picks
from npl.models import LeagueSettings


class Command(BaseCommand):
    help = (
        "Assign Rule 4 picks and slot values to clubs from the draft sheet. Safe to rerun. "
        "--year is the draft year (default: the league year). --sheet-id overrides the sheet. "
        "--dry-run reports the changes and writes nothing."
    )

    def add_arguments(self, parser):
        parser.add_argument("--year", type=int, default=None, help="Draft year. Defaults to the league year.")
        parser.add_argument("--sheet-id", default=None, help="Defaults to settings.RULE4_SHEET_ID.")
        parser.add_argument("--dry-run", action="store_true", help="Report what would change and write nothing.")

    def handle(self, *args, **options):
        year = options["year"] or LeagueSettings.year()
        sheet_id = options["sheet_id"] or settings.RULE4_SHEET_ID
        report = draft_picks.load_from_sheet(year, sheet_id=sheet_id, dry_run=options["dry_run"])
        prefix = "Would " if options["dry_run"] else ""
        self.stdout.write(
            f"{prefix}create {len(report['created'])}, update {len(report['updated'])}, "
            f"leave {len(report['unchanged'])} unchanged. "
            f"{len(report['placeholders'])} placeholder rows (PPI or comp picks not awarded yet)."
        )
        for line in report["updated"]:
            self.stdout.write(f"  updated {line}")
        for line in report["kept"]:
            self.stdout.write(self.style.WARNING(f"  kept site trade: {line}"))
        for line in report["unknown"]:
            self.stdout.write(self.style.ERROR(f"  no club on the site for {line}"))
        for key in report["missing"]:
            self.stdout.write(self.style.WARNING(f"  on the site but not on the sheet: {key}"))
