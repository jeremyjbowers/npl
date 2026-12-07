"""Roster turnover writes the next contract year once, in the database."""

from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from npl.models import Contract, ContractYear, Player, SalaryCap, Season, Team

ROOT = Path(__file__).resolve().parents[2]


def _club():
    return Team.objects.create(full_name="Turnover Club", short_name="Turnover", abbreviation="TRN", cash=123)


def _player(team, mlb_id, name, service, **flags):
    return Player.objects.create(
        mlb_id=mlb_id,
        name=name,
        team=team,
        service_time=service,
        **flags,
    )


def _deal(player, team, years):
    contract = Contract.objects.create(
        player=player,
        team=team,
        total_years=len(years),
        total_amount=sum(amount for _year, amount, _klass in years),
    )
    for year, amount, klass in years:
        ContractYear.objects.create(contract=contract, year=year, amount=amount, salary_class=klass)
    return contract


class TurnOverSourceTests(SimpleTestCase):
    def test_turnover_is_not_a_scheduled_reload(self):
        command = (ROOT / "npl" / "management" / "commands" / "turn_over_rosters.py").read_text()
        jobs = (ROOT / "npl" / "management" / "commands" / "run_scheduled_jobs.py").read_text()
        reload = (ROOT / "npl" / "management" / "commands" / "reload_sheets.py").read_text()
        self.assertNotIn("turn_over_rosters", jobs)
        self.assertNotIn("turn_over_rosters", reload)
        for name in (
            "assign_cash_and_ifa",
            "elect_veteran_free_agents",
            "release_offseason_free_agents",
            "reload_sheets",
        ):
            self.assertNotIn(name, command)


