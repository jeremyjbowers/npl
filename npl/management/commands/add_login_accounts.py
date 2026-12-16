"""Create login-only accounts. No owner, no club.

Sign-in is the email link at /accounts/login/. A blank password is still
marked usable by this Django, so a new account gets
``set_unusable_password()``, the same as ``load_roster_managers`` and a
blank password on the admin add form. An email that already has a user
is left alone: no second account, and no Owner row.
"""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.core.validators import validate_email
from django.db import IntegrityError, transaction

from users.models import User


# These five people get a login and nothing else.
LOGIN_ACCOUNTS = (
    ("Alex Remington", "afremington@gmail.com"),
    ("Nate Sweet", "nrsweet20@gmail.com"),
    ("Rhys White", "rhysbrandonwhite@gmail.com"),
    ("Michael Waterloo", "michael.waterloo3@gmail.com"),
    ("Dan Louis", "danieljlouis34@gmail.com"),
)


def _split_name(name):
    parts = (name or "").split()
    if len(parts) <= 1:
        return (name or "").strip(), ""
    return " ".join(parts[:-1]), parts[-1]


class Command(BaseCommand):
    help = (
        "Create login-only accounts for five people who are not club owners. "
        "Arguments, in order: --confirm. "
        "Without --confirm, nothing is written. "
        "With --confirm, each new person gets a user with an unusable password. "
        "Sign-in is the email link. No owner is created and they are not added to a team. "
        "An email that already has a user is left as it is."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Create the new users. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        confirm = options["confirm"]
        added = 0
        already = 0
        skipped = 0
        for name, raw_email in LOGIN_ACCOUNTS:
            email = User.objects.normalize_email(raw_email)
            try:
                validate_email(email)
            except ValidationError as exc:
                skipped += 1
                self.stdout.write(f"{name} <{raw_email}>: skipped ({exc})")
                continue
            if User.objects.filter(email__iexact=email).exists():
                already += 1
                self.stdout.write(f"{name} <{email}>: already a user")
                continue
            if not confirm:
                added += 1
                self.stdout.write(f"{name} <{email}>: would add")
                continue
            first_name, last_name = _split_name(name)
            try:
                with transaction.atomic():
                    user = User(email=email, first_name=first_name, last_name=last_name)
                    user.set_unusable_password()
                    user.save()
            except (ValidationError, IntegrityError, ValueError) as exc:
                skipped += 1
                self.stdout.write(f"{name} <{email}>: skipped ({exc})")
                continue
            added += 1
            self.stdout.write(f"{name} <{email}>: added")

        if confirm:
            summary = f"Added {added}."
        else:
            summary = f"Would add {added}."
        summary += f" Already a user: {already}."
        if skipped:
            summary += f" Skipped: {skipped}."
        if not confirm:
            summary += " Pass --confirm to create these users."
        self.stdout.write(summary)
