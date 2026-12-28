"""Staff MCP tools for the scheduled job engine (``npl.scheduler``).

Staff can list the management commands, create, read, update, and delete
jobs, queue one for the next tick, and read run logs. The worker
(bin/run_scheduled_jobs.sh) checks for due jobs every 60 seconds.

Commands can rewrite league data, so every write is a preview until
dry_run is false, and applying needs a read-write staff key. Saves go
through the admin's ScheduledJobAdmin.save_model, so next_run is set the
same way the admin sets it.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib.admin.models import ADDITION, CHANGE, DELETION
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from npl import models
from npl.mcp_app import staff_records as sr
from npl.mcp_app.staff import staff_user
from npl.transactions import service
from npl.scheduler import available_commands, command_help, split_args, tail_text

RUN_LIMIT = 50
LOG_PREVIEW_CHARS = 2_000


class JobError(Exception):
    pass


def _caught(fn):
    try:
        return fn()
    except JobError as exc:
        return {"error": str(exc)}
    except sr.RecordError as exc:
        return {"error": str(exc)}
    except ValidationError as exc:
        return {"error": sr._validation_text(exc)}
    except service.TransactionError as exc:
        return {"error": str(exc)}


def _iso(value):
    return timezone.localtime(value).isoformat() if value else None


def job_dict(job):
    return {
        "id": job.pk,
        "name": job.name,
        "command": job.command,
        "args": job.args,
        "mode": job.mode,
        "cron": job.cron or None,
        "run_at": _iso(job.run_at),
        "enabled": job.enabled,
        "next_run": _iso(job.next_run),
        "is_running": job.is_running,
        "max_runtime_minutes": job.max_runtime_minutes,
        "last_status": job.last_status or None,
        "last_started": _iso(job.last_started),
        "last_finished": _iso(job.last_finished),
        "last_error": job.last_error or None,
    }


def run_dict(run, full=False):
    limit = None if full else LOG_PREVIEW_CHARS
    clip = (lambda text: text) if full else (lambda text: tail_text(text, limit=limit))
    return {
        "id": run.pk,
        "job_id": run.job_id,
        "job": run.job.name,
        "status": run.status,
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "stdout": clip(run.stdout) or None,
        "stderr": clip(run.stderr) or None,
        "error": clip(run.error) or None,
    }


def _job(job_id):
    try:
        return models.ScheduledJob.objects.get(pk=int(job_id))
    except (models.ScheduledJob.DoesNotExist, TypeError, ValueError):
        raise JobError(f"No scheduled job has id {job_id}. staff_list_jobs lists them.")


def _when(run_at, in_minutes):
    """A one-off run time from an ISO time or a count of minutes from now."""
    if in_minutes is not None:
        if run_at:
            raise JobError("Pass run_at or in_minutes, not both.")
        minutes = int(in_minutes)
        if minutes < 0:
            raise JobError("in_minutes can't be negative.")
        return timezone.now() + timedelta(minutes=minutes)
    if not run_at:
        return None
    if str(run_at).strip().lower() == "now":
        return timezone.now()
    parsed = parse_datetime(str(run_at).strip())
    if parsed is None:
        raise JobError(f"Could not read run_at {run_at!r}. Use an ISO time such as 2027-01-15T09:00:00-05:00.")
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)  # the site timezone, like the admin
    return parsed


def _check_command(command):
    if command not in set(available_commands()):
        raise JobError(f"{command} is not a command the scheduler can run. staff_list_job_commands lists them.")


def _preview(result, dry_run):
    result["dry_run"] = dry_run
    if dry_run:
        result["next_step"] = (
            "Nothing was saved. Show this to the person, then call again with dry_run false."
        )
    return result


def _save_job(user, job, touched, note, change):
    try:
        job.full_clean(exclude=[f.name for f in job._meta.fields if f.name not in touched])
    except ValidationError as exc:
        raise JobError(sr._validation_text(exc))
    sr._save(user, job, touched, note, change=change)


# --- reads -------------------------------------------------------------------


def list_job_commands(search=None):
    def run():
        staff_user(write=False)
        text = (search or "").strip().lower()
        rows = []
        for name in available_commands():
            help_text = command_help(name)
            if text and text not in name.lower() and text not in help_text.lower():
                continue
            rows.append({"command": name, "help": help_text or None})
        return {"commands": rows}

    return _caught(run)


def list_jobs(enabled=None, command=None, status=None):
    def run():
        staff_user(write=False)
        qs = models.ScheduledJob.objects.all()
        if enabled is not None:
            qs = qs.filter(enabled=bool(enabled))
        if command:
            qs = qs.filter(command=command)
        if status:
            qs = qs.filter(last_status=status)
        return {
            "now": _iso(timezone.now()),
            "jobs": [job_dict(j) for j in qs.order_by("next_run", "name")],
        }

    return _caught(run)


def get_job(job_id, runs=5):
    def run():
        staff_user(write=False)
        job = _job(job_id)
        count = max(0, min(int(runs or 0), RUN_LIMIT))
        out = job_dict(job)
        out["help"] = command_help(job.command) or None
        out["runs"] = [run_dict(r) for r in job.runs.select_related("job").order_by("-started_at")[:count]]
        return out

    return _caught(run)


def list_job_runs(job_id=None, status=None, limit=20):
    def run():
        staff_user(write=False)
        qs = models.JobRun.objects.select_related("job").order_by("-started_at")
        if job_id is not None:
            qs = qs.filter(job=_job(job_id))
        if status:
            qs = qs.filter(status=status)
        size = max(1, min(int(limit or 20), RUN_LIMIT))
        return {"runs": [run_dict(r) for r in qs[:size]], "kept_for_days": 7}

    return _caught(run)


def get_job_run(run_id):
    def run():
        staff_user(write=False)
        try:
            item = models.JobRun.objects.select_related("job").get(pk=int(run_id))
        except (models.JobRun.DoesNotExist, TypeError, ValueError):
            raise JobError(f"No job run has id {run_id}.")
        return run_dict(item, full=True)

    return _caught(run)


# --- writes ------------------------------------------------------------------


def schedule_job(
    command,
    args="",
    name=None,
    run_at=None,
    in_minutes=None,
    cron=None,
    max_runtime_minutes=None,
    note="",
    dry_run=True,
):
    def run():
        user = staff_user(write=not dry_run)
        _check_command(command)
        when = _when(run_at, in_minutes)
        if when and cron:
            raise JobError("Pass run_at or in_minutes for a one-off, or cron for a recurring job, not both.")
        if not when and not cron:
            raise JobError("Pass run_at or in_minutes for a one-off job, or cron for a recurring one.")
        try:
            split_args(args or "")
        except ValueError as exc:
            raise JobError(f"Could not read these flags: {exc}")

        def do():
            job = models.ScheduledJob(
                name=(name or "").strip() or f"{command} {args or ''}".strip(),
                command=command,
                args=args or "",
                mode=models.ScheduledJob.ONCE if when else models.ScheduledJob.RECURRING,
                cron="" if when else cron.strip(),
                run_at=when,
            )
            if max_runtime_minutes is not None:
                job.max_runtime_minutes = int(max_runtime_minutes)
            touched = [f.name for f in job._meta.fields]
            _save_job(user, job, touched, note, change=False)
            job.refresh_from_db()
            if not dry_run:
                sr._log(user, job, ADDITION, sr._message("Scheduled", [], note))
            return {"job": job_dict(job), "help": command_help(command) or None}

        return _preview(sr._write(user, dry_run, sr._message("Scheduled", [], note), do), dry_run)

    return _caught(run)


UPDATABLE = ("name", "command", "args", "cron", "max_runtime_minutes", "enabled")


def update_job(job_id, changes=None, run_at=None, in_minutes=None, note="", dry_run=True):
    """Change a job. changes holds name, command, args, cron, max_runtime_minutes, enabled.

    run_at or in_minutes makes it a one-off at that time; cron makes it recurring.
    """

    def run():
        user = staff_user(write=not dry_run)
        values = dict(changes or {})
        unknown = sorted(set(values) - set(UPDATABLE))
        if unknown:
            raise JobError(
                "These can't be changed here: " + ", ".join(unknown)
                + ". Pass name, command, args, cron, max_runtime_minutes, or enabled, "
                "and run_at or in_minutes for a one-off time."
            )
        when = _when(run_at, in_minutes)
        if when and values.get("cron"):
            raise JobError("Pass a one-off time or a cron rule, not both.")
        if "command" in values:
            _check_command(values["command"])
        if not values and when is None:
            raise JobError("Nothing to change.")

        def do():
            job = _job(job_id)
            if job.is_running:
                raise JobError(f"{job.name} is running now. Change it after this run finishes.")
            before = job_dict(job)
            touched = []
            for key, value in values.items():
                if key == "enabled":
                    value = bool(value)
                elif key == "max_runtime_minutes":
                    value = int(value)
                elif value is None:
                    value = ""
                setattr(job, key, value)
                touched.append(key)
            if when is not None:
                job.mode = models.ScheduledJob.ONCE
                job.run_at = when
                touched += ["mode", "run_at"]
                if "enabled" not in values:
                    job.enabled = True  # a one-off that already ran turned itself off
                    touched.append("enabled")
            elif values.get("cron"):
                job.mode = models.ScheduledJob.RECURRING
                job.run_at = None
                touched += ["mode", "run_at"]
            if job.mode == models.ScheduledJob.RECURRING and "cron" in touched:
                job.next_run = None  # save_model recomputes it from the new rule
            _save_job(user, job, touched, note, change=True)
            job.refresh_from_db()
            after = job_dict(job)
            diff = {k: {"before": before[k], "after": after[k]} for k in after if before[k] != after[k]}
            if not dry_run:
                sr._log(user, job, CHANGE, sr._message("Changed", touched, note))
            return {"job": after, "changes": diff}

        return _preview(sr._write(user, dry_run, sr._message("Changed", list(values), note), do), dry_run)

    return _caught(run)


def run_job_now(job_id, note="", dry_run=True):
    """Queue a job for the worker's next tick, like the admin's Run on the next tick."""

    def run():
        user = staff_user(write=not dry_run)

        def do():
            job = _job(job_id)
            if job.is_running:
                raise JobError(f"{job.name} is already running.")
            job.enabled = True
            job.next_run = timezone.now()
            job.save(update_fields=["enabled", "next_run", "last_modified"])
            if not dry_run:
                sr._log(user, job, CHANGE, sr._message("Queued for the next tick", [], note))
            out = {"job": job_dict(job), "help": command_help(job.command) or None}
            out["effect"] = (
                f"The worker runs {job.command} {job.args}".strip()
                + " within about a minute. A recurring job then returns to its cron rule; "
                "a one-off turns itself off."
            )
            return out

        return _preview(sr._write(user, dry_run, "Queued over MCP", do), dry_run)

    return _caught(run)


def delete_job(job_id, note="", dry_run=True):
    def run():
        user = staff_user(write=not dry_run)

        def do():
            job = _job(job_id)
            if job.is_running:
                raise JobError(f"{job.name} is running now. Pause it (enabled false) or wait for it to finish.")
            gone = job_dict(job)
            logs = job.runs.count()
            if not dry_run:
                sr._log(user, job, DELETION, sr._message("Deleted", [], note))
            sr._delete(user, job, note)
            return {"deleted": gone, "run_logs_deleted": logs}

        return _preview(sr._write(user, dry_run, "Deleted over MCP", do), dry_run)

    return _caught(run)
