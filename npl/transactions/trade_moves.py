"""Move a posted trade onto the rosters and the books.

When the league office posts a trade:

- Each player goes to the club that receives him, and so do his contracts
  with the club that sent him. His salary then counts on his new club's
  payroll.
- A club that covers part of a traded player's salary (NPL Rules 8.7.5.2.1)
  gets a carried-salary payroll line for each year it covers. The club that
  holds the contract gets a matching negative line, so it is charged only
  for its own share.
- Coverage of a player who stays, carried salary passed to another club
  (8.7.5.2.4), and cap space go on the payroll ledger the same way. Cash and
  IFA pool space go on the cash and IFA ledgers and move the club's balance.
- A carried-salary credit the sending club holds for a traded player (a
  negative "carried" line) moves with him to the receiving club: credits
  always travel with the player (Lukas, 2026-12-29).
- A draft pick goes to the club that receives it.

Every ledger line names the proposal in its detail, for example
"(proposal #188)". Those lines are written once. A sheet reload deletes the
ledger and rebuilds contracts from the club tabs, so ``manifest_executed_moves``
replays the trade afterwards: a player still on the sending club moves again,
and the lines are written again because the reload removed them.

``books_applied_at`` on the proposal marks a trade this code applied. Trades
posted before it shipped are left alone, because their moves are already on
the club sheets.
"""

from django.utils import timezone

from npl import models
from npl.payroll import player_credits, refresh_books
from npl.transactions.catalog import (
    ASSET_CAP,
    ASSET_CARRIED_SALARY,
    ASSET_CASH,
    ASSET_COVERAGE,
    ASSET_DRAFT_PICK,
    ASSET_IFA,
    ASSET_PLAYER,
)


def marker(proposal):
    return f"(proposal #{proposal.pk})"


