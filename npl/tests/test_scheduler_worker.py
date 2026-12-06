"""The App Platform workers that run the admin scheduler and the roster reload."""

from pathlib import Path
from unittest import TestCase

from config.do_app_platform.scheduled_jobs_worker import (
    RELOAD_WORKER,
    SCHEDULED_JOBS_WORKER,
    with_reload_worker,
    workers_for_spec,
)


ROOT = Path(__file__).resolve().parents[2]


class SchedulerWorkerTests(TestCase):
    def test_the_worker_runs_the_scheduler_script(self):
        self.assertEqual(SCHEDULED_JOBS_WORKER["name"], "npl-scheduled-jobs")
        self.assertEqual(SCHEDULED_JOBS_WORKER["github"]["repo"], "jeremyjbowers/npl")
        self.assertIn("./bin/run_scheduled_jobs.sh", SCHEDULED_JOBS_WORKER["run_command"])
        script = (ROOT / "bin" / "run_scheduled_jobs.sh").read_text()
        self.assertIn("django-admin run_scheduled_jobs", script)
        self.assertIn("sleep 60", script)

    def test_an_existing_scheduler_worker_is_replaced_and_other_workers_stay(self):
        workers = workers_for_spec(
            [
                {"name": "npl-scheduled-jobs", "run_command": "old"},
                {"name": "other-worker", "run_command": "django-admin check"},
            ]
        )
        names = [worker["name"] for worker in workers]
        self.assertEqual(names, ["other-worker", "npl-scheduled-jobs"])
        self.assertEqual(workers[-1]["run_command"], SCHEDULED_JOBS_WORKER["run_command"])

    def test_the_scheduler_script_is_executable(self):
        script = ROOT / "bin" / "run_scheduled_jobs.sh"
        self.assertTrue(script.is_file())
        self.assertTrue(script.stat().st_mode & 0o111)


class ReloadWorkerTests(TestCase):
    def test_the_worker_runs_the_hourly_roster_reload(self):
        self.assertEqual(RELOAD_WORKER["name"], "npl-reload")
        self.assertEqual(RELOAD_WORKER["github"]["repo"], "jeremyjbowers/npl")
        self.assertEqual(RELOAD_WORKER["github"]["branch"], "main")
        self.assertTrue(RELOAD_WORKER["github"]["deploy_on_push"])
        self.assertEqual(RELOAD_WORKER["instance_count"], 1)
        self.assertIn("./bin/reload.sh", RELOAD_WORKER["run_command"])
        script = (ROOT / "bin" / "reload.sh").read_text()
        live = [
            line.strip()
            for line in script.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertIn("time django-admin reload_sheets", live)
        self.assertIn("time django-admin live_update", live)
        self.assertIn("sleep 3600", live)

    def test_an_existing_reload_worker_is_replaced_and_other_workers_stay(self):
        workers = with_reload_worker(
            [
                {"name": "npl-reload", "run_command": "old"},
                {"name": "npl-scheduled-jobs", "run_command": "django-admin run_scheduled_jobs"},
            ]
        )
        names = [worker["name"] for worker in workers]
        self.assertEqual(names, ["npl-scheduled-jobs", "npl-reload"])
        self.assertEqual(workers[-1]["run_command"], RELOAD_WORKER["run_command"])

    def test_the_reload_script_is_executable(self):
        script = ROOT / "bin" / "reload.sh"
        self.assertTrue(script.is_file())
        self.assertTrue(script.stat().st_mode & 0o111)
