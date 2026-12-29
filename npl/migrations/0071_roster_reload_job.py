# The npl-reload worker ticks the scheduler. These jobs are what that
# worker used to run itself, once an hour: the roster workbook, then the
# live stat update.
#
# The roster workbook reload (reload_sheets) is retired: the site is the
# source of truth, and the sheet loaders now live in
# npl/deprecated/sheet_loaders, where Django cannot run them. A fresh
# database no longer gets that job. The job already on the live site is
# disabled and stays as it is; the scheduler refuses it as an unknown
# command if anyone turns it back on.

from django.db import migrations


HOURLY = "0 * * * *"

JOBS = (
    {
        "name": "Live stat update",
        "command": "live_update",
        "args": "",
        "mode": "recurring",
        "cron": HOURLY,
        "enabled": True,
    },
)


def _following_hour():
    from django.utils import timezone

    from npl.cron import next_after

    return next_after(HOURLY, timezone.localtime(timezone.now()))


def seed_scheduled_jobs(apps, schema_editor):
    ScheduledJob = apps.get_model("npl", "ScheduledJob")
    when = _following_hour()
    for spec in JOBS:
        if ScheduledJob.objects.filter(command=spec["command"], mode="recurring").exists():
            continue
        ScheduledJob.objects.create(next_run=when, is_running=False, **spec)


def unseed_scheduled_jobs(apps, schema_editor):
    ScheduledJob = apps.get_model("npl", "ScheduledJob")
    for spec in JOBS:
        ScheduledJob.objects.filter(
            name=spec["name"],
            command=spec["command"],
            cron=spec["cron"],
            mode="recurring",
        ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0070_exact_2027_salary_cap"),
    ]

    operations = [
        migrations.RunPython(seed_scheduled_jobs, unseed_scheduled_jobs),
    ]
