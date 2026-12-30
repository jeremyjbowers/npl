"""League-office fixes to a player's roster section.

In the offseason every player is on the 40-man or in the minors: assigned
outright, non-roster, Double-A, or Single-A. Options end with the season,
and every injured list ends with it too. A player the site still shows on
option, on any IL (7-day, 56-day, or end-of-season), in Triple-A with no assignment, or in two
sections at once is in between. ``find_problems`` lists those players and
``set_status`` moves one into a named section.

A correction is not a transaction. Nothing posts to the ledger, no option
year is spent, and no waiver opens. Each one is stored as a
``RosterCorrection`` so a sheet reload does not undo it: the replay in
``npl.transactions.moves`` applies corrections in time order with the posted
filings.
"""

from __future__ import annotations

from django.db import transaction

from npl import models
from npl.transactions.impact import counts_on_forty, counts_on_reserve

# The roster sections a correction may write. Restricted, foreign, and
# retired have their own filings and stints, so they are left alone.
MANAGED_FLAGS = (
    "roster_40man",
    "roster_30man",
    "roster_7dayIL",
    "roster_56dayIL",
    "roster_eosIL",
    "roster_tripleA",
    "roster_tripleA_option",
    "roster_outrighted",
    "roster_nonroster",
    "roster_doubleA",
    "roster_singleA",
)

PROTECTED_FLAGS = ("roster_restricted", "roster_foreign", "roster_retired")

# Each section uses the flags the site's own filings write (see
# ``npl.transactions.assignments``).
STATUSES = {
    "mlb": {
        "label": "40-man roster",
        "flags": {"roster_40man": True},
        "roster_status": "MLB",
    },
    "option": {
        "label": "40-man roster, Triple-A on option",
        "flags": {"roster_40man": True, "roster_tripleA": True, "roster_tripleA_option": True},
        "roster_status": "MINORS",
    },
    "il_7": {
        "label": "40-man roster, 7-day IL",
        "flags": {"roster_40man": True, "roster_7dayIL": True},
        "roster_status": "MLB",
    },
    "il_56": {
        "label": "40-man roster, 56-day IL",
        "flags": {"roster_40man": True, "roster_56dayIL": True},
        "roster_status": "MLB",
    },
    "il_eos": {
        "label": "End-of-season IL",
        "flags": {"roster_eosIL": True},
        "roster_status": "",
    },
    "outrighted": {
        "label": "Triple-A, assigned outright",
        "flags": {"roster_outrighted": True},
        "roster_status": "MINORS",
    },
    "nonroster": {
        "label": "Triple-A, non-roster",
        "flags": {"roster_nonroster": True},
        "roster_status": "MINORS",
    },
    "double_a": {
        "label": "Double-A",
        "flags": {"roster_doubleA": True},
        "roster_status": "MINORS",
    },
    "single_a": {
        "label": "Single-A",
        "flags": {"roster_singleA": True},
        "roster_status": "MINORS",
    },
}

SECTION_FLAGS = MANAGED_FLAGS[2:] + PROTECTED_FLAGS
MINOR_SECTIONS = ("roster_outrighted", "roster_nonroster", "roster_doubleA", "roster_singleA")


class CorrectionError(Exception):
    pass


def status_choices():
    return [{"status": code, "label": spec["label"]} for code, spec in STATUSES.items()]


def flags_of(player):
    return {name: bool(getattr(player, name)) for name in MANAGED_FLAGS}


def target_flags(player, status):
    """The managed flags he would have in that section."""
    spec = STATUSES[status]
    flags = {name: False for name in MANAGED_FLAGS}
    flags.update(spec["flags"])
    # The active 30-man is set by the club. A correction onto the 40-man
    # keeps it; any other section takes him off it.
    if status == "mlb":
        flags["roster_30man"] = bool(player.roster_30man)
    return flags


def describe(player):
    """Short label for where the site shows him now."""
    flags = flags_of(player)
    for code in STATUSES:
        if flags == target_flags(player, code):
            return code
    on = [name.replace("roster_", "") for name in SECTION_FLAGS if getattr(player, name)]
    if player.roster_40man:
        on.insert(0, "40man")
    return "+".join(on) or "none"


def _problem(player, phase):
    """(problem, suggested status or None) for a player in between, else None."""
    if any(getattr(player, name) for name in PROTECTED_FLAGS):
        return None
    minors = [name for name in MINOR_SECTIONS if getattr(player, name)]
    il = [name for name in ("roster_7dayIL", "roster_56dayIL", "roster_eosIL") if getattr(player, name)]
    if len(minors) > 1 or (player.roster_40man and minors):
        return "He is in more than one section.", None
    if player.roster_tripleA_option and not player.roster_40man:
        return "He is on option but not on the 40-man.", None
    if player.roster_tripleA and not (player.roster_40man or minors):
        return "He is in Triple-A with no assignment: not on option, outrighted, or non-roster.", None
    offseason = phase == models.Season.OFFSEASON
    if offseason and player.roster_tripleA_option:
        return "He is on option in the offseason. Options end with the season.", "mlb"
    if offseason and (player.roster_7dayIL or player.roster_56dayIL):
        return (
            "He is on the 7-day or 56-day IL in the offseason. Those lists end with the "
            "season, so he goes back to the 40-man.",
            "mlb",
        )
    if offseason and player.roster_eosIL:
        return (
            "He is on the end-of-season IL in the offseason. Rule 8.2.1 takes him off it "
            "after the season, onto the 40-man unless his club outrights or releases him.",
            "mlb",
        )
    if not (player.roster_40man or minors or il or player.roster_tripleA):
        return "He has no roster section.", None
    return None


