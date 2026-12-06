from django.core.management.base import BaseCommand

from npl.directors import grant_site_admins


class Command(BaseCommand):
    help = "Mark the site admins as Django superusers. Takes no arguments."

    def handle(self, *args, **options):
        updated, missing = grant_site_admins()
        if updated:
            self.stdout.write(self.style.SUCCESS("Site admins: " + ", ".join(updated)))
        else:
            self.stdout.write("No site admin accounts were updated.")
        if missing:
            self.stdout.write(self.style.WARNING("No login account yet for: " + ", ".join(missing)))
