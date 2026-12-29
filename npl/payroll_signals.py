"""Recalculate club books whenever something they are worked out from changes.

Payroll, contract salary, carried salary, and cap space (``npl.payroll``)
come from contract years, contracts, payroll ledger lines, where each
player is rostered, and the ``SalaryCap`` table. A save or delete of any of
those recalculates the clubs it touches, so the stored figures never wait
on a command. Bulk loads run inside ``payroll.deferred_refresh`` and
recalculate every club once at the end. Queryset ``update`` and
``bulk_create`` send no signals: code that uses them calls
``refresh_books`` itself.
"""

from django.db.models.signals import post_delete, post_init, post_save
from django.dispatch import receiver

from npl import models, payroll

PLAYER_FIELDS = (
    "team_id",
    "roster_40man",
    "roster_tripleA",
    "roster_doubleA",
    "roster_singleA",
    "roster_nonroster",
)


def _refresh(team_id, year=None):
    if not team_id or payroll.refresh_is_deferred():
        return
    team = models.Team.objects.filter(pk=team_id).first()
    if team is not None:
        payroll.refresh_books(team, year)


@receiver(post_save, sender=models.SalaryCap)
@receiver(post_delete, sender=models.SalaryCap)
def salary_cap_changed(sender, instance, **kwargs):
    if payroll.refresh_is_deferred():
        return
    payroll.refresh_all(instance.season)


@receiver(post_save, sender=models.ContractYear)
@receiver(post_delete, sender=models.ContractYear)
def contract_year_changed(sender, instance, **kwargs):
    contract = instance.contract
    if contract is not None:
        _refresh(contract.team_id, instance.year)


@receiver(post_save, sender=models.Contract)
@receiver(post_delete, sender=models.Contract)
def contract_changed(sender, instance, **kwargs):
    _refresh(instance.team_id)


@receiver(post_save, sender=models.ClubLedgerEntry)
@receiver(post_delete, sender=models.ClubLedgerEntry)
def ledger_changed(sender, instance, **kwargs):
    if instance.book == models.ClubLedgerEntry.PAYROLL:
        _refresh(instance.team_id, instance.year)


_MISSING = object()


def _player_snapshot(player):
    # Read only loaded values. Touching a deferred field here would load it,
    # which builds the player again and recurses.
    return tuple(player.__dict__.get(name, _MISSING) for name in PLAYER_FIELDS)


@receiver(post_init, sender=models.Player)
def remember_player(sender, instance, **kwargs):
    instance._books_snapshot = _player_snapshot(instance)


@receiver(post_save, sender=models.Player)
def player_changed(sender, instance, created, update_fields=None, **kwargs):
    before = getattr(instance, "_books_snapshot", None)
    after = _player_snapshot(instance)
    instance._books_snapshot = after
    if update_fields is not None:
        names = {"team" if name == "team_id" else name for name in update_fields}
        if not names & {"team" if name == "team_id" else name for name in PLAYER_FIELDS}:
            return
    if not created and before == after and _MISSING not in after:
        return
    old_team = before[0] if before and before[0] is not _MISSING else None
    for team_id in {old_team, instance.__dict__.get("team_id")}:
        _refresh(team_id)
