"""The site reads the once-a-year salary file without the training libraries."""

import ast
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from npl.models import Contract, ContractYear, Player, Team
from npl.offseason.salary_file import SALARY_FILE, apply_salaries, read_salaries

ROOT = Path(__file__).resolve().parents[2]


class SalaryFileTests(SimpleTestCase):
    def test_the_file_has_pre_arb_and_arbitration_salaries(self):
        rows = read_salaries()
        self.assertGreater(len(rows), 0)
        sources = {row["source"] for row in rows}
        self.assertIn("pre_arb", sources)
        self.assertIn("arbitration", sources)
        martin = next(row for row in rows if row["mlb_id"] == "663436")
        self.assertEqual(martin["name"], "Martin, Davis")
        self.assertEqual(martin["source"], "pre_arb")
        self.assertEqual(martin["projected_2027"], 1_062_600)
        for row in rows:
            amount = row["projected_2027"]
            if amount is None:
                self.assertIn(row["source"], {"unmatched", "free_agent"})
                continue
            self.assertIsInstance(amount, int)
            self.assertGreaterEqual(amount, 780_000)

    def test_the_reader_does_not_import_training_libraries(self):
        tree = ast.parse((ROOT / "npl" / "offseason" / "salary_file.py").read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertTrue(imported.isdisjoint({"torch", "sklearn", "plotnine", "pandas"}))
        requirements = (ROOT / "requirements.txt").read_text().lower()
        for name in ("torch", "scikit-learn", "sklearn", "plotnine"):
            self.assertNotIn(name, requirements)
        jobs = (ROOT / "npl" / "management" / "commands" / "run_scheduled_jobs.py").read_text()
        reload = (ROOT / "npl" / "management" / "commands" / "reload_sheets.py").read_text()
        self.assertNotIn("load_projected_salaries", jobs)
        self.assertNotIn("generate_salaries", jobs + reload)
        self.assertTrue(SALARY_FILE.exists())


class LoadProjectedSalariesTests(TestCase):
    def test_confirm_writes_a_projection_and_the_preview_does_not(self):
        team = Team.objects.create(full_name="Salary Club", short_name="Salary", abbreviation="SAL")
        player = Player.objects.create(
            mlb_id="663436",
            name="Martin, Davis",
            first_name="Davis",
            last_name="Martin",
            team=team,
        )
        contract = Contract.objects.create(player=player, team=team, total_years=1, total_amount=924_000)
        ContractYear.objects.create(contract=contract, year=2026, amount=924_000, salary_class="pre_arb_2")

        call_command("load_projected_salaries", stdout=StringIO())
        self.assertFalse(ContractYear.objects.filter(year=2027).exists())

        written = apply_salaries(
            [
                {
                    "mlb_id": "663436",
                    "projected_2027": 1_062_600,
                    "salary_class": "pre_arb_2",
                }
            ],
            2027,
        )
        self.assertEqual(written["written"], 1)
        year = ContractYear.objects.get(contract=contract, year=2027)
        self.assertEqual(year.amount, 1_062_600)
        self.assertEqual(year.salary_class, "pre_arb_2")

        apply_salaries(
            [{"mlb_id": "663436", "projected_2027": 1_100_000, "salary_class": "arbitration"}],
            2027,
        )
        year.refresh_from_db()
        self.assertEqual(year.amount, 1_100_000)
        self.assertEqual(year.salary_class, "arbitration")
        self.assertEqual(ContractYear.objects.filter(contract=contract, year=2027).count(), 1)
