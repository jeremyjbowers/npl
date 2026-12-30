"""League-year tender renewals stored as guaranteed are relabeled; signed deals are not."""

from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from npl.models import Contract, ContractYear, Player, Team
from npl.offseason import tender_labels
from npl.payroll import counted_contract_years

YEAR = 2027


class TenderLabelTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(full_name="Bosses", short_name="Bosses", abbreviation="BOS")
        self.other = Team.objects.create(full_name="Rats", short_name="Rats", abbreviation="RAT")

    def deal(self, name, service, years, notes="", team=None, player_team="same"):
        team = team or self.team
        player = Player.objects.create(
            mlb_id=str(600000 + Player.objects.count()),
            name=name,
            first_name=name.split()[0],
            last_name=name.split()[-1],
            team=team if player_team == "same" else player_team,
            roster_40man=True,
            service_time=None if service is None else Decimal(service),
        )
        contract = Contract.objects.create(player=player, team=team, notes=notes)
        rows = {}
        for year, amount, klass in years:
            rows[year] = ContractYear.objects.create(contract=contract, year=year, amount=amount, salary_class=klass)
        return rows

    def verdicts(self):
        result = tender_labels.plan(year=YEAR)
        return {row["player"]: row for row in result["rows"]}

    def test_groups(self):
        self.deal("Jared Jones", "2.150", [(2026, 1_200_000, "arbitration"), (2027, 1_507_804, "guaranteed")])
        self.deal("Ben Rice", "1.050", [(2026, 870_000, "pre_arb_1"), (2027, 956_340, "guaranteed")])
        self.deal("Peyton Gray", "0.083", [(2026, 760_000, "guaranteed"), (2027, 798_000, "guaranteed")])
        self.deal("Fresh Call", "0.010", [(2027, 780_000, "guaranteed")])
        self.deal("Signed Guy", "1.000", [(2026, 5_000_000, "guaranteed"), (2027, 6_000_000, "guaranteed")], notes="Offseason FA (2026)")
        self.deal("Mystery Deal", "2.050", [(2026, 3_000_000, "guaranteed"), (2027, 4_000_000, "guaranteed")])
        self.deal("Long Deal", "3.000", [(2026, 1_000_000, "pre_arb_2"), (2027, 6_000_000, "guaranteed"), (2028, 9_000_000, "guaranteed")])
        self.deal("Veteran", "7.000", [(2026, 9_000_000, "arbitration"), (2027, 12_000_000, "guaranteed")])
        self.deal("No Service", None, [(2027, 780_000, "guaranteed")])
        self.deal("Big Arb", "5.000", [(2026, 8_000_000, "arbitration"), (2027, 21_000_000, "guaranteed")])
        self.deal("Wrong Way", "11.000", [(2027, 21_775_000, "arbitration")])
        self.deal("In Season", "0.100", [(2026, 760_000, "guaranteed"), (2027, 798_000, "guaranteed")], notes="In Season FA (2026)")
        self.deal("Offseason Deal", "1.000", [(2026, 2_000_000, "guaranteed"), (2027, 2_000_000, "guaranteed")], notes="Offseason FA (2026)")
        self.deal("Extended", "2.500", [(2026, 900_000, "pre_arb_2"), (2027, 5_000_000, "guaranteed")], notes="Extension")
        self.deal("Gone Player", "1.000", [(2026, 760_000, "pre_arb_0"), (2027, 800_000, "guaranteed")], player_team=self.other)

        rows = self.verdicts()
        self.assertEqual(rows["Jared Jones"]["group"], "relabel")
        self.assertEqual(rows["Jared Jones"]["new_class"], "arbitration")
        self.assertEqual(rows["Ben Rice"]["new_class"], "pre_arb_1")
        self.assertEqual(rows["Peyton Gray"]["new_class"], "pre_arb_0")
        self.assertEqual(rows["Fresh Call"]["new_class"], "pre_arb_0")
        self.assertEqual(rows["Mystery Deal"]["group"], "unclear")
        self.assertEqual(rows["No Service"]["group"], "unclear")
        self.assertEqual(rows["Big Arb"]["group"], "unclear")
        self.assertEqual(rows["Wrong Way"]["group"], "check")
        self.assertEqual(rows["In Season"]["new_class"], "pre_arb_0")
        self.assertEqual(rows["Offseason Deal"]["group"], "unclear")
        self.assertEqual(rows["Signed Guy"]["group"], "unclear")
        for name in ("Extended", "Long Deal", "Veteran", "Gone Player"):
            self.assertNotIn(name, rows)

    def test_confirm_writes_only_relabel_and_keeps_payroll(self):
        jones = self.deal("Jared Jones", "3.150", [(2026, 1_200_000, "arbitration"), (2027, 1_507_804, "guaranteed")])
        mystery = self.deal("Mystery Deal", "2.050", [(2026, 3_000_000, "guaranteed"), (2027, 4_000_000, "guaranteed")])
        before = sorted(counted_contract_years(self.team, YEAR).values_list("id", "amount"))

        out = StringIO()
        call_command("relabel_tender_salaries", "--year", str(YEAR), stdout=out)
        jones[2027].refresh_from_db()
        self.assertEqual(jones[2027].salary_class, "guaranteed")
        self.assertIn("Nothing written", out.getvalue())

        call_command("relabel_tender_salaries", "--year", str(YEAR), "--confirm", stdout=StringIO())
        jones[2027].refresh_from_db()
        mystery[2027].refresh_from_db()
        self.assertEqual(jones[2027].salary_class, "arbitration")
        self.assertEqual(mystery[2027].salary_class, "guaranteed")
        after = sorted(counted_contract_years(self.team, YEAR).values_list("id", "amount"))
        self.assertEqual(before, after)

    def test_compact_club_output(self):
        self.deal("Jared Jones", "3.150", [(2026, 1_200_000, "arbitration"), (2027, 1_507_804, "guaranteed")])
        out = StringIO()
        call_command("relabel_tender_salaries", "--year", str(YEAR), "--club", "bos", "--compact", stdout=out)
        self.assertIn("R Jared Jones|3.150|1507804|arb|", out.getvalue())

    def test_include_unclear_fix_check_and_keep(self):
        mystery = self.deal("Mystery Deal", "1.500", [(2026, 3_000_000, "guaranteed"), (2027, 4_000_000, "guaranteed")])
        kept = self.deal("Kept Deal", "1.000", [(2026, 2_000_000, "guaranteed"), (2027, 2_500_000, "guaranteed")], notes="Offseason FA (2026)")
        fresh = self.deal("No Service", None, [(2027, 780_000, "guaranteed")])
        wrong = self.deal("Wrong Way", "11.000", [(2027, 21_775_000, "arbitration")])
        keep_id = kept[2027].contract.player.mlb_id
        call_command(
            "relabel_tender_salaries", "--year", str(YEAR), "--include-unclear", "--fix-check",
            "--keep", keep_id, "--confirm", stdout=StringIO(),
        )
        for rows in (mystery, kept, fresh, wrong):
            rows[2027].refresh_from_db()
        self.assertEqual(mystery[2027].salary_class, "pre_arb_1")
        self.assertEqual(kept[2027].salary_class, "guaranteed")
        self.assertEqual(fresh[2027].salary_class, "pre_arb_0")
        self.assertEqual(wrong[2027].salary_class, "guaranteed")
