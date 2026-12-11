# One-off for declines that posted before the roster and the cap followed.
# npl-reload ticks the scheduler every minute. run_at is twenty minutes
# after this migration so the worker still on the previous release does
# not claim the job, miss the command, and turn the one-off off.

from datetime import timedelta

from django.db import migrations


NAME = "Settle declined options"
COMMAND = "settle_declined_options"
WAIT = timedelta(minutes=20)


def seed_settle_declined_options(apps, schema_editor):
    from django.utils import timezone

    ScheduledJob = apps.get_model("npl", "ScheduledJob")
    if ScheduledJob.objects.filter(command=COMMAND, mode="once").exists():
        return
    when = timezone.now() + WAIT
    ScheduledJob.objects.create(
        name=NAME,
        command=COMMAND,
        args="",
        mode="once",
        cron="",
        run_at=when,
        next_run=when,
        enabled=True,
        is_running=False,
    )


def unseed_settle_declined_options(apps, schema_editor):
    ScheduledJob = apps.get_model("npl", "ScheduledJob")
    ScheduledJob.objects.filter(name=NAME, command=COMMAND, mode="once").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0079_contractyear_decline_settled"),
    ]

    operations = [
        migrations.RunPython(seed_settle_declined_options, unseed_settle_declined_options),
    ]
