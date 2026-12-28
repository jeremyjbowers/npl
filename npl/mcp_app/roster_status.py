"""Staff MCP tools that find and fix players in the wrong roster section.

See ``npl.transactions.roster_corrections``. A fix is a preview until
dry_run is false.
"""

from __future__ import annotations

from npl import models
from npl.mcp_app import services
from npl.mcp_app.staff import staff_user
from npl.transactions import roster_corrections, service


def _caught(fn):
    try:
        return fn()
    except (
        service.TransactionError,
        roster_corrections.CorrectionError,
        models.Team.DoesNotExist,
        models.Player.DoesNotExist,
        ValueError,
    ) as exc:
        if isinstance(exc, models.Team.DoesNotExist):
            return {"error": "No club matches that abbreviation."}
        return {"error": str(exc) or exc.__class__.__name__}


def list_roster_status_problems(team=None):
    def run():
        staff_user(write=False)
        club = services.resolve_team(team) if team else None
        data = roster_corrections.find_problems(team=club)
        data["statuses"] = roster_corrections.status_choices()
        return data

    return _caught(run)


def set_roster_status(mlb_ids, status, note="", dry_run=True):
    def run():
        user = staff_user(write=not dry_run)
        ids = [mlb_ids] if isinstance(mlb_ids, (str, int)) else list(mlb_ids or [])
        ids = [str(value).strip() for value in ids if str(value).strip()]
        if not ids:
            raise ValueError("Pass at least one mlb_id.")
        results = []
        for mlb_id in ids:
            player = models.Player.objects.select_related("team").filter(mlb_id=mlb_id).first()
            if player is None:
                results.append({"mlb_id": mlb_id, "error": "No player has that mlb_id."})
                continue
            try:
                results.append(
                    roster_corrections.set_status(
                        player=player, status=status, user=user, note=note, dry_run=dry_run
                    )
                )
            except roster_corrections.CorrectionError as exc:
                results.append({"mlb_id": mlb_id, "name": player.name, "error": str(exc)})
        return {
            "dry_run": bool(dry_run),
            "status": status,
            "applied": sum(1 for row in results if row.get("applied")),
            "results": results,
        }

    return _caught(run)


def list_roster_corrections(team=None, mlb_id=None, limit=100):
    def run():
        staff_user(write=False)
        rows = models.RosterCorrection.objects.select_related("player", "team", "made_by")
        if team:
            rows = rows.filter(team=services.resolve_team(team))
        if mlb_id:
            rows = rows.filter(player__mlb_id=str(mlb_id))
        rows = rows[: max(1, min(int(limit or 100), 500))]
        return {"corrections": [roster_corrections.correction_to_dict(row) for row in rows]}

    return _caught(run)