def _team_id(value):
    if value in (None, ""):
        return None
    if hasattr(value, "pk"):
        return value.pk
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _year(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _sheet_label(player):
    """The club sheets name a player "Last, First"."""
    if player is None:
        return ""
    if player.last_name and player.first_name:
        return f"{player.last_name}, {player.first_name}"
    return player.name or ""


def _payer_dollars(payer, salary):
    amount = payer.get("amount")
    if amount not in (None, ""):
        return int(amount)
    percent = payer.get("percent")
    if salary and percent not in (None, ""):
        return int(round(int(salary) * int(percent) / 100))
    return 0


class _Lines:
    """Ledger lines this trade writes, and the clubs and years they touch."""

    def __init__(self, proposal):
        self.proposal = proposal
        self.tag = marker(proposal)
        self.rows = []
        self.cash = {}
        self.ifa = {}
        self.touched = {}
        self.names = {
            team.pk: team.short_name
            for team in models.Team.objects.filter(pk__in=self._club_ids())
        }

    def _club_ids(self):
        ids = {self.proposal.originating_team_id}
        ids.update(self.proposal.parties.values_list("team_id", flat=True))
        for asset in self.proposal.assets.all():
            ids.add(asset.from_team_id)
            ids.add(asset.to_team_id)
            terms = asset.contract_terms if isinstance(asset.contract_terms, dict) else {}
            for row in terms.get("coverage") or []:
                for payer in row.get("payers") or []:
                    ids.add(_team_id(payer.get("team")))
        ids.discard(None)
        return ids

    def name(self, team_id):
        return self.names.get(team_id, "another club")

    def touch(self, team_id, year):
        self.touched.setdefault(team_id, set()).add(int(year))

    def add(self, team_id, year, book, label, detail, amount):
        if not team_id or not amount:
            return
        self.rows.append(
            models.ClubLedgerEntry(
                team_id=team_id,
                year=int(year),
                book=book,
                label=(label or "")[:255],
                detail=f"{detail} {self.tag}"[:255],
                amount=int(amount),
                row_order=900 + len(self.rows),
            )
        )
        if book == models.ClubLedgerEntry.CASH:
            self.cash[team_id] = self.cash.get(team_id, 0) + int(amount)
        elif book == models.ClubLedgerEntry.IFA:
            self.ifa[team_id] = self.ifa.get(team_id, 0) + int(amount)
        self.touch(team_id, year)

    def carried(self, payer_id, holder_id, year, label, amount):
        """``payer_id`` pays ``amount`` of a salary on ``holder_id``'s books."""
        payroll = models.ClubLedgerEntry.PAYROLL
        self.add(payer_id, year, payroll, label, f"Carried salary by {self.name(payer_id)}", amount)
        self.add(holder_id, year, payroll, label, f"Paid by {self.name(payer_id)}", -amount)


def already_on_books(proposal):
    return models.ClubLedgerEntry.objects.filter(detail__endswith=marker(proposal)).exists()


def apply_trade(proposal):
    """Rosters, contracts, picks, and ledger lines for a posted trade.

    Returns (player, None) for each player who moved.
    """
    if proposal.kind != "trade":
        return []
    league_year = models.LeagueSettings.year()
    lines = _Lines(proposal)
    moved = []
    write_lines = not already_on_books(proposal)
    credits = []  # (ledger line, receiving club): carried credits that travel with him

    for asset in proposal.assets.select_related("player", "draft_pick").all():
        origin = asset.from_team_id
        dest = asset.to_team_id
        kind = asset.asset_type
        terms = asset.contract_terms if isinstance(asset.contract_terms, dict) else {}
        year = _year(terms.get("year"), league_year)
        amount = int(asset.amount or 0)
        label = asset.raw_label or _sheet_label(asset.player)

        if kind == ASSET_PLAYER and asset.player is not None:
            if _move_player(asset.player, origin, dest):
                moved.append((asset.player, None))
                if write_lines:
                    credits.extend(
                        (entry, dest) for entry in player_credits(asset.player, origin, league_year)
                    )
            lines.touch(origin, league_year)
            lines.touch(dest, league_year)
            for row in terms.get("coverage") or []:
                row_year = _year(row.get("year"), None)
                if row_year is None or row_year < league_year:
                    continue
                lines.touch(origin, row_year)
                lines.touch(dest, row_year)
                for payer in row.get("payers") or []:
                    payer_id = _team_id(payer.get("team"))
                    if payer_id is None or payer_id == dest:
                        continue
                    dollars = _payer_dollars(payer, row.get("salary"))
                    if dollars > 0:
                        lines.carried(payer_id, dest, row_year, _sheet_label(asset.player), dollars)
        elif kind == ASSET_DRAFT_PICK and asset.draft_pick_id and dest:
            models.DraftPick.objects.filter(pk=asset.draft_pick_id, team_id=origin).update(team_id=dest)
        elif not amount or not origin or not dest:
            continue
        elif kind == ASSET_COVERAGE:
            # The sending club pays part of a salary that stays on the other club.
            lines.carried(origin, dest, year, label, amount)
        elif kind == ASSET_CARRIED_SALARY:
            # A carried-salary liability the sending club already has moves over.
            payroll = models.ClubLedgerEntry.PAYROLL
            lines.add(dest, year, payroll, label or "Carried salary", f"Carried salary from {lines.name(origin)}", amount)
            lines.add(origin, year, payroll, label or "Carried salary", f"Carried salary sent to {lines.name(dest)}", -amount)
        elif kind == ASSET_CAP:
            payroll = models.ClubLedgerEntry.PAYROLL
            lines.add(origin, year, payroll, "Cap space traded", f"To {lines.name(dest)}", amount)
            lines.add(dest, year, payroll, "Cap space traded", f"From {lines.name(origin)}", -amount)
        elif kind == ASSET_CASH:
            book = models.ClubLedgerEntry.CASH
            lines.add(origin, league_year, book, "Cash in trade", f"To {lines.name(dest)}", -amount)
            lines.add(dest, league_year, book, "Cash in trade", f"From {lines.name(origin)}", amount)
        elif kind == ASSET_IFA:
            book = models.ClubLedgerEntry.IFA
            lines.add(origin, league_year, book, "IFA pool space in trade", f"To {lines.name(dest)}", -amount)
            lines.add(dest, league_year, book, "IFA pool space in trade", f"From {lines.name(origin)}", amount)

    if write_lines:
        models.ClubLedgerEntry.objects.bulk_create(lines.rows)
        for entry, dest in credits:
            lines.touch(entry.team_id, entry.year)
            lines.touch(dest, entry.year)
            entry.detail = f"{entry.detail} · moved from {lines.name(entry.team_id)} {lines.tag}"[:255]
            entry.team_id = dest
            entry.save(update_fields=["team", "detail", "last_modified"])
        _move_balances(lines.cash, "cash", league_year)
        _move_balances(lines.ifa, "ifa", league_year)

    for team_id, years in lines.touched.items():
        team = models.Team.objects.filter(pk=team_id).first()
        if team is None:
            continue
        _refresh_carried(team, league_year)
        for each in sorted(years | {league_year}):
            refresh_books(team, each)

    if proposal.books_applied_at is None:
        proposal.books_applied_at = timezone.now()
        proposal.save(update_fields=["books_applied_at", "last_modified"])
    return moved


def _move_player(player, origin, dest):
    """Put him and his contracts with the sending club on the receiving club.

    A player who is no longer on the sending club is left where he is, so a
    later move is not undone when the trade is replayed.
    """
    player.refresh_from_db()
    if not dest or player.team_id != origin:
        return False
    player.team_id = dest
    player.is_owned = True
    player.save()
    models.Contract.objects.filter(player=player, team_id=origin).update(team_id=dest)
    return True


def _move_balances(deltas, field, year):
    season = models.Season.objects.filter(year=year).order_by("-is_current", "-id").first()
    for team_id, delta in deltas.items():
        if not delta:
            continue
        team = models.Team.objects.get(pk=team_id)
        setattr(team, field, (getattr(team, field) or 0) + delta)
        team.save(update_fields=[field, "last_modified"])
        if season is None:
            continue
        row = models.TeamSeason.objects.filter(team=team, season=season).first()
        if row is not None:
            setattr(row, field, getattr(team, field))
            row.save(update_fields=[field, "last_modified"])


def _refresh_carried(team, year):
    """The club's carried salary for the year, read the way the sheet load reads it."""
    total = 0
    for label, detail, amount in models.ClubLedgerEntry.objects.filter(
        team=team, year=year, book=models.ClubLedgerEntry.PAYROLL
    ).values_list("label", "detail", "amount"):
        if "carried" in f"{label} {detail}".lower():
            total += amount
    team.carried_salary = total
    team.save(update_fields=["carried_salary", "last_modified"])
    season = models.Season.objects.filter(year=year).order_by("-is_current", "-id").first()
    if season is not None:
        models.TeamSeason.objects.filter(team=team, season=season).update(carried_salary=total)
