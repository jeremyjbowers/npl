"""Point the Sickos club's books at Rats, then hide Sickos.

The roster workbook is not the source of truth for moves already posted on
the site. The retired sheet loaders in ``npl/deprecated/sheet_loaders``
cleared ``player.team`` and loaded the workbook back over those moves.
This command does not read a sheet.

It refuses to run unless it finds one Sickos row and one other Rats row.
It does not delete the Sickos row. A delete from the admin crashes while
collecting related players, and a completed delete would cascade contracts
and the transaction ledger.
"""

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.db.models import ForeignKey, OneToOneField, Q

from npl.models import Team
from npl.payroll import refresh_books


# Payroll, contract salary, carried salary, and cap space are worked out
# from contracts and the ledger (npl.payroll), so they are recalculated,
# not copied.
MONEY = (
    "cash_borrowing",
    "luxury_cap_space",
    "cash",
    "ifa",
)


def _is_rob_orr(owner):
    name = " ".join((owner.name or "").split()).casefold()
    emails = [(owner.email or "").strip().casefold()]
    if owner.user_id and getattr(owner, "user", None) and owner.user.email:
        emails.append(owner.user.email.strip().casefold())
    return name == "rob orr" or "orrrobf@gmail.com" in emails


def _one_club(label, rows):
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise CommandError(f"No {label} club found.")
    listing = ", ".join(
        f"pk={team.pk} {team.full_name} / {team.short_name} tab={team.tab_id!r} active={team.active}"
        for team in rows
    )
    raise CommandError(f"Expected one {label} club, found {len(rows)}: {listing}")


def find_clubs():
    """The Sickos row, and the other row that is Rats."""
    sickos_rows = list(
        Team.objects.filter(
            Q(short_name__iexact="Sickos") | Q(full_name__iexact="Absolute Sickos")
        ).distinct().order_by("pk")
    )
    sickos = _one_club("Sickos", sickos_rows)
    rats_rows = list(
        Team.objects.filter(
            Q(short_name__iexact="Rats") | Q(full_name__iexact="Rats") | Q(tab_id="Rats #8")
        )
        .exclude(pk=sickos.pk)
        .distinct()
        .order_by("pk")
    )
    return sickos, _one_club("Rats", rats_rows)


def _links(sickos):
    found = []
    for model in apps.get_models():
        if model._meta.auto_created:
            continue
        for field in model._meta.local_fields:
            if isinstance(field, (ForeignKey, OneToOneField)) and field.related_model is Team:
                count = model.objects.filter(**{field.name: sickos}).count()
                if count:
                    found.append((model, field, count))
        for field in model._meta.local_many_to_many:
            if field.related_model is Team:
                count = model.objects.filter(**{field.name: sickos}).count()
                if count:
                    found.append((model, field, count))
    return found


def _retarget(sickos, rats, write):
    """Move foreign keys and many-to-many links. Return lines and leftover counts."""
    lines = []
    left = 0
    for model, field, count in _links(sickos):
        label = f"{model._meta.label}.{field.name}"
        if not write:
            lines.append(f"{label}: {count}")
            continue
        if field.many_to_many:
            moved = 0
            for obj in model.objects.filter(**{field.name: sickos}):
                relation = getattr(obj, field.name)
                relation.add(rats)
                relation.remove(sickos)
                moved += 1
            lines.append(f"{label}: moved {moved}")
            continue
        moved = skipped = 0
        for pk in model.objects.filter(**{field.name: sickos}).values_list("pk", flat=True):
            try:
                with transaction.atomic():
                    model.objects.filter(pk=pk).update(**{field.attname: rats.pk})
                moved += 1
            except IntegrityError:
                skipped += 1
                left += 1
                lines.append(f"left in place {label} pk={pk}")
        lines.append(f"{label}: moved {moved}, left {skipped}")
    return lines, left


def _owners(sickos, rats, write):
    lines = []
    owners = list(sickos.owners.select_related("user").all()) + list(rats.owners.select_related("user").all())
    seen = set()
    for owner in owners:
        if owner.pk in seen:
            continue
        seen.add(owner.pk)
        on_sickos = sickos.owners.filter(pk=owner.pk).exists()
        if _is_rob_orr(owner):
            lines.append(f"unlink {owner.name} <{owner.email or ''}>")
            if write:
                sickos.owners.remove(owner)
                rats.owners.remove(owner)
            continue
        if on_sickos:
            lines.append(f"owner {owner.name} <{owner.email or ''}>")
            if write:
                rats.owners.add(owner)
    if write:
        sickos.owners.clear()
    return lines


def move_sickos_to_rats(confirm):
    """Move Sickos onto Rats. ``confirm`` False prints and writes nothing."""
    sickos, rats = find_clubs()
    lines = [
        f"FROM pk={sickos.pk} {sickos.full_name} / {sickos.short_name} "
        f"tab={sickos.tab_id!r} active={sickos.active} players={sickos.player_set.count()}",
        f"TO pk={rats.pk} {rats.full_name} / {rats.short_name} "
        f"tab={rats.tab_id!r} active={rats.active} players={rats.player_set.count()}",
    ]
    for name in MONEY:
        lines.append(f"{name}: sickos={getattr(sickos, name)} rats={getattr(rats, name)}")
    if not confirm:
        lines.extend(_retarget(sickos, rats, False)[0])
        lines.extend(_owners(sickos, rats, False))
        lines.append("Dry run. Pass --confirm to write. Nothing was saved.")
        return lines
    with transaction.atomic():
        link_lines, left = _retarget(sickos, rats, True)
        lines.extend(link_lines)
        lines.extend(_owners(sickos, rats, True))
        for name in MONEY:
            value = getattr(sickos, name)
            if value is not None:
                setattr(rats, name, value)
        rats.active = True
        if not (rats.tab_id or "").strip():
            rats.tab_id = "Rats #8"
        rats.save()
        sickos.active = False
        sickos.tab_id = ""
        sickos.save()
        refresh_books(rats)
        refresh_books(sickos)
    sickos.refresh_from_db()
    rats.refresh_from_db()
    lines.append(
        f"Rats players={rats.player_set.count()} contracts={rats.contract_set.count()} "
        f"active={rats.active} tab={rats.tab_id!r}"
    )
    lines.append(f"Sickos active={sickos.active} tab={sickos.tab_id!r} left={left}")
    return lines


class Command(BaseCommand):
    help = (
        "Move the Sickos club's players, contracts, money, and other club links onto Rats, "
        "then mark Sickos inactive. "
        "Arguments, in order: --confirm. "
        "Without --confirm, nothing is written. "
        "Does not read the roster workbook and does not delete the Sickos row. "
        "Rob Orr is unlinked from both clubs. His user account stays."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Write the move. Omit to print the clubs and the rows that would move.",
        )

    def handle(self, *args, **options):
        for line in move_sickos_to_rats(options["confirm"]):
            self.stdout.write(line)
