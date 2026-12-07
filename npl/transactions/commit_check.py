"""Whether a committed purchase is on the player and the cap.

Approving a purchase puts the player on the club's 40-man and lowers cap
space by his league-year salary. ``reload_sheets`` loads the roster sheet,
which does not know about that purchase, and then puts the purchase back.
This module only reads. It does not apply the purchase again.
"""

import datetime
from dataclasses import dataclass, field

from django.conf import settings

from npl import models
from npl.transactions.catalog import KINDS, normalize_sheet_type
from npl.transactions.pending import _current_salary
from npl.transactions.players import PlayerIndex, _token_key
from npl.transactions.purchases import MINOR_ASSIGNMENT

# The sheet tab for a league year opens the previous October. The 2026 tab
# includes October 2025, so a purchase dated in December 2026 is on the 2027 log.
LOG_OPENS = (10, 1)

# A later row of one of these kinds replaces the purchase. An option or an
# injured-list placement does not: he is still supposed to be on the 40-man.
LEFT_THE_CLUB = {
    "release",
    "non_tender",
    "retirement",
    "death",
    "contract_amnesty",
    "trade",
    "waiver_claimed",
    "waiver_cleared_outright",
    "foreign_place",
}

MINOR_LABELS = {
    "roster_tripleA": "Triple-A",
    "roster_tripleA_option": "a Triple-A option",
    "roster_doubleA": "Double-A",
    "roster_singleA": "Single-A",
    "roster_nonroster": "the non-roster list",
    "roster_outrighted": "an outright assignment",
    "roster_foreign": "the foreign list",
}


@dataclass
class Finding:
    transaction_id: int
    proposal_id: int | None
    player_name: str
    club_name: str
    kind_label: str
    when: datetime.date | None
    problems: list[str] = field(default_factory=list)

    def line(self):
        when = self.when.isoformat() if self.when else "no date"
        return (
            f"{self.player_name} — {self.kind_label} — {self.club_name} — {when} — "
            + " ".join(self.problems)
        )


@dataclass
class Report:
    year: int
    start: datetime.date
    end: datetime.date
    rows: int
    purchases: int
    followed: int
    findings: list[Finding]


def log_bounds(year):
    """First and last date of that league year's transaction log."""
    year = int(year)
    return datetime.date(year - 1, LOG_OPENS[0], LOG_OPENS[1]), datetime.date(year, 12, 31)


def row_code(row):
    if row.transaction_type_id and row.transaction_type and row.transaction_type.code:
        return row.transaction_type.code
    return normalize_sheet_type(row.raw_transaction_type)


def check_log(year=None):
    """Committed purchases in the league-year log whose roster or cap effect is off."""
    year = int(settings.LEAGUE_YEAR if year is None else year)
    start, end = log_bounds(year)
    rows = list(
        models.Transaction.objects.filter(date__gte=start, date__lte=end)
        .select_related(
            "player",
            "team",
            "acquiring_team",
            "transaction_type",
            "proposal",
            "proposal__originating_team",
        )
        .order_by("date", "id")
    )
    index = PlayerIndex(
        models.Player.objects.all().only("mlb_id", "name", "first_name", "last_name", "raw_name")
    )
    purchases = [row for row in rows if row_code(row) == "purchase_contract"]
    findings = []
    followed = 0
    for row in purchases:
        status, finding = _purchase_finding(row, rows, index)
        if status == "followed":
            followed += 1
        elif finding is not None:
            findings.append(finding)
    return Report(year, start, end, len(rows), len(purchases), followed, findings)


def _purchase_finding(row, rows, index):
    player, player_problem = _player(row, index)
    if player is not None and _moved_on(row, rows, player):
        return "followed", None
    club = _club(row)
    problems = []
    if player_problem:
        problems.append(player_problem)
    if club is None:
        problems.append("The club is not on file.")
    elif player is not None:
        problems.extend(_roster_problems(player, club))
        problems.extend(_cap_problems(player, club))
    if not problems:
        return "ok", None
    kind = KINDS.get("purchase_contract")
    label = row.transaction_type.transaction_type if row.transaction_type_id and row.transaction_type else ""
    if not label and kind:
        label = kind["label"]
    finding = Finding(
        transaction_id=row.id,
        proposal_id=row.proposal_id,
        player_name=_player_name(row, player),
        club_name=club.short_name if club is not None and club.short_name else "no club",
        kind_label=label or "Contract: Purchased",
        when=row.date,
        problems=problems,
    )
    return "finding", finding


