"""List, and with --confirm write, tender labels for league-year salaries."""

from django.core.management.base import BaseCommand

from npl.offseason import tender_labels

SHORT = {
    "pre_arb_0": "pa0",
    "pre_arb_1": "pa1",
    "pre_arb_2": "pa2",
    "arbitration": "arb",
    "guaranteed": "gtd",
}


class Command(BaseCommand):
    help = (
        "Relabel league-year arbitration and pre-arbitration renewals that were "
        "stored as guaranteed (NPL Rules 5.1, 5.3, 8.4.2). Payroll and cap space "
        "do not change. Lists three groups: relabel, unclear (left alone), and "
        "check (already labeled a tender but looks like a signed deal). "
        "Arguments: --year, --club ABBR, --group relabel|unclear|check, --compact, "
        "--include-unclear, --fix-check, --keep MLBID,MLBID, --confirm. "
        "Without --confirm, nothing is written."
    )

    def add_arguments(self, parser):
        parser.add_argument("--year", type=int, default=None)
        parser.add_argument("--club", default=None, help="Club abbreviation, such as DUR.")
        parser.add_argument("--group", default=None, choices=["relabel", "unclear", "check"])
        parser.add_argument(
            "--compact",
            action="store_true",
            help="One short line per player (fits a scheduled-job log for one club).",
        )
        parser.add_argument(
            "--include-unclear",
            action="store_true",
            help="With --confirm, also relabel the unclear group to its suggested class.",
        )
        parser.add_argument(
            "--fix-check",
            action="store_true",
            help="With --confirm, set the check group (tender label, 6+ years or signed) to guaranteed.",
        )
        parser.add_argument("--keep", default="", help="Comma-separated mlb_ids never to change.")
        parser.add_argument("--confirm", action="store_true", help="Write the relabel group.")

    def handle(self, *args, **options):
        result = tender_labels.plan(year=options["year"], club=options["club"])
        rows = result["rows"]
        if options["group"]:
            rows = [row for row in rows if row["group"] == options["group"]]
        compact = options["compact"]
        for row in rows:
            service = "-" if row["service"] is None else f"{row['service']:.3f}"
            amount = row["amount"] or 0
            if compact:
                new = SHORT.get(row["new_class"], row["new_class"] or "")
                self.stdout.write(
                    f"{row['group'][0].upper()} {row['player']}|{service}|{amount}|{new}|{row['reason'][:40]}"
                )
            else:
                change = f"{row['current']} -> {row['new_class']}" if row["new_class"] else row["current"]
                self.stdout.write(
                    f"{row['group']:8} {row['club']:4} {row['player']} (service {service}, ${amount:,}): "
                    f"{change}. {row['reason']}. [ContractYear {row['id']}]"
                )
        counts = {}
        for row in rows:
            counts[row["group"]] = counts.get(row["group"], 0) + 1
        line = result["super_two"]
        line_text = "none" if line is None else f"{line:.3f}"
        self.stdout.write(
            f"{result['year']}: relabel {counts.get('relabel', 0)}, unclear {counts.get('unclear', 0)}, "
            f"check {counts.get('check', 0)}. Super Two line {line_text}."
        )
        if options["confirm"]:
            changed = tender_labels.apply(
                rows,
                include_unclear=options["include_unclear"],
                fix_check=options["fix_check"],
                keep=options["keep"].split(","),
            )
            self.stdout.write(f"Relabeled {changed} salaries. Payroll and cap space are unchanged.")
        else:
            self.stdout.write("Nothing written. Pass --confirm to relabel.")
