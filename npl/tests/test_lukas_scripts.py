"""The service-time arithmetic and pre-arb raises from Lukas's 2026 scripts."""

from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from npl.books import apply_service_rows
from npl.models import Contract, ContractYear, Player, Season, Team
from npl.offseason.raises import percentile, pre_arb_salary, super_two_line
from npl.offseason.service_accrual import (
    COUNTED_TRANSACTIONS,
    ending_service,
    following_monday,
    plan_service_accrual,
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


def _counted(**fields):
    base = {
        "mlb_id": "1",
        "name": "Counted Player",
        "options": 3,
        "option_used": False,
        "sos_service_years": 0,
        "sos_service_days": 0,
    }
    base.update(fields)
    return Player(**base)


class ServiceAccrualPlanTests(SimpleTestCase):
    def test_a_full_active_season_is_one_year(self):
        plan = plan_service_accrual(_counted(mlb_days=172, option_days=0))
        self.assertEqual(plan["action"], "apply")
        self.assertEqual(plan["service"], Decimal("1.000"))
        self.assertEqual(plan["options"], 3)
        self.assertFalse(plan["option_used"])

    def test_stored_days_carry_in_the_thousandths(self):
        plan = plan_service_accrual(
            _counted(sos_service_years=3, sos_service_days=85, mlb_days=10, option_days=0)
        )
        self.assertEqual(plan["service"], Decimal("3.095"))

    def test_an_option_under_21_days_does_not_spend_an_option(self):
        plan = plan_service_accrual(_counted(mlb_days=0, option_days=14))
        self.assertEqual(plan["service"], Decimal("0.014"))
        self.assertEqual(plan["options"], 3)
        self.assertFalse(plan["option_used"])

    def test_an_option_of_21_days_spends_one_option(self):
        plan = plan_service_accrual(
            _counted(sos_service_years=1, mlb_days=100, option_days=21)
        )
        self.assertEqual(plan["service"], Decimal("1.100"))
        self.assertEqual(plan["options"], 2)
        self.assertTrue(plan["option_used"])

    def test_a_second_plan_does_not_spend_the_option_again(self):
        player = _counted(sos_service_years=1, mlb_days=100, option_days=21)
        first = plan_service_accrual(player)
        player.options = first["options"]
        player.option_used = first["option_used"]
        player.service_time = first["service"]
        player.mls_time = first["mls_time"]
        second = plan_service_accrual(player)
        self.assertEqual(second["service"], Decimal("1.100"))
        self.assertEqual(second["options"], 2)
        self.assertTrue(second["option_used"])

    def test_a_full_season_keeps_the_fractional_days(self):
        # Chris Sale on the Service Time tab: 13 years, 0.075, 187 MLB days.
        # 0.075 is 75 days. A full season caps at 172 and carries the 75.
        plan = plan_service_accrual(
            _counted(sos_service_years=13, sos_service_days=75, mlb_days=187, option_days=0, options=99)
        )
        self.assertEqual(plan["service"], Decimal("14.075"))
        self.assertEqual(plan["options"], 99)
        self.assertFalse(plan["option_used"])

    def test_mlb_days_do_not_spend_an_option(self):
        plan = plan_service_accrual(
            _counted(sos_service_years=3, sos_service_days=140, mlb_days=187, option_days=0, options=1)
        )
        self.assertEqual(plan["service"], Decimal("4.140"))
        self.assertEqual(plan["options"], 1)
        self.assertFalse(plan["option_used"])

    def test_five_years_on_the_active_roster_sets_options_to_99(self):
        plan = plan_service_accrual(
            _counted(sos_service_years=4, mlb_days=172, option_days=0, options=1)
        )
        self.assertEqual(plan["service"], Decimal("5.000"))
        self.assertEqual(plan["options"], 99)

    def test_blank_day_counts_are_not_a_season(self):
        self.assertIsNone(
            plan_service_accrual(
                _counted(mlb_days=None, option_days=None, roster_30man=True, service_time="1.000")
            )
        )

    def test_an_existing_mls_figure_is_not_used_as_the_start(self):
        plan = plan_service_accrual(
            _counted(
                sos_service_years=None,
                sos_service_days=None,
                service_time="0.028",
                mlb_days=28,
                option_days=0,
            )
        )
        self.assertEqual(plan["action"], "skip")
        self.assertEqual(plan["reason"], "no-start")


class ServiceRowLoadTests(TestCase):
    def _player(self, mlb_id, **fields):
        defaults = {
            "name": f"Player {mlb_id}",
            "first_name": "Player",
            "last_name": mlb_id,
            "options": 3,
        }
        defaults.update(fields)
        return Player.objects.create(mlb_id=mlb_id, **defaults)

    def test_a_shared_scoresheet_id_does_not_copy_another_players_service(self):
        carrigg = self._player(
            "694249",
            name="Cole Carrigg",
            scoresheet_id="1703",
            mls_time="0.104",
            service_time="0.104",
            options=3,
        )
        apply_service_rows(
            [
                {
                    "name": "Kershaw, Clayton",
                    "scoresheet_id": "1703",
                    "mlb_id": "477132",
                    "mls": "17.124",
                    "options": "99",
                    "option_used": False,
                    "mlb_days": 187,
                    "option_days": 0,
                    "sos_service_years": 16,
                    "sos_service_days": 124,
                }
            ]
        )
        carrigg.refresh_from_db()
        self.assertEqual(carrigg.mls_time, "0.104")
        self.assertEqual(carrigg.service_time, Decimal("0.104"))
        self.assertEqual(carrigg.options, 3)
        self.assertIsNone(carrigg.mlb_days)
        self.assertFalse(Player.objects.filter(mlb_id="477132").exists())

    def test_day_counts_land_on_the_mlb_id_and_the_roster_mls_stays(self):
        wells = self._player(
            "669330",
            name="Tyler Wells",
            mls_time="5.135",
            service_time="5.135",
            options=99,
            five_plus_service=True,
        )
        apply_service_rows(
            [
                {
                    "mlb_id": "669330",
                    "scoresheet_id": "139",
                    "mls": "4.140",
                    "options": "1",
                    "option_used": False,
                    "mlb_days": 187,
                    "option_days": 0,
                    "nonroster_days": 0,
                    "sos_service_years": 3,
                    "sos_service_days": 140,
                }
            ]
        )
        wells.refresh_from_db()
        self.assertEqual(wells.mls_time, "5.135")
        self.assertEqual(wells.service_time, Decimal("5.135"))
        self.assertEqual(wells.options, 99)
        self.assertTrue(wells.five_plus_service)
        self.assertEqual(wells.mlb_days, 187)
        self.assertEqual(wells.option_days, 0)
        self.assertEqual(wells.sos_service_years, 3)
        self.assertEqual(wells.sos_service_days, 140)
        self.assertFalse(wells.option_used)

    def test_a_scoresheet_id_is_used_only_when_it_is_unique_and_there_is_no_mlb_id(self):
        only = self._player("111", scoresheet_id="55", options=2, mls_time="1.000", service_time="1.000")
        apply_service_rows(
            [
                {
                    "mlb_id": "",
                    "scoresheet_id": "55",
                    "options": "0",
                    "mls": "9.000",
                    "mlb_days": 10,
                    "option_days": 0,
                    "sos_service_years": 1,
                    "sos_service_days": 0,
                    "option_used": False,
                }
            ]
        )
        only.refresh_from_db()
        self.assertEqual(only.options, 2)
        self.assertEqual(only.mls_time, "1.000")
        self.assertEqual(only.mlb_days, 10)

        self._player("222", scoresheet_id="55")
        shared = self._player("333", scoresheet_id="77", mlb_days=None)
        apply_service_rows(
            [
                {
                    "mlb_id": "",
                    "scoresheet_id": "55",
                    "mlb_days": 50,
                    "option_days": 0,
                    "sos_service_years": 0,
                    "sos_service_days": 0,
                    "option_used": False,
                }
            ]
        )
        only.refresh_from_db()
        shared.refresh_from_db()
        self.assertEqual(only.mlb_days, 10)
        self.assertIsNone(shared.mlb_days)


class AccrueServiceTimeCommandTests(TestCase):
    def setUp(self):
        self.season = Season.objects.create(year=2026, phase=Season.OFFSEASON, is_current=True)

    def _player(self, mlb_id, **fields):
        defaults = {
            "name": f"Player {mlb_id}",
            "first_name": "Player",
            "last_name": mlb_id,
            "options": 3,
            "option_used": False,
        }
        defaults.update(fields)
        return Player.objects.create(mlb_id=mlb_id, **defaults)

    def test_confirm_writes_the_season_and_a_second_run_stays_put(self):
        player = self._player(
            "172172",
            sos_service_years=1,
            sos_service_days=0,
            mlb_days=100,
            option_days=21,
        )
        preview = StringIO()
        call_command("accrue_service_time", stdout=preview)
        player.refresh_from_db()
        self.assertIsNone(player.service_time)
        self.assertIn("Pass --confirm", preview.getvalue())

        call_command("accrue_service_time", "--confirm", stdout=StringIO())
        player.refresh_from_db()
        self.assertEqual(player.service_time, Decimal("1.100"))
        self.assertEqual(player.mls_time, "1.100")
        self.assertEqual(player.options, 2)
        self.assertTrue(player.option_used)
        self.assertFalse(player.five_plus_service)
        self.assertEqual(player.mlb_days, 100)
        self.assertEqual(player.option_days, 21)

        again = StringIO()
        call_command("accrue_service_time", "--confirm", stdout=again)
        player.refresh_from_db()
        self.assertEqual(player.service_time, Decimal("1.100"))
        self.assertEqual(player.options, 2)
        self.assertIn("0 player(s) to update", again.getvalue())

    def test_five_years_sets_the_flag_and_a_later_lower_figure_keeps_it(self):
        veteran = self._player(
            "500172",
            sos_service_years=4,
            sos_service_days=0,
            mlb_days=172,
            option_days=0,
            options=1,
        )
        call_command("accrue_service_time", "--confirm", stdout=StringIO())
        veteran.refresh_from_db()
        self.assertEqual(veteran.service_time, Decimal("5.000"))
        self.assertEqual(veteran.options, 99)
        self.assertTrue(veteran.five_plus_service)

        veteran.sos_service_years = 1
        veteran.sos_service_days = 0
        veteran.mlb_days = 10
        veteran.option_days = 0
        veteran.option_used = False
        veteran.save()
        call_command("accrue_service_time", "--confirm", stdout=StringIO())
        veteran.refresh_from_db()
        self.assertEqual(veteran.service_time, Decimal("1.010"))
        self.assertTrue(veteran.five_plus_service)

    def test_a_30_man_flag_without_day_counts_is_left_alone(self):
        active = self._player("300030", roster_30man=True, service_time="2.000")
        call_command("accrue_service_time", "--confirm", stdout=StringIO())
        active.refresh_from_db()
        self.assertEqual(active.service_time, Decimal("2.000"))
        self.assertEqual(active.options, 3)
        self.assertFalse(active.option_used)

    def test_blank_start_of_season_does_not_add_days_to_the_current_figure(self):
        player = self._player("280028", service_time="0.028", mlb_days=28, option_days=0)
        call_command("accrue_service_time", "--confirm", stdout=StringIO())
        player.refresh_from_db()
        self.assertEqual(player.service_time, Decimal("0.028"))
        self.assertEqual(player.options, 3)

    def test_the_regular_season_refuses_the_update(self):
        self.season.phase = Season.REGULAR
        self.season.save(update_fields=["phase"])
        player = self._player("111172", sos_service_years=0, sos_service_days=0, mlb_days=172)
        with self.assertRaises(CommandError) as caught:
            call_command("accrue_service_time", "--confirm", stdout=StringIO())
        self.assertIn("offseason", str(caught.exception))
        player.refresh_from_db()
        self.assertIsNone(player.service_time)
        self.assertEqual(player.options, 3)
