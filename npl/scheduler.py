"""Find the admin jobs that are due and run them one at a time.

Each run keeps a truncated log. Logs older than a week are deleted.
"""

import ast
import functools
import importlib.util
import logging
import shlex
import traceback
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from io import StringIO
from pathlib import Path

from django.core.management import call_command, get_commands, load_command_class
from django.db import transaction
from django.utils import timezone

from npl import models
from npl.cron import next_after


logger = logging.getLogger(__name__)

DISPATCHER_COMMAND = "run_scheduled_jobs"
LOG_MAX_CHARS = 2_000
JOB_SUMMARY_MAX_CHARS = LOG_MAX_CHARS
LOG_RETENTION = timedelta(days=7)
STALE_MESSAGE = "Stopped: this run was still marked running when its time limit passed."

# Commands that wipe or rebuild the league's data wholesale. They stay on
# disk for local development, but the scheduler never offers or runs them:
# the site is the source of truth, and nothing should be restored over it.
LOCAL_ONLY_COMMANDS = frozenset({"reload"})
LOCAL_ONLY_MESSAGE = "{name} is local-only: it replaces the league's data, so the scheduler does not run it."


def available_commands():
    """Management commands the admin can schedule.

    The dispatcher and the local-only commands are left out.
    """
    return sorted(
        name
        for name in get_commands()
        if name != DISPATCHER_COMMAND and name not in LOCAL_ONLY_COMMANDS
    )


