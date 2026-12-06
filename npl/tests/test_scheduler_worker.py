"""The App Platform worker that runs the admin scheduler."""

from pathlib import Path
from unittest import TestCase

from config.do_app_platform.scheduled_jobs_worker import (
    NPL_RELOAD_WORKER,
    RUN_COMMAND,
    workers_for_spec,
)


ROOT = Path(__file__).resolve().parents[2]


class SchedulerWorkerTests(TestCase):
    def test_npl_reload_runs_the_scheduler_script(self):
        self.assertEqual(NPL_RELOAD_WORKER["name"], "npl-reload")
        self.assertEqual(NPL_RELOAD_WORKER["github"]["repo"], "jeremyjbowers/npl")
        self.assertEqual(NPL_RELOAD_WORKER["github"]["branch"], "main")
        self.assertTrue(NPL_RELOAD_WORKER["github"]["deploy_on_push"])
        self.assertEqual(NPL_RELOAD_WORKER["instance_count"], 1)
        self.assertEqual(NPL_RELOAD_WORKER["run_command"], RUN_COMMAND)
        self.assertEqual(RUN_COMMAND, 'sh -c "./bin/run_scheduled_jobs.sh"')
        script = (ROOT / "bin" / "run_scheduled_jobs.sh").read_text()
        self.assertIn("django-admin run_scheduled_jobs", script)
        self.assertIn("sleep 60", script)
        self.assertNotIn("reload.sh", NPL_RELOAD_WORKER["run_command"])

    def test_the_spec_keeps_one_runner_and_leaves_other_workers(self):
        workers = workers_for_spec(
            [
                {"name": "npl-scheduled-jobs", "run_command": "old scheduler"},
                {"name": "npl-reload", "run_command": 'sh -c "./bin/reload.sh"'},
                {"name": "other-worker", "run_command": "django-admin check"},
            ]
        )
        names = [worker["name"] for worker in workers]
        self.assertEqual(names, ["other-worker", "npl-reload"])
        self.assertEqual(workers[-1]["run_command"], RUN_COMMAND)

    def test_an_empty_spec_gets_only_npl_reload(self):
        workers = workers_for_spec(None)
        self.assertEqual([worker["name"] for worker in workers], ["npl-reload"])
        self.assertEqual(workers[0]["run_command"], RUN_COMMAND)

    def test_the_scheduler_script_is_executable(self):
        script = ROOT / "bin" / "run_scheduled_jobs.sh"
        self.assertTrue(script.is_file())
        self.assertTrue(script.stat().st_mode & 0o111)
