"""Generic staff record tools: the MCP version of the Django admin."""

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl import models
from npl.api_tokens import generate_token
from npl.mcp_app import staff_records as sr
from npl.mcp_app.context import reset_current_token, set_current_token
from npl.mcp_app.tools import build_mcp

User = get_user_model()


class StaffRecordTests(TestCase):
    def setUp(self):
        self.owner_user = User.objects.create_user(email="owner@example.com", password="secret")
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        self.team = models.Team.objects.create(
            full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR"
        )
        self.player = models.Player.objects.create(
            mlb_id="111", name="Test Player", team=self.team, roster_40man=True
        )
        self.staff_write, _ = generate_token(self.director, "staff", "read_write")
        self.staff_read, _ = generate_token(self.director, "staff-read", "read")
        self.owner_write, _ = generate_token(self.owner_user, "owner", "read_write")

    def call(self, token, fn, *args, **kwargs):
        reset = set_current_token(token)
        try:
            return fn(*args, **kwargs)
        finally:
            reset_current_token(reset)

    def test_tools_are_registered(self):
        names = {tool.name for tool in build_mcp()._tool_manager.list_tools()}
        for name in (
            "staff_list_models",
            "staff_describe_model",
            "staff_search_objects",
            "staff_get_object",
            "staff_create_object",
            "staff_update_object",
            "staff_delete_object",
        ):
            self.assertIn(name, names)

    def test_a_club_owner_is_refused(self):
        out = self.call(self.owner_write, sr.get_object, "Player", self.player.pk)
        self.assertIn("Only league staff", out["error"])

    def test_list_and_describe(self):
        out = self.call(self.staff_read, sr.list_models)
        labels = {row["model"] for row in out["models"]}
        self.assertIn("npl.player", labels)
        self.assertIn("users.user", labels)
        desc = self.call(self.staff_read, sr.describe_model, "player")
        team = next(f for f in desc["fields"] if f["name"] == "team")
        self.assertEqual(team["related_model"], "npl.team")
        self.assertTrue(team["writable"])
        self.assertIn("staff_set_roster_status", desc["caution"])

    def test_search_get_and_filters_across_relations(self):
        out = self.call(
            self.staff_read, sr.search_objects, "npl.player",
            filters={"team__abbreviation": "DUR"}, fields=["name", "team"],
        )
        self.assertEqual(out["total"], 1)
        self.assertEqual(out["results"][0]["fields"], {"name": "Test Player", "team": self.team.pk})
        out = self.call(self.staff_read, sr.search_objects, "player", q="test pl")
        self.assertEqual(out["total"], 1)
        got = self.call(self.staff_read, sr.get_object, "player", self.player.pk)
        self.assertEqual(got["related"]["team"], str(self.team))
        bad = self.call(self.staff_read, sr.search_objects, "player", filters={"nope": 1})
        self.assertIn("no field nope", bad["error"])

    def test_secrets_are_never_shown_or_searchable(self):
        got = self.call(self.staff_read, sr.get_object, "users.user", self.owner_user.pk)
        self.assertNotIn("password", got["fields"])
        tok = self.call(self.staff_read, sr.get_object, "apitoken", self.owner_write.pk)
        self.assertNotIn("token_hash", tok["fields"])
        self.assertNotIn("token_secret", tok["fields"])
        for path in ("password__startswith", "api_tokens__token_secret__startswith"):
            out = self.call(self.staff_read, sr.search_objects, "user", filters={path: "p"})
            self.assertIn("secret", out["error"])
        out = self.call(
            self.staff_read, sr.search_objects, "owner", filters={"user__password": "x"}
        )
        self.assertIn("secret", out["error"])
        out = self.call(self.staff_read, sr.search_objects, "user", order_by=["password"])
        self.assertIn("secret", out["error"])

    def test_update_previews_by_default_then_applies_and_logs(self):
        preview = self.call(
            self.staff_read, sr.update_object, "player", self.player.pk, {"height": "6-2"}
        )
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["changes"]["height"], {"before": None, "after": "6-2"})
        self.player.refresh_from_db()
        self.assertIsNone(self.player.height)

        refused = self.call(
            self.staff_read, sr.update_object, "player", self.player.pk, {"name": "X"}, dry_run=False
        )
        self.assertIn("read-only", refused["error"])

        out = self.call(
            self.staff_write, sr.update_object, "player", self.player.pk,
            {"height": "6-2", "team": None}, dry_run=False, note="fix",
        )
        self.assertFalse(out["dry_run"])
        self.player.refresh_from_db()
        self.assertEqual(self.player.height, "6-2")
        self.assertIsNone(self.player.team_id)
        entry = LogEntry.objects.get(object_id=str(self.player.pk))
        self.assertEqual(entry.user, self.director)
        self.assertIn("fix", entry.change_message)

    def test_bad_values_are_refused(self):
        out = self.call(
            self.staff_write, sr.update_object, "player", self.player.pk, {"team": 99999}
        )
        self.assertIn("No npl.team", out["error"])
        out = self.call(
            self.staff_write, sr.update_object, "player", self.player.pk, {"created": "2020-01-01"}
        )
        self.assertIn("set automatically", out["error"])

    def test_privileges_and_keys_are_locked(self):
        out = self.call(
            self.staff_write, sr.update_object, "user", self.owner_user.pk,
            {"is_superuser": True}, dry_run=False,
        )
        self.assertIn("privileges", out["error"])
        out = self.call(
            self.staff_write, sr.update_object, "user", self.owner_user.pk,
            {"password": "x"}, dry_run=False,
        )
        self.assertIn("secret", out["error"])
        out = self.call(self.staff_write, sr.create_object, "user", {"email": "a@b.c"})
        self.assertIn("created on the site", out["error"])
        out = self.call(self.staff_write, sr.delete_object, "user", self.owner_user.pk)
        self.assertIn("is_active false", out["error"])
        out = self.call(
            self.staff_write, sr.update_object, "apitoken", self.owner_write.pk, {"scope": "read_write"}
        )
        self.assertIn("only active, revoked_at", out["error"])
        self.call(
            self.staff_write, sr.update_object, "apitoken", self.owner_write.pk,
            {"active": False}, dry_run=False,
        )
        self.owner_write.refresh_from_db()
        self.assertFalse(self.owner_write.allows_write)

    def test_create_previews_then_saves(self):
        values = {"full_name": "Test Club", "short_name": "Test", "abbreviation": "TST"}
        preview = self.call(self.staff_read, sr.create_object, "team", values)
        self.assertEqual(preview["created"]["fields"]["abbreviation"], "TST")
        self.assertFalse(models.Team.objects.filter(abbreviation="TST").exists())
        self.call(self.staff_write, sr.create_object, "team", values, dry_run=False)
        self.assertTrue(models.Team.objects.filter(abbreviation="TST").exists())

    def test_delete_preview_shows_the_cascade(self):
        deal = models.Contract.objects.create(player=self.player, team=self.team)
        year = models.ContractYear.objects.create(contract=deal, year=2027, amount=1)
        preview = self.call(self.staff_read, sr.delete_object, "player", self.player.pk)
        self.assertTrue(preview["dry_run"], preview)
        self.assertEqual(preview["by_model"]["npl.contract"], 1)
        self.assertEqual(preview["links_cleared"]["npl.contractyear.contract"], 1)
        self.assertTrue(models.Contract.objects.filter(pk=deal.pk).exists())
        self.call(self.staff_write, sr.delete_object, "player", self.player.pk, dry_run=False)
        self.assertFalse(models.Player.objects.filter(pk=self.player.pk).exists())
        self.assertFalse(models.Contract.objects.filter(pk=deal.pk).exists())
        year.refresh_from_db()
        self.assertIsNone(year.contract_id)
        self.assertTrue(LogEntry.objects.filter(action_flag=3).exists())

    def test_a_one_off_job_gets_its_next_run_like_the_admin(self):
        values = {
            "name": "Load Rule 4 picks",
            "command": "load_rule4_picks",
            "args": "--year 2027",
            "mode": "once",
            "run_at": "2026-12-28T21:20:00Z",
        }
        jobs = models.ScheduledJob.objects.filter(command="load_rule4_picks")
        preview = self.call(self.staff_read, sr.create_object, "scheduledjob", values)
        self.assertEqual(preview["created"]["fields"]["next_run"], "2026-12-28T21:20:00+00:00", preview)
        self.assertFalse(jobs.exists())
        self.call(self.staff_write, sr.create_object, "scheduledjob", values, dry_run=False)
        job = jobs.get()
        self.assertEqual(job.next_run, job.run_at)
        self.assertEqual(job.cron, "")
        bad = self.call(self.staff_read, sr.create_object, "scheduledjob", {**values, "command": "nope"})
        self.assertIn("management command", bad["error"])