def _static_string(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _static_string(node.left)
        right = _static_string(node.right)
        if left is None or right is None:
            return None
        return left + right
    return None


def _help_from_source(app_name, name):
    """Command.help from the module source.

    Importing the module would run class-body work. A few commands call
    Google Sheets or open files as soon as the class statement runs.
    """
    spec = importlib.util.find_spec(f"{app_name}.management.commands.{name}")
    origin = getattr(spec, "origin", None) if spec is not None else None
    if not origin or not origin.endswith(".py"):
        return None
    try:
        tree = ast.parse(Path(origin).read_text())
    except (OSError, SyntaxError):
        return None
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "Command":
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "help":
                    return _static_string(stmt.value)
        return ""
    return ""


@functools.lru_cache(maxsize=None)
def command_help(name):
    """Short help from the command class. Empty when Command.help is blank."""
    app_name = get_commands().get(name)
    if not app_name:
        return ""
    text = _help_from_source(app_name, name)
    if text is None:
        try:
            command = load_command_class(app_name, name)
        except Exception:
            return ""
        text = getattr(command, "help", "") or ""
    return str(text).strip()


def split_args(args):
    """Shell-split the flags stored on a job. Blank means no flags."""
    if not args or not args.strip():
        return []
    return shlex.split(args)


def tail_text(value, limit=LOG_MAX_CHARS):
    """Keep the end of a log. Failures are usually the last thing printed."""
    if not value:
        return ""
    text = str(value)
    if len(text) <= limit:
        return text
    marker = f"\n… truncated to the last {limit} characters …\n"
    if len(marker) >= limit:
        return text[-limit:]
    return marker + text[-(limit - len(marker)):]


def following_run(expression, after=None):
    """Next cron match after `after`, in the site timezone."""
    after = timezone.localtime(after or timezone.now())
    return next_after(expression, after)


def run_due_jobs(now=None):
    """Run each enabled job whose next run is due. One failure does not stop the rest."""
    now = now or timezone.now()
    recover_stale(now)
    purge_old_runs(now)
    runs = []
    for job_id in due_ids(now):
        run = run_job(job_id, now)
        if run is not None:
            runs.append(run)
    return runs


def due_ids(now):
    return list(
        models.ScheduledJob.objects.filter(enabled=True, is_running=False, next_run__lte=now)
        .order_by("next_run", "id")
        .values_list("id", flat=True)
    )


def recover_stale(now):
    """A crashed worker leaves a job marked running. Past the time limit, that run failed."""
    job_ids = list(models.ScheduledJob.objects.filter(is_running=True).values_list("id", flat=True))
    for job_id in job_ids:
        with transaction.atomic():
            job = models.ScheduledJob.objects.select_for_update().get(pk=job_id)
            if not job.is_running:
                continue
            limit = timedelta(minutes=job.max_runtime_minutes or 1)
            if job.last_started and now - job.last_started < limit:
                continue
            open_run = job.runs.filter(status=models.JobRun.RUNNING).order_by("-started_at").first()
            if open_run is not None:
                open_run.status = models.JobRun.FAILED
                open_run.finished_at = now
                open_run.error = STALE_MESSAGE
                open_run.save(update_fields=["status", "finished_at", "error", "last_modified"])
            job.is_running = False
            job.last_status = models.JobRun.FAILED
            job.last_error = STALE_MESSAGE
            job.last_finished = now
            job.save(update_fields=["is_running", "last_status", "last_error", "last_finished", "last_modified"])


def purge_old_runs(now):
    """Drop logs that started more than 7 days ago. A live run under its time limit stays."""
    cutoff = now - LOG_RETENTION
    models.JobRun.objects.filter(started_at__lt=cutoff).exclude(
        status=models.JobRun.RUNNING,
        job__is_running=True,
    ).delete()


def run_job(job_id, now):
    claimed = _claim(job_id, now)
    if claimed is None:
        return None
    job, run = claimed
    ok = True
    error = ""
    stdout = StringIO()
    stderr = StringIO()
    try:
        argv, refusal = _prepare(job)
        if refusal:
            ok = False
            error = refusal
        else:
            try:
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    call_command(job.command, *argv, stdout=stdout, stderr=stderr)
            except SystemExit as exc:
                if exc.code not in (0, None):
                    ok = False
                    error = f"The command exited with status {exc.code}."
            except Exception:
                ok = False
                error = traceback.format_exc()
    finally:
        try:
            _finish(job.pk, run.pk, ok, stdout.getvalue(), stderr.getvalue(), error)
        except Exception:
            logger.exception("Could not record scheduled job %s", job_id)
            models.ScheduledJob.objects.filter(pk=job_id).update(
                is_running=False,
                last_status=models.JobRun.FAILED,
                last_error="The scheduler could not record this run.",
            )
    run.refresh_from_db()
    return run


def _claim(job_id, now):
    with transaction.atomic():
        job = (
            models.ScheduledJob.objects.select_for_update(skip_locked=True)
            .filter(pk=job_id, enabled=True, is_running=False, next_run__lte=now)
            .first()
        )
        if job is None:
            return None
        started = timezone.now()
        run = models.JobRun.objects.create(
            job=job,
            status=models.JobRun.RUNNING,
            started_at=started,
        )
        job.is_running = True
        job.last_started = started
        job.last_status = models.JobRun.RUNNING
        job.last_error = ""
        job.save(update_fields=["is_running", "last_started", "last_status", "last_error", "last_modified"])
        return job, run


def _prepare(job):
    if job.command == DISPATCHER_COMMAND:
        return None, "The scheduler does not run itself."
    if job.command in LOCAL_ONLY_COMMANDS:
        return None, LOCAL_ONLY_MESSAGE.format(name=job.command)
    if job.command not in get_commands():
        return None, f"Unknown management command: {job.command}"
    try:
        return split_args(job.args), None
    except ValueError as exc:
        return None, f"Could not read these flags: {exc}"


def _finish(job_id, run_id, ok, stdout, stderr, error):
    finished = timezone.now()
    status = models.JobRun.SUCCESS if ok else models.JobRun.FAILED
    with transaction.atomic():
        job = models.ScheduledJob.objects.select_for_update().get(pk=job_id)
        run = models.JobRun.objects.get(pk=run_id)
        run.status = status
        run.finished_at = finished
        run.stdout = tail_text(stdout)
        run.stderr = tail_text(stderr)
        run.error = tail_text(error)
        run.save()
        job.is_running = False
        job.last_finished = finished
        job.last_status = status
        job.last_error = "" if ok else tail_text(error, limit=JOB_SUMMARY_MAX_CHARS)
        if job.mode == models.ScheduledJob.ONCE:
            job.enabled = False
        else:
            try:
                job.next_run = following_run(job.cron, finished)
            except ValueError as exc:
                job.enabled = False
                if not job.last_error:
                    job.last_error = tail_text(str(exc), limit=JOB_SUMMARY_MAX_CHARS)
        job.save()
