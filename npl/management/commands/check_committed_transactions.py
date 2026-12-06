"""Report committed purchases the roster and the cap do not show."""

from django.conf import settings
from django.core.management.base import BaseCommand

from npl import models
from npl.transactions.commit_check import check_log
from npl.transactions.purchases import apply_purchase


class Command(BaseCommand):
    help = (
        "Read the league-year transaction log and list committed purchases whose player, "
        "club, or cap effect is missing or wrong. A committed purchase should put the player "
        "on that club's 40-man and lower cap space by his league-year salary. "
        "Other log rows stay on the ledger. "
        "Arguments, in order: --year, --repair. "
        "Without --repair, nothing is changed. "
        "--repair reapplies an approved purchase that is not already on the 40-man. "
        "It uses the approval path and does not invent a second one."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--year",
            type=int,
            default=None,
            help=(
                "League year of the log. Default: the league year. "
                "The log runs from the previous October 1 through December 31 of that year."
            ),
        )
        parser.add_argument(
            "--repair",
            action="store_true",
            help=(
                "Reapply approved purchases that are not already on the 40-man. "
                "Omit to print the list only."
            ),
        )

    def handle(self, *args, **options):
        year = options["year"] if options["year"] is not None else int(settings.LEAGUE_YEAR)
        report = check_log(year)
        self._print_report(report)
        if not options["repair"]:
            self.stdout.write("Dry run: nothing was changed.")
            return
        applied, unchanged = _reapply(report.findings)
        self.stdout.write(
            f"Reapplied {applied} approved purchase{'' if applied == 1 else 's'}."
        )
        if unchanged:
            self.stdout.write(f"Left {unchanged} listed row{'' if unchanged == 1 else 's'} unchanged.")
        again = check_log(year)
        if not again.findings:
            self.stdout.write("After the repair, every committed purchase is on the club 40-man and the cap.")
            return
        self.stdout.write("Still missing or wrong:")
        for finding in again.findings:
            self.stdout.write(finding.line())

    def _print_report(self, report):
        purchase_word = "purchase" if report.purchases == 1 else "purchases"
        self.stdout.write(
            f"{report.year} transaction log, {report.start.isoformat()} through {report.end.isoformat()}: "
            f"{report.rows} rows, {report.purchases} committed {purchase_word}."
        )
        if report.purchases == 0:
            self.stdout.write("No committed purchases in this log.")
            return
        if not report.findings:
            self._print_clean(report)
            return
        for finding in report.findings:
            self.stdout.write(finding.line())
        count = len(report.findings)
        word = "purchase" if count == 1 else "purchases"
        self.stdout.write(
            f"{count} committed {word} with a missing or wrong player, club, or cap effect."
        )

    def _print_clean(self, report):
        if report.followed == report.purchases:
            verb = "was" if report.followed == 1 else "were"
            noun = "purchase" if report.followed == 1 else "purchases"
            current = "that purchase is" if report.followed == 1 else "those purchases are"
            self.stdout.write(
                f"{report.followed} committed {noun} {verb} followed by a later move, "
                f"so {current} not the current roster effect."
            )
            return
        if report.followed:
            verb = "was" if report.followed == 1 else "were"
            noun = "purchase" if report.followed == 1 else "purchases"
            self.stdout.write(
                "Every committed purchase still in force is on the club 40-man, "
                "and cap space reflects his league-year salary."
            )
            self.stdout.write(f"{report.followed} committed {noun} {verb} followed by a later move.")
            return
        self.stdout.write(
            "Every committed purchase is on the club 40-man, and cap space reflects his league-year salary."
        )


def _reapply(findings):
    """Call the approval path for each listed purchase. Do not write a second version of it."""
    seen = set()
    applied = 0
    unchanged = 0
    for finding in findings:
        if not finding.proposal_id or finding.proposal_id in seen:
            if not finding.proposal_id:
                unchanged += 1
            continue
        seen.add(finding.proposal_id)
        proposal = models.TransactionProposal.objects.filter(pk=finding.proposal_id).first()
        if (
            proposal is None
            or proposal.kind != "purchase_contract"
            or proposal.status != models.TransactionProposal.EXECUTED
        ):
            unchanged += 1
            continue
        if apply_purchase(proposal):
            applied += 1
        else:
            unchanged += 1
    return applied, unchanged