def find_problems(team=None, phase=None):
    """Owned players in between, with the section a fix would likely use."""
    phase = phase or models.Season.league_phase()
    players = models.Player.objects.filter(team__isnull=False).select_related("team")
    if team is not None:
        players = players.filter(team=team)
    rows = []
    for player in players.order_by("team__short_name", "last_name", "first_name"):
        found = _problem(player, phase)
        if found is None:
            continue
        problem, suggestion = found
        rows.append(
            {
                "mlb_id": player.mlb_id,
                "name": player.name,
                "team": player.team.abbreviation or player.team.short_name,
                "team_short_name": player.team.short_name,
                "now": describe(player),
                "problem": problem,
                "suggested_status": suggestion,
                "mls_time": player.mls_time,
                "options": player.options,
            }
        )
    return {"phase": phase, "count": len(rows), "players": rows}


def _apply_flags(player, status, flags):
    for name, value in flags.items():
        setattr(player, name, value)
    player.roster_status = STATUSES[status]["roster_status"]


def _club_counts(team, swap=None):
    """40-man and 85-man counts. swap is (player, flags) to count as changed."""
    members = list(models.Player.objects.filter(team=team))
    forty = reserve = 0
    for member in members:
        if swap is not None and member.pk == swap[0].pk:
            member = swap[0]
        forty += 1 if counts_on_forty(member) else 0
        reserve += 1 if counts_on_reserve(member) else 0
    return {"forty_man": forty, "reserve": reserve}


def set_status(*, player, status, user=None, note="", dry_run=True):
    """Move one owned player into a named section.

    Returns a preview when dry_run is true. Otherwise saves the player and
    a ``RosterCorrection`` and returns the same shape with applied true.
    """
    status = (status or "").strip().lower()
    if status not in STATUSES:
        raise CorrectionError(
            "Unknown status. Use one of: " + ", ".join(STATUSES) + "."
        )
    if player.team_id is None:
        raise CorrectionError(f"{player.name} is not on a club.")
    blocked = [name.replace("roster_", "") for name in PROTECTED_FLAGS if getattr(player, name)]
    if blocked:
        raise CorrectionError(
            f"{player.name} is on the {', '.join(blocked)} list. File that move instead."
        )
    before = flags_of(player)
    after = target_flags(player, status)
    changed = {name: after[name] for name in MANAGED_FLAGS if before[name] != after[name]}
    counts_before = _club_counts(player.team)
    preview_player = models.Player.objects.get(pk=player.pk)
    _apply_flags(preview_player, status, after)
    counts_after = _club_counts(player.team, swap=(preview_player, after))
    result = {
        "mlb_id": player.mlb_id,
        "name": player.name,
        "team": player.team.abbreviation or player.team.short_name,
        "team_short_name": player.team.short_name,
        "from": describe(player),
        "to": status,
        "to_label": STATUSES[status]["label"],
        "changed_flags": changed,
        "club_counts_before": counts_before,
        "club_counts_after": counts_after,
        "dry_run": bool(dry_run),
        "applied": False,
    }
    if not changed:
        result["note"] = "He is already there. Nothing to change."
        return result
    if dry_run:
        return result
    with transaction.atomic():
        _apply_flags(player, status, after)
        player.save()
        correction = models.RosterCorrection.objects.create(
            player=player,
            team=player.team,
            status=status,
            flags_before=before,
            flags_after=after,
            note=note or "",
            made_by=user if getattr(user, "is_authenticated", False) else None,
        )
    result["applied"] = True
    result["correction_id"] = correction.pk
    return result


def reapply(correction):
    """Put the correction back after a sheet reload. True when it changed him."""
    player = correction.player
    player.refresh_from_db()
    if player.team_id != correction.team_id:
        return False
    if any(getattr(player, name) for name in PROTECTED_FLAGS):
        return False
    after = {name: bool(correction.flags_after.get(name, False)) for name in MANAGED_FLAGS}
    if flags_of(player) == after:
        return False
    _apply_flags(player, correction.status, after)
    player.save()
    return True


def correction_to_dict(correction):
    return {
        "id": correction.pk,
        "mlb_id": correction.player.mlb_id,
        "name": correction.player.name,
        "team": correction.team.abbreviation or correction.team.short_name,
        "status": correction.status,
        "flags_before": correction.flags_before,
        "flags_after": correction.flags_after,
        "note": correction.note,
        "made_by": correction.made_by.email if correction.made_by_id else None,
        "created": correction.created.isoformat() if correction.created else None,
    }
