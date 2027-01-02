"""Staff MCP tools that read and edit any database record, like the Django admin.

Seven generic tools cover every model in the ``npl`` and ``users`` apps:
list the models, describe one, search, get, create, update, and delete.
They are for edge cases the purpose-built tools don't cover.

Guard rails:

* Every call needs a staff key; a write also needs a read-write key.
* A create, update, or delete is a preview until dry_run is false. The
  preview runs the real save or delete inside a transaction and rolls it
  back, so it shows exactly what would change, including cascades.
* Secrets (password hashes, API key hashes and secrets) are never read,
  written, filtered on, or sorted by.
* Account privileges (is_staff, is_superuser, groups, permissions) can't be
  changed here, accounts can't be created or deleted, and API keys can only
  be revoked. A leaked staff key shouldn't be able to mint more access.
* Saves run ``full_clean()``, then the model's admin ``save_model()`` and
  ``delete_model()`` when the admin registers it, so admin-side logic runs
  too (a one-off ScheduledJob gets its next_run; a Transaction edit with a
  note writes its TransactionEdit audit row). Applied writes are recorded in the admin's history and, for
  models the admin versions, in django-reversion.
* A write changes only the row. It does not post, undo, or replay any
  league move. ``caution`` on a model says where that matters.
"""

from __future__ import annotations

import datetime
import decimal
import uuid

from django.apps import apps
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.core.exceptions import FieldDoesNotExist, FieldError, ValidationError
from django.db import DataError, IntegrityError, models as dj_models, transaction
from django.db.models import ProtectedError, Q, RestrictedError
from django.db.models.deletion import Collector

from types import SimpleNamespace

from django.contrib import admin as dj_admin
from django.test import RequestFactory

from npl.mcp_app.staff import staff_user
from npl.transactions import service

APP_LABELS = ("npl", "users")
MAX_LIMIT = 200

# Never shown, written, filtered on, or sorted by.
HIDDEN_FIELDS = {
    "users.user": {"password"},
    "npl.apitoken": {"token_hash", "token_secret"},
}

# Shown, but never written here.
LOCKED_FIELDS = {
    "users.user": {"is_staff", "is_superuser", "groups", "user_permissions", "last_login"},
}

# When set, only these fields can be written.
ONLY_WRITABLE = {
    "npl.apitoken": {"active", "revoked_at"},
}

NO_CREATE = {
    "users.user": "Accounts are created on the site, not here.",
    "npl.apitoken": "API keys are created by their owner on the API keys page.",
}

NO_DELETE = {
    "users.user": "Deleting an account deletes its keys, owners, and history. Set is_active false instead.",
    "npl.apitoken": "Revoke a key instead: set revoked_at to now and active to false.",
}

_MOVES = (
    "Editing or deleting this row does not post, undo, or replay the roster move, "
    "contract, or money behind it. File or reverse a move with the filing tools."
)

CAUTION = {
    "npl.player": (
        "To move a player between roster sections, use staff_set_roster_status, which "
        "records a roster correction and shows the 40-man and 85-man counts. "
        "save() recomputes name, owned, position, options, and level."
    ),
    "npl.contract": "Club payroll and cap space are computed from contracts. The site is the source of truth; an edit here is permanent.",
    "npl.contractyear": "Club payroll and cap space are computed from these years. The site is the source of truth; an edit here is permanent.",
    "npl.clubledgerentry": "Ledger rows feed club cash and cap books directly.",
    "npl.team": "cash and cap fields feed the club books.",
    "npl.season": "is_current picks the league year the whole site shows.",
    "npl.salarycap": "These caps drive every club's cap space.",
    "npl.leaguesettings": "There is one row (pk 1). Changes apply league-wide.",
    "npl.transaction": "This is the posted ledger. " + _MOVES,
    "npl.transactionproposal": _MOVES,
    "npl.transactionasset": _MOVES,
    "npl.transactionparty": _MOVES,
    "npl.trade": _MOVES,
    "npl.tradereceipt": _MOVES,
    "npl.rostercorrection": "Corrections are replayed after a sheet reload. Deleting one stops that replay.",
    "npl.draftpick": "Rule 4 picks are reloaded from the draft sheet; a site-posted pick trade wins over it.",
    "npl.scheduledjob": "Jobs run management commands on the scheduler. Use staff tools to queue one.",
    "users.user": "Privileges can't be changed here. Set is_active false to lock an account.",
    "npl.apitoken": "Only revoking is allowed: set revoked_at and active false.",
}


