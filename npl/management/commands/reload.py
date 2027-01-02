import os

os.environ["DJANGO_COLORS"] = "nocolor"

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = (
        "Local development only: drop and recreate the npl database from data/sql/npl.sql. "
        "Takes no arguments. Refused when DEBUG is off, and the scheduler never runs it."
    )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "reload drops the whole database and is for local development only. "
                "The site is the source of truth; it is refused when DEBUG is off."
            )
        os.system("dropdb npl")
        os.system("createdb npl")
        os.system("psql npl < data/sql/npl.sql")