class TurnOverRostersTests(TestCase):
    def setUp(self):
        self.team = _club()
        self.prior = Season.objects.create(year=2026, phase=Season.REGULAR, is_current=True)
        self.young = _player(self.team, "111111", "Young Hitter", "0.500")
        _deal(self.young, self.team, [(2026, 800_000, "pre_arb_0")])
        # The sheet already has his 2027 salary. Turnover must not raise it again.
        self.sheet = _player(self.team, "2700005", "Sheet Hitter", "0.500")
        _deal(
            self.sheet,
            self.team,
            [(2026, 800_000, "pre_arb_0"), (2027, 800_000, "pre_arb_0")],
        )
        # The salary file prices Martin at $1,062,600 from a different 2026 salary.
        # Turnover uses the pre-arb formula on the contract in the database.
        self.martin = _player(self.team, "663436", "Martin, Davis", "0.500")
        _deal(self.martin, self.team, [(2026, 800_000, "pre_arb_0")])
        self.assad = _player(self.team, "665871", "Assad, Javier", "3.107")
        _deal(self.assad, self.team, [(2026, 2_900_000, "arbitration")])
        # Already has 2027. The file's arbitration price must not replace it.
        self.benson = _player(self.team, "666181", "Benson, Will", "3.154")
        _deal(self.benson, self.team, [(2026, 3_680_371, "arbitration"), (2027, 50, "arbitration")])
        self.diaz = _player(self.team, "621242", "Diaz, Edwin", "10.092")
        _deal(
            self.diaz,
            self.team,
            [(2027, 111, "guaranteed"), (2028, 222, "guaranteed")],
        )
        self.gap = _player(self.team, "2700002", "Gap Starter", "8.000")
        _deal(self.gap, self.team, [(2026, 4_000_000, "guaranteed"), (2028, 6_000_000, "guaranteed")])
        self.veteran = _player(
            self.team,
            "2700003",
            "Minor Veteran",
            "5.000",
            five_plus_service=True,
            roster_outrighted=True,
        )
        self.free_agent = _player(self.team, "2700004", "Six Year Bat", "6.000", roster_40man=True)
        _deal(self.free_agent, self.team, [(2026, 9_000_000, "guaranteed")])

    def test_a_dry_run_writes_nothing(self):
        out = StringIO()
        call_command("turn_over_rosters", stdout=out)
        text = out.getvalue()
        self.assertIn("Pass --confirm to write the missing contract years.", text)
        self.assertIn("Season 2026 is current. Turnover would make 2027 current.", text)
        self.assertIn("Young Hitter: pre-arb service 0.500, $800,000 -> $840,000", text)
        self.assertNotIn("Sheet Hitter", text)
        self.assertIn("Assad, Javier: arbitration $3,786,319 from npl_2027_salaries.csv", text)
        self.assertIn("Diaz, Edwin: long-term 2027 $111 (Guaranteed) already on the contract", text)
        self.assertIn("Gap Starter: long-term deal has a year after 2027 and no 2027 salary.", text)
        self.assertNotIn("$1,062,600", text)
        self.assertFalse(ContractYear.objects.filter(contract__player=self.young, year=2027).exists())
        self.assertFalse(Season.objects.filter(year=2027).exists())
        self.prior.refresh_from_db()
        self.assertTrue(self.prior.is_current)
        self.assertEqual(SalaryCap.amount_for(2027), 186_928_269)

    def test_confirm_writes_each_kind_once_and_a_second_run_does_not(self):
        call_command("turn_over_rosters", "--confirm", stdout=StringIO())

        young = ContractYear.objects.get(contract__player=self.young, year=2027)
        self.assertEqual(young.amount, 840_000)
        self.assertEqual(young.salary_class, "pre_arb_0")
        sheet = ContractYear.objects.get(contract__player=self.sheet, year=2027)
        self.assertEqual(sheet.amount, 800_000)
        self.assertEqual(ContractYear.objects.filter(contract__player=self.sheet, year=2027).count(), 1)
        martin = ContractYear.objects.get(contract__player=self.martin, year=2027)
        self.assertEqual(martin.amount, 840_000)
        self.assertEqual(martin.salary_class, "pre_arb_0")
        assad = ContractYear.objects.get(contract__player=self.assad, year=2027)
        self.assertEqual(assad.amount, 3_786_319)
        self.assertEqual(assad.salary_class, "arbitration")
        benson = ContractYear.objects.get(contract__player=self.benson, year=2027)
        self.assertEqual(benson.amount, 50)
        diaz = ContractYear.objects.get(contract__player=self.diaz, year=2027)
        self.assertEqual(diaz.amount, 111)
        self.assertEqual(diaz.salary_class, "guaranteed")
        self.assertEqual(ContractYear.objects.get(contract__player=self.diaz, year=2028).amount, 222)
        self.assertFalse(ContractYear.objects.filter(contract__player=self.gap, year=2027).exists())
        self.assertFalse(ContractYear.objects.filter(contract__player=self.free_agent, year=2027).exists())

        opened = Season.objects.get(year=2027)
        self.assertTrue(opened.is_current)
        self.assertEqual(opened.phase, Season.OFFSEASON)
        self.assertIsNone(opened.salary_cap)
        self.prior.refresh_from_db()
        self.assertFalse(self.prior.is_current)
        self.assertEqual(SalaryCap.amount_for(2027), 186_928_269)
        self.team.refresh_from_db()
        self.assertEqual(self.team.cash, 123)
        self.veteran.refresh_from_db()
        self.assertEqual(self.veteran.team_id, self.team.pk)
        self.free_agent.refresh_from_db()
        self.assertEqual(self.free_agent.team_id, self.team.pk)

        again = StringIO()
        call_command("turn_over_rosters", "--confirm", stdout=again)
        text = again.getvalue()
        self.assertIn("2027 is already the current season.", text)
        self.assertIn("No pre-arbitration raises to write.", text)
        self.assertIn("Nothing new was written.", text)
        self.assertEqual(ContractYear.objects.filter(contract__player=self.young, year=2027).count(), 1)
        self.assertEqual(ContractYear.objects.get(contract__player=self.young, year=2027).amount, 840_000)
        self.assertEqual(ContractYear.objects.get(contract__player=self.assad, year=2027).amount, 3_786_319)
        self.assertFalse(Season.objects.filter(year=2028).exists())

    def test_an_existing_season_keeps_its_phase_and_cap_copy(self):
        opened = Season.objects.create(year=2027, phase=Season.REGULAR, is_current=False, salary_cap=1)
        call_command("turn_over_rosters", "--confirm", stdout=StringIO())
        opened.refresh_from_db()
        self.assertTrue(opened.is_current)
        self.assertEqual(opened.phase, Season.REGULAR)
        self.assertEqual(opened.salary_cap, 1)
        self.assertEqual(Season.objects.filter(year=2027).count(), 1)
        self.assertEqual(SalaryCap.amount_for(2027), 186_928_269)

    def test_a_two_year_jump_is_rejected(self):
        with self.assertRaises(CommandError):
            call_command(
                "turn_over_rosters",
                "--from-year",
                "2025",
                "--to-year",
                "2027",
                stdout=StringIO(),
            )
        self.assertFalse(ContractYear.objects.filter(year=2027, contract__player=self.young).exists())
        self.prior.refresh_from_db()
        self.assertTrue(self.prior.is_current)

    def test_the_2027_file_is_not_written_onto_another_year(self):
        self.prior.is_current = False
        self.prior.save(update_fields=["is_current"])
        Season.objects.create(year=2027, phase=Season.OFFSEASON, is_current=True)
        ContractYear.objects.create(
            contract=Contract.objects.get(player=self.young),
            year=2027,
            amount=840_000,
            salary_class="pre_arb_0",
        )
        ContractYear.objects.create(
            contract=Contract.objects.get(player=self.assad),
            year=2027,
            amount=2_900_000,
            salary_class="arbitration",
        )
        out = StringIO()
        call_command(
            "turn_over_rosters",
            "--from-year",
            "2027",
            "--to-year",
            "2028",
            "--confirm",
            stdout=out,
        )
        text = out.getvalue()
        self.assertIn("npl_2027_salaries.csv is the 2027 arbitration run.", text)
        self.assertIn("It was not written onto 2028.", text)
        self.assertFalse(ContractYear.objects.filter(contract__player=self.assad, year=2028).exists())
        rolled = ContractYear.objects.get(contract__player=self.young, year=2028)
        self.assertEqual(rolled.amount, 882_000)
        self.assertEqual(Season.objects.get(year=2028).is_current, True)
        call_command(
            "turn_over_rosters",
            "--from-year",
            "2027",
            "--to-year",
            "2028",
            "--confirm",
            stdout=StringIO(),
        )
        self.assertEqual(ContractYear.objects.filter(contract__player=self.young, year=2028).count(), 1)

    def test_a_season_that_is_not_the_year_being_opened_is_left_alone(self):
        out = StringIO()
        call_command(
            "turn_over_rosters",
            "--from-year",
            "2027",
            "--to-year",
            "2028",
            "--confirm",
            stdout=out,
        )
        self.assertIn("The current season is 2026.", out.getvalue())
        self.assertIn("Nothing was written.", out.getvalue())
        self.prior.refresh_from_db()
        self.assertTrue(self.prior.is_current)
        self.assertFalse(ContractYear.objects.filter(contract__player=self.young, year=2028).exists())
        self.assertEqual(ContractYear.objects.get(contract__player=self.diaz, year=2028).amount, 222)