class RecordError(Exception):
    pass


# --- models and fields -------------------------------------------------------


def _label(model):
    return model._meta.label_lower


def _models():
    out = []
    for app_label in APP_LABELS:
        out.extend(apps.get_app_config(app_label).get_models())
    return sorted(out, key=_label)


def resolve_model(name):
    text = str(name or "").strip().lower()
    if not text:
        raise RecordError("Pass model, such as Player or npl.player. staff_list_models lists them.")
    matches = [
        m for m in _models()
        if text in (_label(m), m._meta.model_name, m._meta.verbose_name.lower())
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        names = ", ".join(_label(m) for m in matches)
        raise RecordError(f"{name} matches more than one model: {names}. Pass app.model.")
    raise RecordError(f"No model matches {name}. staff_list_models lists them.")


def _hidden(model):
    return HIDDEN_FIELDS.get(_label(model), set())


def _fields(model):
    """Concrete fields and many-to-many fields, minus secrets, in model order."""
    hidden = _hidden(model)
    meta = model._meta
    return [
        f for f in list(meta.concrete_fields) + list(meta.many_to_many)
        if f.name not in hidden
    ]


def _write_refusal(model, field):
    label = _label(model)
    if field.name in _hidden(model):
        return "it is a secret"
    if field.primary_key:
        return "it is the primary key"
    if not field.editable or getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False):
        return "it is set automatically"
    if field.name in LOCKED_FIELDS.get(label, set()):
        return "account privileges can't be changed over MCP"
    only = ONLY_WRITABLE.get(label)
    if only is not None and field.name not in only:
        return "only " + ", ".join(sorted(only)) + " can be changed on this model"
    return None


def _field_type(field):
    if field.many_to_many:
        return "many_to_many"
    if field.is_relation:
        return "foreign_key" if field.many_to_one else "one_to_one"
    return field.get_internal_type()


def _describe_field(model, field):
    row = {
        "name": field.name,
        "type": _field_type(field),
        "null": bool(getattr(field, "null", False)),
        "blank": bool(getattr(field, "blank", False)),
        "writable": _write_refusal(model, field) is None,
    }
    if not row["writable"]:
        row["why_not_writable"] = _write_refusal(model, field)
    if field.is_relation and field.related_model is not None:
        row["related_model"] = _label(field.related_model)
        if not field.many_to_many:
            row["key"] = field.target_field.name
    if getattr(field, "choices", None):
        row["choices"] = [c[0] for c in field.flatchoices]
    if getattr(field, "max_length", None):
        row["max_length"] = field.max_length
    if field.has_default() and not callable(field.default):
        row["default"] = _plain(field.default)
    if getattr(field, "unique", False) and not field.primary_key:
        row["unique"] = True
    if field.help_text:
        row["help"] = str(field.help_text)
    return row


# --- values ------------------------------------------------------------------