def _player(row, index):
    if row.player_id and row.player is not None:
        return row.player, ""
    found = index.match(row.raw_player, row.mlb_id)
    if found.player is not None:
        player = models.Player.objects.filter(pk=found.player.mlb_id).first()
        if player is not None:
            return player, ""
    label = (row.raw_player or "").strip()
    if found.status == "ambiguous":
        return None, "The name matches more than one player."
    if label in {"", "-", "—"}:
        return None, "The player is missing."
    return None, "The player is not on file."


def _player_name(row, player):
    if player is not None and player.name:
        return player.name
    label = (row.raw_player or "").strip()
    if label and label not in {"-", "—"}:
        return label
    return "no player"


def _club(row):
    if row.team_id and row.team is not None:
        return row.team
    proposal = row.proposal if row.proposal_id else None
    if proposal is not None and proposal.originating_team_id:
        return proposal.originating_team
    from npl.transactions.clubs import team_for_label

    for label in (row.raw_team, row.raw_acquiring_team):
        if not label:
            continue
        club = team_for_label(label)
        if club is not None:
            return club
    return None


def _roster_problems(player, club):
    problems = []
    if player.team_id is None:
        problems.append(f"Not on the {club.short_name} roster.")
    elif player.team_id != club.id:
        other = player.team.short_name if player.team_id and player.team else "another club"
        problems.append(f"On the {other} roster, not the {club.short_name}.")
    on_club = player.team_id == club.id
    if player.team_id in (None, club.id) and not player.roster_40man:
        where = _minor_phrase(player)
        sentence = f"Not on the {club.short_name} 40-man"
        if where:
            sentence += f" (still at {where})"
        problems.append(sentence + ".")
    elif on_club and player.roster_40man:
        where = _minor_phrase(player)
        if where:
            problems.append(f"Still at {where}.")
    return problems


def _minor_phrase(player):
    labels = [MINOR_LABELS[flag] for flag in MINOR_ASSIGNMENT if getattr(player, flag, False)]
    return ", ".join(labels)


def _cap_problems(player, club):
    """The cap charge is written in the same step as the move onto the 40-man.

    A player who is already on another club was left alone by that step, so
    the dollar figure is not claimed here. The club sentence is the finding.
    """
    salary_year = int(settings.LEAGUE_YEAR)
    salary = _current_salary(player, club)
    on_this_forty = player.team_id == club.id and player.roster_40man
    if not on_this_forty:
        if player.team_id not in (None, club.id):
            return []
        if salary:
            return [f"Cap space was not lowered by ${salary:,}."]
        return [f"No {salary_year} salary is stored, so cap space was not lowered."]
    if not salary:
        return [f"No {salary_year} salary is stored, so cap space was not lowered."]
    if club.cap_space is None:
        return ["Cap space is missing on the club."]
    season = models.Season.objects.filter(year=salary_year).first()
    if season is None:
        return []
    books = models.TeamSeason.objects.filter(team=club, season=season).first()
    if books is None or books.cap_space is None or books.cap_space == club.cap_space:
        return []
    return [
        f"Cap space is ${club.cap_space:,} on the club and ${books.cap_space:,} on the {salary_year} season."
    ]


def _moved_on(row, rows, player):
    """A later log row took him off this purchase. The purchase is not the current effect."""
    for other in rows:
        if other.id == row.id:
            continue
        if not _later(other, row) or not _same_player(other, player, row.raw_player):
            continue
        code = row_code(other)
        if code in LEFT_THE_CLUB:
            return True
        if code == "purchase_contract" and other.team_id and row.team_id and other.team_id != row.team_id:
            return True
    return False


def _later(other, row):
    if other.date != row.date:
        return other.date > row.date
    return other.id > row.id


def _same_player(other, player, raw_name):
    if other.player_id and other.player_id == player.mlb_id:
        return True
    if player.mlb_id and (other.mlb_id or "").strip() == str(player.mlb_id):
        return True
    label = (other.raw_player or "").strip()
    if _names_match(label, player.name):
        return True
    return _names_match(label, raw_name)


def _names_match(left, right):
    left = (left or "").strip()
    right = (right or "").strip()
    if not left or not right:
        return False
    if left.lower() == right.lower():
        return True
    key = _token_key(left)
    return bool(key) and key == _token_key(right)
