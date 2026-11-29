"""Run every scheduled job that is due.

bin/run_scheduled_jobs.sh calls this every 60 seconds.
"""

from django.core.management.base import BaseCommand

from npl.scheduler import run_due_jobs


class Command(BaseCommand):
    help = "Run scheduled jobs that are due. A 60-second loop calls this."

    def handle(self, *args, **options):
        runs = run_due_jobs()
        if not runs:
            self.stdout.write("No jobs due.")
            return
        for run in runs:
            self.stdout.write(f"{run.job.name}: {run.status}")
