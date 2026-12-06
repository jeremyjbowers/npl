# The npl-reload worker ticks the scheduler. These jobs are what that
# worker used to run itself, once an hour: the roster workbook, then the
# live stat update.

from django.db import migrations


HOURLY = "0 * * * *"

JOBS = (
    {
        "name": "Reload roster workbook",
        "command": "reload_sheets",
        "args": "",
        "mode": "recurring",
        "cron": HOURLY,
        "enabled": True,
    },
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
