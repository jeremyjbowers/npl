"""Add roster-tab managers who are not already users or owners.

Each team tab names its people above the player table, as
``Title: Name (email)``. ``reload_sheets`` reads those tabs through
``utils.get_sheet`` (``{tab}!A:V`` on ``ROSTER_SHEET_ID``) and does not
create logins. ``initial_load_users`` creates accounts from the separate
Team Owners sheet by saving ``User(email=...)`` with no password.

This command reads the roster tabs. A blank password is still marked usable
by this Django, so a new account gets ``set_unusable_password()``: nothing
that can be typed, and the same email-link sign-in as the other owners.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.core.validators import validate_email
from django.db import IntegrityError, transaction

from npl import models, utils
from npl.sheetload import parse_roster_managers
from users.models import User


def _name_key(name):
    text = " ".join((name or "").split()).casefold()
    return text.replace(". ", ".")


def _split_name(name):
    parts = (name or "").split()
    if len(parts) <= 1:
        return (name or "").strip(), ""
    return " ".join(parts[:-1]), parts[-1]


def _owner_email(owner):
    if owner.email:
        return owner.email.strip()
    if owner.user_id and owner.user.email:
        return owner.user.email.strip()
    return ""


def classify_manager(manager, owners):
    """Return ``(status, detail)`` without writing.

    ``status`` is ``new``, ``user``, or ``owner``. A person already stored
    under this email, or an owner with this name, is left alone.
    """
    email = User.objects.normalize_email(manager["email"])
    if User.objects.filter(email__iexact=email).exists():
        return "user", ""
    for owner in owners:
        stored = _owner_email(owner)
        if stored and stored.casefold() == email.casefold():
            return "owner", stored
    key = _name_key(manager["name"])
    named = [owner for owner in owners if owner.name and _name_key(owner.name) == key]
    if len(named) == 1:
        stored = _owner_email(named[0])
        if not named[0].user_id and not stored:
            return "owner", "no linked user"
        return "owner", stored
    if len(named) > 1:
        return "owner", "more than one owner has this name"
    return "new", ""


def add_manager(team, manager, owners):
    """Create the user and owner and attach them to the club.

    The password is unusable. Nothing that can be typed is stored.
    """
    email = User.objects.normalize_email(manager["email"])
    validate_email(email)
    first_name, last_name = _split_name(manager["name"])
    with transaction.atomic():
        user = User(email=email, first_name=first_name, last_name=last_name)
        user.set_unusable_password()
        user.save()
        owner = models.Owner.objects.create(
            name=manager["name"],
            email=email,
            title=manager["title"],
            user=user,
        )
        team.owners.add(owner)
    owners.append(owner)
    return owner


def _label(status, detail, email, confirm):
    if status == "user":
        return "already a user"
    if status == "owner":
        if detail and "@" in detail and detail.casefold() != email.casefold():
            return f"already an owner as {detail}"
        if detail and "@" not in detail:
            return f"already an owner ({detail})"
        return "already an owner"
    if status == "link":
        return "linked to this club" if confirm else "would also link to this club"
    if status == "skipped":
        return f"skipped ({detail})"
    return "added" if confirm else "would add"


class Command(BaseCommand):
    help = (
        "Read manager name and email from each roster tab and add people who are not already users or owners. "
        "Arguments, in order: --confirm. "
        "Without --confirm, nothing is written. "
        "With --confirm, each new person gets an owner on that club and a user with an unusable password. "
        "Sign-in is the email link. No password is invented."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Create the new users and owners. Omit to print the list only.",
        )

    def handle(self, *args, **options):
        confirm = options["confirm"]
        owners = list(models.Owner.objects.select_related("user"))
        teams = (
            models.Team.objects.filter(active=True)
            .exclude(tab_id="")
            .exclude(tab_id__isnull=True)
            .order_by("full_name", "id")
        )
        self.stdout.write(
            f"Roster sheet {settings.ROSTER_SHEET_ID}, each tab at A:V, "
            "manager cells above the player table."
        )
        counts = {"added": 0, "would add": 0, "already a user": 0, "already an owner": 0, "skipped": 0}
        created = {}
        for team in teams:
            tab = team.tab_id.strip()
            grid = utils.get_sheet(settings.ROSTER_SHEET_ID, f"{tab}!A:V", value_cutoff=None) or []
            managers = parse_roster_managers(grid)
            if not managers:
                self.stdout.write(f"{tab}: no manager emails above the roster.")
                continue
            for manager in managers:
                email = User.objects.normalize_email(manager["email"])
                key = email.casefold()
                if key in created:
                    status, detail = "link", ""
                    if confirm:
                        team.owners.add(created[key])
                else:
                    status, detail = classify_manager(manager, owners)
                    if status == "new" and confirm:
                        try:
                            created[key] = add_manager(team, manager, owners)
                        except (ValidationError, IntegrityError, ValueError) as exc:
                            status, detail = "skipped", exc
                    elif status == "new":
                        created[key] = None

                label = _label(status, detail, email, confirm)
                if label == "already a user":
                    counts["already a user"] += 1
                elif label.startswith("already an owner"):
                    counts["already an owner"] += 1
                elif label in {"added", "linked to this club"}:
                    counts["added"] += 1
                elif label in {"would add", "would also link to this club"}:
                    counts["would add"] += 1
                else:
                    counts["skipped"] += 1
                self.stdout.write(
                    f"{tab} {manager['cell']} {manager['name']} <{email}> "
                    f"{manager['title']}: {label}"
                )

        if confirm:
            summary = f"Added {counts['added']}."
        else:
            summary = f"Would add {counts['would add']}."
        summary += (
            f" Already a user: {counts['already a user']}."
            f" Already an owner: {counts['already an owner']}."
        )
        if counts["skipped"]:
            summary += f" Skipped: {counts['skipped']}."
        if not confirm:
            summary += " Pass --confirm to create the new users and owners."
        self.stdout.write(summary)
