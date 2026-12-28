"""Staff MCP tools for the scheduled job engine."""

from datetime import timedelta

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from npl import models
from npl.api_tokens import generate_token
from npl.mcp_app import staff_jobs as sj
from npl.mcp_app.context import reset_current_token, set_current_token
from npl.mcp_app.tools import build_mcp
from npl.scheduler import run_due_jobs

User = get_user_model()


class StaffJobTests(TestCase):
    def setUp(self):
        # Migrations seed some jobs; keep them out of the way.
        models.ScheduledJob.objects.update(enabled=False)
        owner = User.objects.create_user(email="owner@example.com", password="secret")
        director = User.objects.create_user(email="director@example.com", password="secret", is_staff=True)
        self.director = director
        self.write, _ = generate_token(director, "staff", "read_write")
        self.read, _ = generate_token(director, "staff-read", "read")
        self.owner, _ = generate_token(owner, "owner", "read_write")

    def call(self, token, fn, *args, **kwargs):
        reset = set_current_token(token)
        try:
            return fn(*args, **kwargs)
        finally:
            reset_current_token(reset)

    def mine(self):
        return models.ScheduledJob.objects.filter(command="check")

    def test_tools_are_registered(self):
        names = {tool.name for tool in build_mcp()._tool_manager.list_tools()}
        for name in (
            "staff_list_job_commands", "staff_list_jobs", "staff_get_job",
            "staff_list_job_runs", "staff_get_job_run", "staff_schedule_job",
            "staff_update_job", "staff_run_job_now", "staff_delete_job",
        ):
            self.assertIn(name, names)

    def test_owners_are_refused_and_read_keys_only_preview(self):
        out = self.call(self.owner, sj.list_jobs)
        self.assertIn("Only league staff", out["error"])
        out = self.call(self.read, sj.schedule_job, "check", in_minutes=15, dry_run=False)
        self.assertIn("read-only", out["error"])

    def test_commands_list_with_help(self):
        out = self.call(self.read, sj.list_job_commands, search="rule4")
        names = [row["command"] for row in out["commands"]]
        self.assertIn("load_rule4_picks", names)
        self.assertNotIn("run_scheduled_jobs", [r["command"] for r in self.call(self.read, sj.list_job_commands)["commands"]])

    def test_schedule_a_one_off_previews_then_saves_and_runs(self):
        preview = self.call(self.read, sj.schedule_job, "check", in_minutes=15)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["job"]["mode"], "once")
        self.assertIsNotNone(preview["job"]["next_run"])
        self.assertFalse(self.mine().exists())

        out = self.call(self.write, sj.schedule_job, "check", run_at="now", name="Check", dry_run=False)
        job = self.mine().get()
        self.assertEqual(out["job"]["id"], job.pk)
        self.assertEqual(job.next_run, job.run_at)
        self.assertTrue(LogEntry.objects.filter(object_id=str(job.pk), user=self.director).exists())

        run_due_jobs(timezone.now() + timedelta(seconds=1))
        got = self.call(self.read, sj.get_job, job.pk)
        self.assertEqual(got["last_status"], "success")
        self.assertFalse(got["enabled"])
        self.assertEqual(len(got["runs"]), 1)
        logs = self.call(self.read, sj.list_job_runs, job_id=job.pk)
        full = self.call(self.read, sj.get_job_run, logs["runs"][0]["id"])
        self.assertEqual(full["status"], "success")

    def test_bad_input_is_refused(self):
        out = self.call(self.read, sj.schedule_job, "nope", in_minutes=1)
        self.assertIn("not a command", out["error"])
        out = self.call(self.read, sj.schedule_job, "check")
        self.assertIn("run_at or in_minutes", out["error"])
        out = self.call(self.read, sj.schedule_job, "check", cron="not a rule")
        self.assertIn("error", out)
        out = self.call(self.read, sj.schedule_job, "check", args='--x "open', in_minutes=1)
        self.assertIn("flags", out["error"])

    def test_recurring_job_update_pause_run_now_and_delete(self):
        self.call(self.write, sj.schedule_job, "check", cron="0 6 * * *", dry_run=False)
        job = self.mine().get()
        self.assertEqual(job.mode, "recurring")
        self.assertEqual(timezone.localtime(job.next_run).hour, 6)

        preview = self.call(self.write, sj.update_job, job.pk, changes={"cron": "30 7 * * *"})
        self.assertIn("next_run", preview["changes"])
        job.refresh_from_db()
        self.assertEqual(timezone.localtime(job.next_run).hour, 6)  # preview didn't save
        self.call(self.write, sj.update_job, job.pk, changes={"cron": "30 7 * * *"}, dry_run=False)
        job.refresh_from_db()
        self.assertEqual(timezone.localtime(job.next_run).minute, 30)

        self.call(self.write, sj.update_job, job.pk, changes={"enabled": False}, dry_run=False)
        job.refresh_from_db()
        self.assertFalse(job.enabled)
        bad = self.call(self.write, sj.update_job, job.pk, changes={"is_running": True})
        self.assertIn("can't be changed", bad["error"])

        self.call(self.write, sj.run_job_now, job.pk, dry_run=False)
        job.refresh_from_db()
        self.assertTrue(job.enabled)
        self.assertLessEqual(job.next_run, timezone.now())

        self.call(self.write, sj.update_job, job.pk, in_minutes=60, dry_run=False)
        job.refresh_from_db()
        self.assertEqual(job.mode, "once")
        self.assertEqual(job.cron, "")
        self.assertEqual(job.next_run, job.run_at)

        preview = self.call(self.write, sj.delete_job, job.pk)
        self.assertTrue(self.mine().exists())
        self.assertEqual(preview["deleted"]["id"], job.pk)
        self.call(self.write, sj.delete_job, job.pk, dry_run=False)
        self.assertFalse(self.mine().exists())

    def test_a_running_job_is_left_alone(self):
        self.call(self.write, sj.schedule_job, "check", in_minutes=5, dry_run=False)
        job = self.mine().get()
        models.ScheduledJob.objects.filter(pk=job.pk).update(is_running=True)
        for fn in (sj.run_job_now, sj.delete_job):
            self.assertIn("running", self.call(self.write, fn, job.pk)["error"])
        out = self.call(self.write, sj.update_job, job.pk, changes={"enabled": False})
        self.assertIn("running", out["error"])
