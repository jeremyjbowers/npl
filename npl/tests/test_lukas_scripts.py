"""The service-time arithmetic and pre-arb raises from Lukas's 2026 scripts."""

from datetime import date
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from npl.models import Contract, ContractYear, Player, Team
from npl.offseason.raises import percentile, pre_arb_salary, super_two_line
from npl.offseason.service_accrual import (
    COUNTED_TRANSACTIONS,
    ending_service,
    following_monday,
    season_length,
)


class ServiceAccrualTests(SimpleTestCase):
    def test_a_full_season_of_days_is_one_year(self):
        result = ending_service(0, 0, 172, 0, 0, 3)
        self.assertEqual(result["service"], 1.0)
        self.assertEqual(result["options"], 3)
        self.assertFalse(result["option_used"])

    def test_days_carry_in_the_thousandths(self):
        result = ending_service(3, 0.085, 10, 0, 0, 2)
        self.assertEqual(result["service"], 3.095)

    def test_an_option_under_21_days_counts_as_service(self):
        result = ending_service(0, 0, 0, 14, 1, 3)
        self.assertEqual(result["mlb_days"], 14)
        self.assertEqual(result["option_days"], 0)
        self.assertFalse(result["option_used"])
        self.assertEqual(result["options"], 3)
        self.assertEqual(result["service"], 0.014)

    def test_an_option_of_21_days_spends_an_option(self):
        result = ending_service(1, 0, 100, 21, 1, 3)
        self.assertEqual(result["mlb_days"], 100)
        self.assertEqual(result["option_days"], 21)
        self.assertTrue(result["option_used"])
        self.assertEqual(result["options"], 2)
        self.assertEqual(result["service"], 1.1)

    def test_five_years_sets_options_to_99(self):
        result = ending_service(4, 0.172, 0, 0, 0, 1)
        self.assertEqual(result["service"], 5.0)
        self.assertEqual(result["options"], 99)

    def test_the_2026_window_and_monday_snap(self):
        self.assertEqual(season_length(), 188)
        self.assertEqual(following_monday(date(2026, 3, 23)), date(2026, 3, 23))
        self.assertEqual(following_monday(date(2026, 3, 25)), date(2026, 3, 30))

    def test_restricted_list_and_rule_5_return_are_separate_labels(self):
        self.assertIn("Restricted List: Place", COUNTED_TRANSACTIONS)
        self.assertIn("Rule 5 Return Accepted", COUNTED_TRANSACTIONS)
        self.assertNotIn("Restricted List: PlaceRule 5 Return Accepted", COUNTED_TRANSACTIONS)


class PreArbRaiseTests(SimpleTestCase):
    def test_the_three_bands_and_the_minimum(self):
        self.assertEqual(pre_arb_salary(800_000, 0.5, super_two=2.5, new_minimum=780_000), 840_000)
        self.assertEqual(pre_arb_salary(700_000, 0.5, super_two=2.5, new_minimum=780_000), 780_000)
        self.assertEqual(pre_arb_salary(800_000, 1.5, super_two=2.5, new_minimum=780_000), 880_000)
        self.assertEqual(pre_arb_salary(800_000, 2.1, super_two=2.5, new_minimum=780_000), 920_000)

    def test_outright_and_non_roster_do_not_get_the_percentage(self):
        self.assertEqual(
            pre_arb_salary(800_000, 1.2, outright=True, super_two=2.5, new_minimum=780_000),
            800_000,
        )
        self.assertEqual(
            pre_arb_salary(700_000, 0.4, non_roster=True, super_two=2.5, new_minimum=780_000),
            780_000,
        )

    def test_super_two_and_above_is_arbitration(self):
        self.assertIsNone(pre_arb_salary(2_000_000, 2.6, super_two=2.5, new_minimum=780_000))
        figures = [2.0, 2.1, 2.2, 2.5, 2.9]
        self.assertEqual(percentile(figures, 78), 2.5)
        self.assertEqual(super_two_line(figures + [1.5, 6.0]), 2.5)
        self.assertIsNone(super_two_line([1.0, 4.0]))


class ProjectRaisesTests(TestCase):
    def test_confirm_writes_the_next_year_and_skips_arbitration(self):
        team = Team.objects.create(full_name="Raise Club", short_name="Raise", abbreviation="RSE")
        pre = Player.objects.create(
            mlb_id="111111",
            name="Young Hitter",
            first_name="Young",
            last_name="Hitter",
            team=team,
            service_time="0.500",
        )
        arb = Player.objects.create(
            mlb_id="222222",
            name="Arb Hitter",
            first_name="Arb",
            last_name="Hitter",
            team=team,
            service_time="4.000",
        )
        for player, amount in ((pre, 800_000), (arb, 3_000_000)):
            contract = Contract.objects.create(player=player, team=team, total_years=1, total_amount=amount)
            ContractYear.objects.create(contract=contract, year=2026, amount=amount, salary_class="pre_arb_0")

        call_command(
            "project_pre_arb_raises",
            "--from-year",
            "2026",
            "--to-year",
            "2027",
            stdout=StringIO(),
        )
        self.assertFalse(ContractYear.objects.filter(year=2027).exists())

        call_command(
            "project_pre_arb_raises",
            "--from-year",
            "2026",
            "--to-year",
            "2027",
            "--confirm",
            stdout=StringIO(),
        )
        written = ContractYear.objects.get(contract__player=pre, year=2027)
        self.assertEqual(written.amount, 840_000)
        self.assertEqual(written.salary_class, "pre_arb_0")
        self.assertFalse(ContractYear.objects.filter(contract__player=arb, year=2027).exists())
