"""The admin scheduler: cron rules, due jobs, flags, failures, and log retention."""

from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from npl import models
from npl.cron import matches, next_after, parse_cron
from npl.scheduler import (
    DISPATCHER_COMMAND,
    JOB_SUMMARY_MAX_CHARS,
    LOG_MAX_CHARS,
    LOG_RETENTION,
    available_commands,
    command_help,
    following_run,
    run_due_jobs,
    split_args,
    tail_text,
)


User = get_user_model()
UTC = dt_timezone.utc


def aware(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def zone_key(moment):
    return getattr(moment.tzinfo, "key", None)


class CronUnitTests(SimpleTestCase):
    def test_hourly_rule_lands_on_the_next_hour(self):
        found = next_after("0 * * * *", aware(2026, 6, 15, 10, 30))
        self.assertEqual(found, aware(2026, 6, 15, 11, 0))

    def test_a_matching_minute_is_not_returned_when_it_is_already_now(self):
        found = next_after("30 * * * *", aware(2026, 6, 15, 10, 30))
        self.assertEqual(found, aware(2026, 6, 15, 11, 30))

    def test_step_and_list_rules(self):
        self.assertEqual(next_after("*/15 * * * *", aware(2026, 6, 15, 10, 0)), aware(2026, 6, 15, 10, 15))
        self.assertEqual(next_after("0,30 * * * *", aware(2026, 6, 15, 10, 30)), aware(2026, 6, 15, 11, 0))
        self.assertEqual(next_after("0 9-17 * * *", aware(2026, 6, 15, 17, 0)), aware(2026, 6, 16, 9, 0))

    def test_sunday_may_be_written_as_zero_or_seven(self):
        sunday = aware(2026, 6, 14, 12, 0)
        self.assertEqual(sunday.weekday(), 6)
        self.assertEqual(next_after("0 0 * * 0", sunday), aware(2026, 6, 21, 0, 0))
        self.assertEqual(next_after("0 0 * * 7", sunday), aware(2026, 6, 21, 0, 0))

    def test_a_restricted_day_and_weekday_match_either_one(self):
        expr = "15 8 15 * 3"
        start = aware(2026, 1, 1, 0, 0)
        found = next_after(expr, start)
        cron_dow = (found.weekday() + 1) % 7
        self.assertTrue(found.day == 15 or cron_dow == 3, found)
        self.assertEqual((found.hour, found.minute), (8, 15))
        cursor = start + timedelta(minutes=1)
        while cursor < found:
            self.assertFalse(matches(expr, cursor), cursor.isoformat())
            cursor += timedelta(minutes=1)

    def test_star_day_does_not_open_every_weekday(self):
        found = next_after("0 6 * * 3", aware(2026, 6, 15, 0, 0))
        self.assertEqual((found.weekday() + 1) % 7, 3)
        self.assertEqual(found.hour, 6)

    def test_invalid_rules_are_rejected(self):
        for expr in ("* * *", "60 * * * *", "nope * * * *", "* * * *", "*/0 * * * *"):
            with self.subTest(expr=expr):
                with self.assertRaises(ValueError):
                    parse_cron(expr)
                    next_after(expr, aware(2026, 6, 15, 0, 0))

    def test_february_31_never_comes(self):
        with self.assertRaises(ValueError):
            next_after("0 0 31 2 *", aware(2026, 1, 1, 0, 0))

    def test_the_project_timezone_is_eastern(self):
        self.assertEqual(timezone.get_current_timezone_name(), "US/Eastern")

    def test_following_run_is_read_in_eastern_time(self):
        # 14:30 UTC on 15 Jan 2026 is 9:30 Eastern. The next 10:00 Eastern is 15:00 UTC.
        found = following_run("0 10 * * *", aware(2026, 1, 15, 14, 30))
        self.assertEqual(found, aware(2026, 1, 15, 15, 0))
        self.assertEqual(zone_key(found), "US/Eastern")


class LogTextUnitTests(SimpleTestCase):
    def test_short_text_is_kept_whole(self):
        self.assertEqual(tail_text("ok"), "ok")
        self.assertEqual(tail_text(""), "")
        self.assertEqual(tail_text(None), "")

    def test_long_text_keeps_the_tail(self):
        text = "HEAD" + ("x" * 50000) + "TAIL"
        result = tail_text(text, limit=1000)
        self.assertLessEqual(len(result), 1000)
        self.assertTrue(result.endswith("TAIL"))
        self.assertNotIn("HEAD", result)
        self.assertIn("truncated", result)

    def test_flags_split_like_a_shell(self):
        self.assertEqual(split_args(""), [])
        self.assertEqual(split_args("   "), [])
        self.assertEqual(split_args("--season 2025 --dry-run"), ["--season", "2025", "--dry-run"])
        self.assertEqual(split_args("-c \"print('FLAG-OK')\""), ["-c", "print('FLAG-OK')"])

    def test_a_broken_quote_is_rejected(self):
        with self.assertRaises(ValueError):
            split_args('--season "2025')

    def test_discovery_lists_real_commands_and_hides_the_dispatcher(self):
        names = available_commands()
        self.assertIn("live_update", names)
        self.assertIn("shell", names)
        self.assertNotIn(DISPATCHER_COMMAND, names)
        self.assertEqual(names, sorted(set(names)))


# Arguments a commissioner types, in order. An empty list means the command takes none.
COMMAND_HELP_ARGUMENTS = {
    "accrue_service_time": ["--confirm"],
    "add_login_accounts": ["--confirm"],
    "activate_injured_list": ["--confirm"],
    "archive_download_fg_stats": ["season"],
    "assign_cash_and_ifa": ["--year"],
    "archive_update_stats_from_fg_stats": ["season"],
    "backfill_trades": ["--dry-run"],
    "backfill_transaction_players": ["--dry-run"],
    "build_week_cards": ["--season", "--week", "--team"],
    "check_committed_transactions": ["--year", "--repair"],
    "compare_free_agent_sheet": ["--names"],
    "correct_posted_departures": ["--dry-run"],
    "create_owner_api_token": ["--email", "--name", "--label", "--scope", "--list-owners"],
    "create_weekly_auctions": ["--dry-run", "--max-players", "--min-bid"],
    "draft_buddy": [],
    "draft_helper": [],
    "elect_veteran_free_agents": ["--confirm"],
    "find_open_ifa": [],
    "find_unowned_value": [],
    "fix_dupes": ["--trial"],
    "generate_schedule": ["--season", "--seed", "--dry-run", "--opening-day"],
    "grant_director_staff": [],
    "grant_site_admins": [],
    "harvest_farm_squad_names": ["--confirm", "--from-dir", "--overwrite"],
    "import_free_agent_mls": ["--confirm", "--names"],
    "import_ulmg": ["--dry-run", "--years"],
    "initial_load_scoresheet": [],
    "live_crosswalk_ids": [],
    "live_download_fg_rosters": [],
    "live_download_fg_stats": [],
    "live_download_mlb_depthcharts": [],
    "live_update": ["--cached"],
    "live_update_stats_from_fg_stats": [],
    "live_update_status_from_fg_rosters": [],
    "live_update_status_from_mlb_depthcharts": [],
    "load_durham_wishlist": [],
    "load_dynasty": [],
    "load_fgid_crosswalk": [],
    "load_mlb_rosters": [],
    "load_mlb_stats": [],
    "load_new_players": ["--mlb-ids"],
    "load_projected_salaries": ["--year", "--confirm"],
    "load_rule4_picks": ["--year", "--sheet-id", "--dry-run"],
    "load_unowned_mlb": [],
    "mcp_serve": [],
    "move_sickos_to_rats": ["--confirm"],
    "post_auction": ["--player", "--kind", "--minimum", "--increment", "--opens", "--holding-team", "--status", "--nominating-team", "--dry-run"],
    "post_deploy": [],
    "process_expired_auctions": ["--dry-run"],
    "project_pre_arb_raises": ["--from-year", "--to-year", "--confirm"],
    "purge_sim": ["--season", "--week"],
    "purge_spam_users": ["--delete", "--include-protected"],
    "reapply_executed_moves": [],
    "recalculate_cap_space": ["--year", "--dry-run"],
    "reload": [],
    "record_decline_buyouts": ["--charge-missing"],
    "relabel_tender_salaries": ["--year", "--club", "--group", "--compact", "--include-unclear", "--fix-check", "--keep", "--confirm"],
    "release_offseason_free_agents": ["--confirm"],
    "scrape_mlb_info": [],
    "settle_declined_options": [],
    "settle_offseason_outrights": ["--confirm"],
    "settle_vesting": [],
    "simulate_week": ["--season", "--week"],
    "sync_mlb_players": ["--season", "--dry-run", "--existing-only", "--mlb-ids", "--limit"],
    "turn_over_rosters": ["--from-year", "--to-year", "--confirm"],
    "util_save_all_players": ["--dry-run"],
    "watch_league": ["--appearances", "--stats", "--limit", "--loop", "--sleep", "--dry-run"],
}


class CommandHelpUnitTests(SimpleTestCase):
    def test_command_help_returns_the_class_help(self):
        from django.core.management import get_commands, load_command_class

        name = "generate_schedule"
        expected = str(load_command_class(get_commands()[name], name).help).strip()
        self.assertTrue(expected)
        self.assertEqual(command_help(name), expected)

    def test_command_help_is_empty_when_the_command_defines_none(self):
        # load_fg_stats is a script module in management/commands. It has no Command class.
        self.assertEqual(command_help("load_fg_stats"), "")
        self.assertEqual(command_help("not-a-real-command"), "")

    def test_npl_commands_name_their_arguments_in_typed_order(self):
        from django.core.management import get_commands

        npl_commands = sorted(
            name
            for name, app in get_commands().items()
            if app == "npl" and name not in {DISPATCHER_COMMAND, "load_fg_stats"}
        )
        self.assertEqual(npl_commands, sorted(COMMAND_HELP_ARGUMENTS))
        for name, tokens in COMMAND_HELP_ARGUMENTS.items():
            text = command_help(name)
            self.assertTrue(text.strip(), name)
            cursor = 0
            for token in tokens:
                found = text.find(token, cursor)
                self.assertGreaterEqual(
                    found,
                    0,
                    f"{name} help should mention {token!r} in order. Help: {text}",
                )
                cursor = found + len(token)

    def test_the_scheduler_form_shows_help_for_the_selected_command(self):
        from npl.admin import ScheduledJobForm

        form = ScheduledJobForm(initial={"command": "generate_schedule"})
        html = str(form["command"])
        text = command_help("generate_schedule")
        self.assertIn(f'id="id_command-help">{text}</div>', html)

    def test_the_scheduler_form_shows_nothing_when_help_is_empty(self):
        from npl.admin import ScheduledJobForm

        form = ScheduledJobForm(initial={"command": "load_fg_stats"})
        html = str(form["command"])
        self.assertIn('id="id_command-help" hidden></div>', html)
        self.assertNotIn("No help", html)
        self.assertIn("&quot;load_fg_stats&quot;: &quot;&quot;", html)


SEEDED_COMMANDS = ("live_update", "settle_declined_options")


def hold_seeded_jobs():
    """Hold the seeded jobs so a tick test does not run the hourly reload or the decline one-off."""
    models.ScheduledJob.objects.filter(command__in=SEEDED_COMMANDS).update(
        next_run=timezone.now() + timedelta(days=30)
    )


def due_job(**overrides):
    fields = dict(
        name="Job",
        command="shell",
        args="-c \"print('ok')\"",
        mode=models.ScheduledJob.RECURRING,
        cron="0 * * * *",
        enabled=True,
        is_running=False,
        max_runtime_minutes=180,
        next_run=timezone.now() - timedelta(minutes=1),
    )
    fields.update(overrides)
    return models.ScheduledJob.objects.create(**fields)


class ScheduledJobIntegrationTests(TestCase):
    def setUp(self):
        hold_seeded_jobs()

    def test_a_due_job_runs_and_a_future_job_waits(self):
        due = due_job(name="Due")
        waiting = due_job(name="Waiting", next_run=timezone.now() + timedelta(hours=2))
        run_due_jobs()
        due.refresh_from_db()
        waiting.refresh_from_db()
        self.assertEqual(due.runs.get().status, models.JobRun.SUCCESS)
        self.assertFalse(due.is_running)
        self.assertGreater(due.next_run, timezone.now())
        self.assertEqual(waiting.runs.count(), 0)

    def test_flags_are_passed_through_to_the_command(self):
        job = due_job(name="Flags", args="-c \"print('FLAG-OK')\"")
        run_due_jobs()
        self.assertIn("FLAG-OK", job.runs.get().stdout)

    def test_a_failure_is_recorded_and_the_next_job_still_runs(self):
        now = timezone.now()
        bad = due_job(
            name="Bad",
            args="-c \"raise RuntimeError('boom')\"",
            next_run=now - timedelta(minutes=5),
        )
        good = due_job(
            name="Good",
            args="-c \"print('SECOND')\"",
            next_run=now - timedelta(minutes=1),
        )
        run_due_jobs()
        bad_run = bad.runs.get()
        good_run = good.runs.get()
        self.assertEqual(bad_run.status, models.JobRun.FAILED)
        self.assertIn("boom", bad_run.error)
        self.assertEqual(good_run.status, models.JobRun.SUCCESS)
        self.assertIn("SECOND", good_run.stdout)
        self.assertGreaterEqual(good_run.started_at, bad_run.finished_at)
        bad.refresh_from_db()
        self.assertTrue(bad.enabled)
        self.assertGreater(bad.next_run, timezone.now())
        self.assertFalse(bad.is_running)

    def test_a_one_off_runs_once_and_then_turns_itself_off(self):
        when = timezone.now() - timedelta(minutes=1)
        job = due_job(
            name="Once",
            mode=models.ScheduledJob.ONCE,
            cron="",
            run_at=when,
            next_run=when,
        )
        run_due_jobs()
        run_due_jobs()
        job.refresh_from_db()
        self.assertEqual(job.runs.count(), 1)
        self.assertFalse(job.enabled)
        self.assertEqual(job.runs.get().status, models.JobRun.SUCCESS)

    def test_a_failed_one_off_does_not_retry_every_tick(self):
        when = timezone.now() - timedelta(minutes=1)
        job = due_job(
            name="Once failed",
            mode=models.ScheduledJob.ONCE,
            cron="",
            run_at=when,
            next_run=when,
            args="-c \"raise RuntimeError('nope')\"",
        )
        run_due_jobs()
        run_due_jobs()
        job.refresh_from_db()
        self.assertEqual(job.runs.count(), 1)
        self.assertEqual(job.runs.get().status, models.JobRun.FAILED)
        self.assertFalse(job.enabled)

    def test_a_disabled_job_does_not_run(self):
        job = due_job(name="Off", enabled=False)
        run_due_jobs()
        self.assertEqual(job.runs.count(), 0)

    def test_a_job_already_running_is_left_alone(self):
        started = timezone.now()
        job = due_job(name="Busy", is_running=True, last_started=started)
        models.JobRun.objects.create(job=job, status=models.JobRun.RUNNING, started_at=started)
        run_due_jobs()
        job.refresh_from_db()
        self.assertTrue(job.is_running)
        self.assertEqual(job.runs.count(), 1)
        self.assertEqual(job.runs.get().status, models.JobRun.RUNNING)

    def test_a_run_past_its_time_limit_is_failed_and_the_job_can_run_again(self):
        started = timezone.now() - timedelta(minutes=181)
        job = due_job(
            name="Stuck",
            is_running=True,
            last_started=started,
            max_runtime_minutes=180,
        )
        stale = models.JobRun.objects.create(job=job, status=models.JobRun.RUNNING, started_at=started)
        run_due_jobs()
        stale.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual(stale.status, models.JobRun.FAILED)
        self.assertIn("time limit", stale.error)
        self.assertFalse(job.is_running)
        self.assertEqual(job.runs.filter(status=models.JobRun.SUCCESS).count(), 1)

    def test_an_unknown_command_and_the_dispatcher_itself_fail_without_stopping_the_tick(self):
        now = timezone.now()
        unknown = due_job(name="Missing", command="not_a_real_command", next_run=now - timedelta(minutes=3))
        nested = due_job(name="Nested", command=DISPATCHER_COMMAND, next_run=now - timedelta(minutes=2))
        after = due_job(name="After", next_run=now - timedelta(minutes=1))
        run_due_jobs()
        self.assertEqual(unknown.runs.get().status, models.JobRun.FAILED)
        self.assertIn("Unknown", unknown.runs.get().error)
        self.assertEqual(nested.runs.get().status, models.JobRun.FAILED)
        self.assertIn("itself", nested.runs.get().error.lower())
        self.assertEqual(after.runs.get().status, models.JobRun.SUCCESS)

    def test_broken_flags_are_a_failed_run(self):
        job = due_job(name="Quotes", args='--season "2025')
        run_due_jobs()
        run = job.runs.get()
        self.assertEqual(run.status, models.JobRun.FAILED)
        self.assertIn("flags", run.error.lower())

    def test_a_long_log_is_stored_truncated_to_its_tail(self):
        job = due_job(name="Noisy", args="-c \"print('Z' * 80000)\"")
        run_due_jobs()
        stdout = job.runs.get().stdout
        self.assertLessEqual(len(stdout), LOG_MAX_CHARS)
        self.assertTrue(stdout.endswith("Z") or stdout.endswith("Z\n"))
        self.assertIn("truncated", stdout)
        self.assertGreater(stdout.count("Z"), 1000)

    def test_a_failed_job_keeps_about_two_thousand_chars_on_the_summary(self):
        job = due_job(name="Fails", args="-c \"raise RuntimeError('Y' * 5000)\"")
        run_due_jobs()
        job.refresh_from_db()
        run = job.runs.get()
        self.assertEqual(run.status, models.JobRun.FAILED)
        self.assertLessEqual(len(run.error), LOG_MAX_CHARS)
        self.assertLessEqual(len(job.last_error), JOB_SUMMARY_MAX_CHARS)
        self.assertGreater(len(job.last_error), JOB_SUMMARY_MAX_CHARS - 400)

    def test_logs_older_than_the_retention_window_are_deleted(self):
        job = due_job(name="Quiet", enabled=False, next_run=timezone.now() + timedelta(days=1))
        old = models.JobRun.objects.create(
            job=job,
            status=models.JobRun.SUCCESS,
            started_at=timezone.now() - LOG_RETENTION - timedelta(seconds=1),
            stdout="ancient",
        )
        kept = models.JobRun.objects.create(
            job=job,
            status=models.JobRun.SUCCESS,
            started_at=timezone.now() - LOG_RETENTION + timedelta(minutes=1),
            stdout="recent",
        )
        run_due_jobs()
        self.assertFalse(models.JobRun.objects.filter(pk=old.pk).exists())
        self.assertTrue(models.JobRun.objects.filter(pk=kept.pk).exists())

    def test_a_finished_run_is_rescheduled_in_eastern_time(self):
        job = due_job(name="Eastern", cron="0 10 * * *", args="-c \"print('z')\"")
        run_due_jobs()
        job.refresh_from_db()
        local = timezone.localtime(job.next_run)
        self.assertEqual(zone_key(local), "US/Eastern")
        self.assertEqual((local.hour, local.minute, local.second), (10, 0, 0))
        self.assertGreater(job.next_run, timezone.now() - timedelta(minutes=1))


class SeededRosterJobTests(TestCase):
    def test_no_sheet_reload_is_seeded_or_runnable(self):
        self.assertFalse(models.ScheduledJob.objects.filter(command="reload_sheets").exists())
        self.assertFalse(models.ScheduledJob.objects.filter(name="Reload roster workbook").exists())
        self.assertNotIn("reload_sheets", available_commands())

    def test_an_old_sheet_reload_job_fails_without_running(self):
        hold_seeded_jobs()
        job = due_job(name="Reload roster workbook", command="reload_sheets", args="")
        run_due_jobs()
        run = job.runs.get()
        self.assertEqual(run.status, models.JobRun.FAILED)
        self.assertIn("Unknown management command: reload_sheets", run.error)

    def test_the_database_reload_is_never_offered_or_run(self):
        self.assertNotIn("reload", available_commands())
        hold_seeded_jobs()
        job = due_job(name="Restore database", command="reload", args="")
        with mock.patch("npl.management.commands.reload.os.system") as system:
            run_due_jobs()
        system.assert_not_called()
        run = job.runs.get()
        self.assertEqual(run.status, models.JobRun.FAILED)
        self.assertIn("local-only", run.error)

    @override_settings(DEBUG=False)
    def test_the_database_reload_refuses_without_debug(self):
        with mock.patch("npl.management.commands.reload.os.system") as system:
            with self.assertRaises(CommandError):
                call_command("reload")
        system.assert_not_called()

    def test_the_live_stat_update_is_an_hourly_job(self):
        job = models.ScheduledJob.objects.get(name="Live stat update")
        self.assertEqual(job.command, "live_update")
        self.assertEqual(job.cron, "0 * * * *")
        self.assertEqual(job.mode, models.ScheduledJob.RECURRING)
        self.assertTrue(job.enabled)
        self.assertFalse(job.is_running)

    def test_settle_declined_options_is_a_one_off_after_deploy(self):
        job = models.ScheduledJob.objects.get(name="Settle declined options")
        self.assertEqual(job.command, "settle_declined_options")
        self.assertEqual(job.args, "")
        self.assertEqual(job.mode, models.ScheduledJob.ONCE)
        self.assertEqual(job.cron, "")
        self.assertTrue(job.enabled)
        self.assertFalse(job.is_running)
        self.assertEqual(job.run_at, job.next_run)
        self.assertIsNotNone(job.run_at)
        self.assertGreater(job.run_at, timezone.now() - timedelta(minutes=5))
        self.assertLess(job.run_at, timezone.now() + timedelta(minutes=21))


class ScheduledJobE2ETests(TestCase):
    def setUp(self):
        hold_seeded_jobs()
        self.user = User.objects.create_superuser(email="commish@example.com", password="password")
        self.client.force_login(self.user)

    def test_the_management_command_runs_due_jobs(self):
        job = due_job(name="From the command", args="-c \"print('FROM-TICK')\"")
        out = StringIO()
        call_command("run_scheduled_jobs", stdout=out)
        self.assertIn("From the command: success", out.getvalue())
        self.assertIn("FROM-TICK", job.runs.get().stdout)

    def test_the_management_command_says_when_nothing_is_due(self):
        out = StringIO()
        call_command("run_scheduled_jobs", stdout=out)
        self.assertIn("No jobs due.", out.getvalue())

    def test_the_add_page_lists_commands_and_hides_the_dispatcher(self):
        response = self.client.get(reverse("admin:npl_scheduledjob_add"))
        self.assertEqual(response.status_code, 200)
        names = [value for value, label in response.context["adminform"].form.fields["command"].choices]
        self.assertIn("live_update", names)
        self.assertIn("shell", names)
        self.assertNotIn(DISPATCHER_COMMAND, names)

    def test_a_commissioner_can_create_a_recurring_job_from_the_admin(self):
        response = self.client.post(
            reverse("admin:npl_scheduledjob_add"),
            {
                "name": "Nightly shell",
                "command": "shell",
                "args": '-c "print(1)"',
                "mode": models.ScheduledJob.RECURRING,
                "cron": "30 4 * * *",
                "enabled": "on",
                "max_runtime_minutes": "30",
                "_save": "Save",
            },
        )
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["adminform"].form.errors)
        job = models.ScheduledJob.objects.get(name="Nightly shell")
        self.assertEqual(job.cron, "30 4 * * *")
        self.assertTrue(job.enabled)
        self.assertIsNotNone(job.next_run)
        local = timezone.localtime(job.next_run)
        self.assertEqual(zone_key(local), "US/Eastern")
        self.assertEqual((local.hour, local.minute), (4, 30))
        self.assertGreater(job.next_run, timezone.now() - timedelta(minutes=1))

    def test_a_bad_cron_rule_is_rejected_on_the_add_page(self):
        response = self.client.post(
            reverse("admin:npl_scheduledjob_add"),
            {
                "name": "Broken",
                "command": "shell",
                "args": "",
                "mode": models.ScheduledJob.RECURRING,
                "cron": "not a cron",
                "enabled": "on",
                "max_runtime_minutes": "30",
                "_save": "Save",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "5 fields")
        self.assertFalse(models.ScheduledJob.objects.filter(name="Broken").exists())

    def test_a_one_off_without_a_time_is_rejected(self):
        response = self.client.post(
            reverse("admin:npl_scheduledjob_add"),
            {
                "name": "Loose",
                "command": "shell",
                "args": "",
                "mode": models.ScheduledJob.ONCE,
                "cron": "",
                "enabled": "on",
                "max_runtime_minutes": "30",
                "_save": "Save",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(models.ScheduledJob.objects.filter(name="Loose").exists())

    def test_run_on_the_next_tick_queues_an_idle_job_and_leaves_a_running_one(self):
        idle = due_job(
            name="Idle",
            enabled=False,
            next_run=timezone.now() + timedelta(days=3),
        )
        running = due_job(
            name="Running",
            is_running=True,
            last_started=timezone.now(),
            next_run=timezone.now() + timedelta(days=3),
        )
        before = running.next_run
        response = self.client.post(
            reverse("admin:npl_scheduledjob_changelist"),
            {
                "action": "queue_for_next_tick",
                "_selected_action": [str(idle.pk), str(running.pk)],
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        idle.refresh_from_db()
        running.refresh_from_db()
        self.assertTrue(idle.enabled)
        self.assertLessEqual(idle.next_run, timezone.now())
        self.assertTrue(running.is_running)
        self.assertEqual(running.next_run, before)

    def test_run_on_the_next_tick_runs_an_idle_one_off(self):
        when = timezone.now() + timedelta(days=2)
        job = models.ScheduledJob.objects.create(
            name="Once",
            command="shell",
            args="-c \"print('ONCE-TICK')\"",
            mode=models.ScheduledJob.ONCE,
            run_at=when,
            next_run=when,
            enabled=False,
        )
        response = self.client.post(
            reverse("admin:npl_scheduledjob_changelist"),
            {
                "action": "queue_for_next_tick",
                "_selected_action": [str(job.pk)],
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        run_due_jobs()
        job.refresh_from_db()
        run = job.runs.get()
        self.assertEqual(run.status, models.JobRun.SUCCESS)
        self.assertIn("ONCE-TICK", run.stdout)
        self.assertFalse(job.enabled)

    def _command_widget(self, response):
        content = response.content.decode()
        start = content.find('<select name="command"')
        end = content.find("</script>", start)
        self.assertGreaterEqual(start, 0, "command select missing")
        self.assertGreater(end, start, "command help script missing")
        return content[start:end]

    def test_the_change_page_shows_help_for_the_selected_command(self):
        job = models.ScheduledJob.objects.create(
            name="Draw a season",
            command="generate_schedule",
            mode=models.ScheduledJob.ONCE,
            run_at=timezone.now(),
            enabled=False,
        )
        response = self.client.get(reverse("admin:npl_scheduledjob_change", args=[job.pk]))
        self.assertEqual(response.status_code, 200)
        widget = self._command_widget(response)
        text = command_help("generate_schedule")
        self.assertIn(f'id="id_command-help">{text}</div>', widget)

    def test_the_change_page_shows_nothing_when_the_command_has_no_help(self):
        job = models.ScheduledJob.objects.create(
            name="Old stat script",
            command="load_fg_stats",
            mode=models.ScheduledJob.ONCE,
            run_at=timezone.now(),
            enabled=False,
        )
        response = self.client.get(reverse("admin:npl_scheduledjob_change", args=[job.pk]))
        self.assertEqual(response.status_code, 200)
        widget = self._command_widget(response)
        self.assertIn('id="id_command-help" hidden></div>', widget)
        self.assertNotIn("No help", widget)

    def test_a_job_log_shows_the_output_and_the_failure(self):
        job = due_job(name="Logged", args="-c \"raise RuntimeError('diagnose-me')\"")
        run_due_jobs()
        run = job.runs.get()
        response = self.client.get(reverse("admin:npl_jobrun_change", args=[run.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "diagnose-me")
        self.assertContains(response, "Failed")