def _plain(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return str(value)


def _text(obj):
    try:
        return str(obj)
    except Exception:  # some __unicode__ methods assume related rows exist
        return f"{obj.__class__.__name__} {obj.pk}"


def record(obj, only=None):
    model = obj.__class__
    data = {}
    for field in _fields(model):
        if only and field.name not in only:
            continue
        if field.many_to_many:
            data[field.name] = sorted(v.pk for v in getattr(obj, field.name).all()) if obj.pk else []
        elif field.is_relation:
            data[field.name] = getattr(obj, field.attname)
        else:
            data[field.name] = _plain(field.value_from_object(obj))
    return {"model": _label(model), "pk": _plain(obj.pk), "str": _text(obj), "fields": data}


def _field_for_key(model, key):
    try:
        field = model._meta.get_field(key)
    except FieldDoesNotExist:
        field = next(
            (f for f in model._meta.concrete_fields if f.attname == key),
            None,
        )
    if field is None or not (field.concrete or field.many_to_many):
        raise RecordError(f"{_label(model)} has no field {key}.")
    return field


def _related(field, value):
    if value in (None, ""):
        return None
    target = field.target_field.attname if hasattr(field, "target_field") else "pk"
    related = field.related_model
    try:
        return related._default_manager.get(**{target: value})
    except related.DoesNotExist:
        raise RecordError(f"No {_label(related)} has {target} {value}.")
    except (ValueError, TypeError, ValidationError):
        raise RecordError(f"{value!r} is not a valid {_label(related)} key.")


def _apply(obj, values):
    """Set values on obj. Returns (touched field names, many-to-many to set after save)."""
    if not isinstance(values, dict) or not values:
        raise RecordError("Pass values as an object of field name to new value.")
    model = obj.__class__
    touched, m2m = [], {}
    for key, value in values.items():
        field = _field_for_key(model, key)
        why = _write_refusal(model, field)
        if why:
            raise RecordError(f"{field.name} can't be written: {why}.")
        if field.many_to_many:
            ids = value if isinstance(value, (list, tuple)) else [value]
            m2m[field] = [_related(field, v) for v in ids if v not in (None, "")]
        elif field.is_relation:
            setattr(obj, field.name, _related(field, value))
        else:
            if value is None and not field.null:
                raise RecordError(f"{field.name} can't be null.")
            try:
                parsed = value if value is None else field.to_python(value)
            except ValidationError as exc:
                raise RecordError(f"{field.name}: " + " ".join(exc.messages))
            setattr(obj, field.attname, parsed)
        touched.append(field.name)
    return touched, m2m


def _validate(obj, touched):
    names = [f.name for f in obj.__class__._meta.fields]
    exclude = [n for n in names if n not in touched]
    try:
        obj.full_clean(exclude=exclude)
    except ValidationError as exc:
        raise RecordError(_validation_text(exc))


def _validation_text(exc):
    if hasattr(exc, "message_dict"):
        return "; ".join(f"{k}: {' '.join(v)}" for k, v in exc.message_dict.items())
    return " ".join(exc.messages)


def _get(model, pk):
    if pk in (None, ""):
        raise RecordError("Pass pk.")
    try:
        return model._default_manager.get(pk=pk)
    except model.DoesNotExist:
        raise RecordError(f"No {_label(model)} has pk {pk}.")
    except (ValueError, TypeError, ValidationError):
        raise RecordError(f"{pk!r} is not a valid pk for {_label(model)}.")


# --- lookups ---------------------------------------------------------------


def _check_path(model, path):
    """Refuse a filter or sort path that names a missing or secret field."""
    current = model
    for part in path.split("__"):
        if current is None:
            return  # past the last field, the rest are lookups (in, gte, year...)
        if part in _hidden(current):
            raise RecordError(f"{path} uses a secret field.")
        try:
            field = current._meta.get_field(part)
        except FieldDoesNotExist:
            if current is model:
                raise RecordError(f"{_label(model)} has no field {part}.")
            return  # a lookup on a related model's key, such as team__in
        current = field.related_model if field.is_relation else None


# --- the tools ---------------------------------------------------------------


def _caught(fn):
    try:
        return fn()
    except (RecordError, service.TransactionError) as exc:
        return {"error": str(exc)}
    except ValidationError as exc:
        return {"error": _validation_text(exc)}
    except (ProtectedError, RestrictedError) as exc:
        blockers = sorted({_label(o.__class__) for o in exc.args[1]}) if len(exc.args) > 1 else []
        return {"error": "Other records still point at this one: " + ", ".join(blockers) + "."}
    except (IntegrityError, DataError) as exc:
        return {"error": f"The database refused it: {exc}".strip()}


def list_models():
    def run():
        staff_user(write=False)
        rows = []
        for model in _models():
            label = _label(model)
            rows.append({
                "model": label,
                "name": model._meta.verbose_name,
                "count": model._default_manager.count(),
                "can_create": label not in NO_CREATE,
                "can_delete": label not in NO_DELETE,
                "caution": CAUTION.get(label),
            })
        return {"models": rows}

    return _caught(run)


def describe_model(model):
    def run():
        staff_user(write=False)
        m = resolve_model(model)
        label = _label(m)
        return {
            "model": label,
            "name": m._meta.verbose_name,
            "pk": m._meta.pk.name,
            "ordering": list(m._meta.ordering or []),
            "count": m._default_manager.count(),
            "can_create": label not in NO_CREATE,
            "can_delete": label not in NO_DELETE,
            "caution": CAUTION.get(label),
            "fields": [_describe_field(m, f) for f in _fields(m)],
        }

    return _caught(run)


def search_objects(model, filters=None, q=None, order_by=None, fields=None, limit=50, offset=0):
    def run():
        staff_user(write=False)
        m = resolve_model(model)
        qs = m._default_manager.all()
        if filters:
            if not isinstance(filters, dict):
                raise RecordError("filters is an object of Django lookups, such as {\"team__abbreviation\": \"DUR\"}.")
            for path in filters:
                _check_path(m, path)
            try:
                qs = qs.filter(**filters)
            except (FieldError, ValueError, TypeError, ValidationError) as exc:
                raise RecordError(f"Bad filter: {exc}")
        if q:
            text_fields = [
                f.name for f in _fields(m)
                if isinstance(f, (dj_models.CharField, dj_models.TextField))
                and not f.choices
            ]
            if not text_fields:
                raise RecordError(f"{_label(m)} has no text fields to search. Use filters.")
            cond = Q()
            for name in text_fields:
                cond |= Q(**{f"{name}__icontains": q})
            qs = qs.filter(cond)
        if order_by:
            keys = [order_by] if isinstance(order_by, str) else list(order_by)
            for key in keys:
                _check_path(m, key.lstrip("-"))
            try:
                qs = qs.order_by(*keys)
            except FieldError as exc:
                raise RecordError(f"Bad order_by: {exc}")
        elif not qs.ordered:
            qs = qs.order_by("pk")
        only = None
        if fields:
            only = set([fields] if isinstance(fields, str) else fields)
            for name in only:
                _check_path(m, name)
        size = max(1, min(int(limit or 50), MAX_LIMIT))
        start = max(0, int(offset or 0))
        total = qs.count()
        page = list(qs[start:start + size])
        out = {
            "model": _label(m),
            "total": total,
            "offset": start,
            "results": [record(o, only=only) for o in page],
        }
        if start + size < total:
            out["next_offset"] = start + size
        return out

    return _caught(run)


def get_object(model, pk):
    def run():
        staff_user(write=False)
        m = resolve_model(model)
        obj = _get(m, pk)
        out = record(obj)
        labels = {}
        for field in _fields(m):
            if field.is_relation and not field.many_to_many and getattr(obj, field.attname) is not None:
                labels[field.name] = _text(getattr(obj, field.name))
        out["related"] = labels
        out["caution"] = CAUTION.get(_label(m))
        return out

    return _caught(run)


def _model_admin(model):
    return dj_admin.site._registry.get(model)


def _admin_request(user, note):
    request = RequestFactory().post("/mcp")
    request.user = user
    request.director_note = note
    return request


def _save(user, obj, touched, note, change):
    """Save like the admin does: its save_model() runs when the model has one."""
    model_admin = _model_admin(obj.__class__)
    if model_admin is None:
        obj.save()
        return
    form = SimpleNamespace(
        changed_data=list(touched),
        cleaned_data={**{name: getattr(obj, name, None) for name in touched}, "director_note": note},
        instance=obj,
    )
    model_admin.save_model(_admin_request(user, note), obj, form, change)


def _delete(user, obj, note):
    model_admin = _model_admin(obj.__class__)
    if model_admin is None:
        obj.delete()
    else:
        model_admin.delete_model(_admin_request(user, note), obj)


def _log(user, obj, flag, message):
    LogEntry.objects.log_actions(
        user_id=user.pk,
        queryset=[obj],
        action_flag=flag,
        change_message=message,
        single_object=True,
    )


def _write(user, dry_run, comment, fn):
    """Run fn inside a transaction (and a reversion revision). Roll back a preview."""
    import reversion

    with transaction.atomic():
        if dry_run:
            result = fn()
            transaction.set_rollback(True)
            return result
        with reversion.create_revision():
            reversion.set_user(user)
            reversion.set_comment(comment)
            return fn()


# Edits to these can move a club's payroll or cap space. Their results say
# how, so a fix can be checked against the audit before it is saved.
MONEY_MODELS = {
    "npl.contractyear",
    "npl.contract",
    "npl.clubledgerentry",
    "npl.player",
    "npl.salarycap",
}


def _cap_snapshot():
    from npl import models as npl_models
    from npl.payroll import club_books

    return {
        team.pk: (team, club_books(team)["cap_space"])
        for team in npl_models.Team.objects.filter(active=True)
    }


def _books_changes(label, fn):
    """Run fn; for a money model, add each club's cap space before and after."""
    if label not in MONEY_MODELS:
        return fn()
    before = _cap_snapshot()
    result = fn()
    after = _cap_snapshot()
    changes = []
    for pk, (team, old) in before.items():
        new = after.get(pk, (team, None))[1]
        if old != new:
            changes.append(
                {
                    "team": team.abbreviation or team.short_name,
                    "cap_space_before": old,
                    "cap_space_after": new,
                    "change": None if old is None or new is None else new - old,
                }
            )
    result["cap_space_changes"] = changes
    return result


def _preview_note(result, dry_run):
    result["dry_run"] = dry_run
    if dry_run:
        result["next_step"] = "Nothing was saved. Show this to the person, then call again with dry_run false."
    return result


def create_object(model, values, dry_run=True, note=""):
    def run():
        user = staff_user(write=not dry_run)
        m = resolve_model(model)
        label = _label(m)
        if label in NO_CREATE:
            raise RecordError(NO_CREATE[label])

        def do():
            obj = m()
            touched, m2m = _apply(obj, values)
            try:
                obj.full_clean()
            except ValidationError as exc:
                raise RecordError(_validation_text(exc))
            _save(user, obj, touched, note, change=False)
            obj.refresh_from_db()
            for field, objs in m2m.items():
                getattr(obj, field.name).set(objs)
            if not dry_run:
                _log(user, obj, ADDITION, _message("Created", touched, note))
            return {"created": record(obj), "caution": CAUTION.get(label)}

        return _preview_note(
            _write(user, dry_run, _message("Created", list(values or {}), note), lambda: _books_changes(label, do)),
            dry_run,
        )

    return _caught(run)


def _message(verb, names, note):
    text = f"{verb} over MCP"
    if names:
        text += ": " + ", ".join(names)
    if note:
        text += f". {note}"
    return text


def update_object(model, pk, values, dry_run=True, note=""):
    def run():
        user = staff_user(write=not dry_run)
        m = resolve_model(model)
        label = _label(m)

        def do():
            obj = _get(m, pk)
            before = record(obj)["fields"]
            touched, m2m = _apply(obj, values)
            _validate(obj, touched)
            _save(user, obj, touched, note, change=True)
            for field, objs in m2m.items():
                getattr(obj, field.name).set(objs)
            obj.refresh_from_db()
            after = record(obj)
            changes = {
                name: {"before": before.get(name), "after": after["fields"].get(name)}
                for name in after["fields"]
                if before.get(name) != after["fields"].get(name)
            }
            if not dry_run:
                _log(user, obj, CHANGE, _message("Changed", touched, note))
            return {
                "model": label,
                "pk": after["pk"],
                "str": after["str"],
                "changes": changes,
                "caution": CAUTION.get(label),
            }

        return _preview_note(
            _write(user, dry_run, _message("Changed", list(values or {}), note), lambda: _books_changes(label, do)),
            dry_run,
        )

    return _caught(run)


def _cleared_links(obj):
    """Rows that survive the delete but lose their link to it (SET_NULL and kin)."""
    collector = Collector(using=obj._state.db or "default")
    collector.collect([obj])
    out = {}
    for (field, _value), batches in collector.field_updates.items():
        n = 0
        for batch in batches:
            n += batch.count() if hasattr(batch, "count") and not isinstance(batch, (list, tuple)) else len(batch)
        if n:
            key = f"{_label(field.model)}.{field.name}"
            out[key] = out.get(key, 0) + n
    return out


def _delete_counted(user, obj, note):
    """Delete through the admin and return Django's (total, per-model) counts."""
    counts = {}
    original = obj.delete

    def counting_delete(*args, **kwargs):
        result = original(*args, **kwargs)
        counts["result"] = result
        return result

    obj.delete = counting_delete
    try:
        _delete(user, obj, note)
    finally:
        obj.delete = original
    return counts.get("result", (0, {}))


def delete_object(model, pk, dry_run=True, note=""):
    def run():
        user = staff_user(write=not dry_run)
        m = resolve_model(model)
        label = _label(m)
        if label in NO_DELETE:
            raise RecordError(NO_DELETE[label])

        def do():
            obj = _get(m, pk)
            gone = record(obj)
            if not dry_run:
                # Log first: the entry keeps the object's id and text after it's gone.
                _log(user, obj, DELETION, _message("Deleted", [], note))
            cleared = _cleared_links(obj)
            total, by_model = _delete_counted(user, obj, note)
            return {
                "deleted": gone,
                "rows_deleted": total,
                "by_model": {k.lower(): v for k, v in by_model.items() if v},
                "links_cleared": cleared,
                "caution": CAUTION.get(label),
            }

        return _preview_note(
            _write(user, dry_run, _message("Deleted", [], note), lambda: _books_changes(label, do)),
            dry_run,
        )

    return _caught(run)
