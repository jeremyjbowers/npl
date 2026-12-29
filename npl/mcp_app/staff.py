"""League-office tools on the MCP server.

Every staff tool is gated per call: the key's user must be staff, and a
write also needs a read-write key. Tool names start with ``staff_``.
"""

from __future__ import annotations

from npl import models
from npl.mcp_app.context import get_current_token
from npl.payroll import club_books
from npl.transactions import service
from npl.transactions.amnesty import contract_lines
from npl.transactions.pending import _current_salary


def staff_user(write=True):
    """The key's user when it is staff. A write also needs a read-write key."""
    token = get_current_token()
    if token is None or not token.user_id:
        raise service.TransactionError("MCP call is not authenticated.")
    user = token.user
    if not getattr(user, "is_staff", False):
        raise service.TransactionError("Only league staff can use this tool.")
    if write and not token.allows_write:
        raise service.TransactionError(
            "This API key is read-only. A staff filing needs a read-write key."
        )
    return user


def _caught(fn):
    try:
        return fn()
    except (
        service.TransactionError,
        KeyError,
        ValueError,
        models.Team.DoesNotExist,
        models.Player.DoesNotExist,
    ) as exc:
        return {"error": str(exc)}


def _player(mlb_id):
    player = models.Player.objects.filter(mlb_id=str(mlb_id).strip()).select_related("team").first()
    if player is None:
        raise service.TransactionError(f"No player has mlb_id {mlb_id}.")
    return player


def _club(player, team):
    if team in (None, ""):
        if player.team_id is None:
            raise service.TransactionError(f"{player.name} is not on a club. Pass team.")
        return player.team
    club = service._resolve_team(team)
    if club is None:
        raise service.TransactionError(f"No club matches {team}.")
    return club


def _cap_space(team):
    return club_books(team)["cap_space"]


def amnesty_player(player, team=None, notes="", dry_run=True):
    """Preview, or file and post, a contract amnesty for a club's new owner."""

    def run():
        user = staff_user(write=not dry_run)
        who = _player(player)
        club = _club(who, team)
        if who.team_id != club.id:
            raise service.TransactionError(f"{who.name} is not on {club.short_name}.")
        voided = contract_lines(who, club)
        salary = _current_salary(who, club)
        before = _cap_space(club)
        preview = {
            "dry_run": dry_run,
            "player": {"mlb_id": who.mlb_id, "name": who.name},
            "team": club.abbreviation,
            "team_name": club.short_name,
            "league_year": models.LeagueSettings.year(),
            "contract_voided": voided,
            "league_year_salary_cleared": salary,
            "cap_space_before": before,
            "cap_space_after": None if before is None else before + salary,
            "effect": (
                f"{who.name} leaves {club.short_name} as a free agent. His contract "
                f"years from {models.LeagueSettings.year()} on are deleted; seasons already "
                "played stay. No termination pay, buyout, or cash charge."
            ),
        }
        if dry_run:
            preview["next_step"] = "Call again with dry_run false to file and post it."
            return preview
        text = "Contract amnesty for a new owner."
        if voided:
            text += " Voided: " + ", ".join(voided) + "."
        if notes:
            text += f" {notes}"
        proposal = service.create_proposal(
            user=user,
            team=club,
            code="contract_amnesty",
            assets=[{"asset_type": "player", "player": who}],
            notes=text,
            source=models.TransactionProposal.API,
        )
        service.execute_proposal(user, proposal)
        proposal.refresh_from_db()
        club.refresh_from_db()
        preview["proposal"] = service.proposal_to_dict(proposal)
        preview["cap_space_after"] = _cap_space(club)
        return preview

    return _caught(run)


def audit_club(team=None, year=None):
    """The staff audit for one club, or every club's warnings when team is omitted."""
    from npl import payroll, staff_audit
    from npl.mcp_app import services

    def run():
        staff_user(write=False)
        if not team:
            return staff_audit.audit_league(year)
        club = services.resolve_team(team)
        payroll.refresh_books(club, year)
        return staff_audit.audit_club(club, year)

    return _caught(run)
