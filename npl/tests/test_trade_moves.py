"""A posted trade moves players, contracts, picks, and money onto the clubs."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.models import (
    ClubLedgerEntry,
    Contract,
    ContractYear,
    DraftPick,
    Owner,
    Player,
    SalaryCap,
    Season,
    Team,
    TeamSeason,
    TransactionProposal,
)
from npl.payroll import club_books, refresh_books
from npl.transactions.moves import manifest_executed_moves
from npl.transactions.service import agree, create_proposal, execute_proposal

User = get_user_model()
YEAR = settings.LEAGUE_YEAR


class TradeMovesTests(TestCase):
    """Proposal #188: Durham sends Basallo, Bernal, and Buehler (carrying $2M a year) to GmbH."""

    def setUp(self):
        self.director = User.objects.create_user(email="director@example.com", password="x", is_staff=True)
        self.durham_user = User.objects.create_user(email="durham@example.com", password="x")
        self.gmbh_user = User.objects.create_user(email="gmbh@example.com", password="x")
        self.durham = Team.objects.create(
            full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR", cash=5_000_000, ifa=6_500_000
        )
        self.gmbh = Team.objects.create(
            full_name="Berlin GmbH", short_name="GmbH", abbreviation="GMB", cash=5_000_000, ifa=5_000_000
        )
        self.durham.owners.add(Owner.objects.create(name="Durham", user=self.durham_user))
        self.gmbh.owners.add(Owner.objects.create(name="GmbH", user=self.gmbh_user))
        self.season = Season.objects.create(year=YEAR, phase=Season.OFFSEASON, is_current=True)
        for team in (self.durham, self.gmbh):
            TeamSeason.objects.create(team=team, season=self.season, cash=team.cash, ifa=team.ifa)
        SalaryCap.objects.update_or_create(season=YEAR, defaults={"amount": 186_930_000})

        self.basallo = self._player("694212", "Samuel", "Basallo", self.durham, [836_000])
        self.bernal = self._player("699024", "Leonardo", "Bernal", self.durham, [], roster_40man=False, roster_singleA=True)
        self.buehler = self._player("621111", "Walker", "Buehler", self.durham, [7_020_000, 8_775_000, 8_775_000])
        self.rogers = self._player("669432", "Trevor", "Rogers", self.gmbh, [4_592_700, 4_133_400, 3_720_100])
        self.bradley = self._player("671737", "Taj", "Bradley", self.gmbh, [5_061_800, 4_555_600, 4_100_000, 3_690_000])
        self.ruiz = self._player("660688", "Keibert", "Ruiz", self.gmbh, [3_621_951])
        self.stone = self._player("694813", "Gavin", "Stone", self.gmbh, [836_000])
        # Each club also carries other payroll, as on the real books.
        for team, amount in ((self.durham, 150_000_000), (self.gmbh, 140_000_000)):
            ClubLedgerEntry.objects.create(team=team, year=YEAR, book="payroll", label="Everyone else", amount=amount)
            refresh_books(team)

    def _player(self, mlb_id, first, last, team, salaries, **flags):
        flags.setdefault("roster_40man", True)
        player = Player.objects.create(
            mlb_id=mlb_id, first_name=first, last_name=last, name=f"{first} {last}", team=team, is_owned=True, **flags
        )
        if salaries:
            contract = Contract.objects.create(player=player, team=team, total_years=len(salaries), total_amount=sum(salaries))
            for offset, amount in enumerate(salaries):
                ContractYear.objects.create(contract=contract, year=YEAR + offset, amount=amount)
        return player

    def _coverage(self, player, payer, carried=None):
        rows = []
        for year in ContractYear.objects.filter(contract__player=player).order_by("year"):
            payers = [{"team": payer.id, "amount": year.amount, "percent": 100}]
            if carried:
                club, dollars = carried
                payers = [
                    {"team": club.id, "amount": dollars},
                    {"team": payer.id, "amount": year.amount - dollars},
                ]
            rows.append({"year": year.year, "salary": year.amount, "payers": payers})
        return {"coverage": rows} if rows else None

    def _piece(self, player, origin, dest, carried=None):
        return {
            "asset_type": "player",
            "player": player,
            "from_team": origin,
            "to_team": dest,
            "contract_terms": self._coverage(player, dest, carried),
        }

    def _post(self, extra=()):
        d, g = self.durham, self.gmbh
        proposal = create_proposal(
            user=self.durham_user,
            team=d,
            code="trade",
            counterparty_team=g,
            assets=[
                self._piece(self.basallo, d, g),
                self._piece(self.bernal, d, g),
                self._piece(self.buehler, d, g, carried=(d, 2_000_000)),
                self._piece(self.rogers, g, d),
                self._piece(self.bradley, g, d),
                self._piece(self.ruiz, g, d),
                self._piece(self.stone, g, d),
                *extra,
            ],
        )
        agree(self.gmbh_user, proposal)
        proposal.refresh_from_db()
        self.preview_space = {
            team.pk: club_books(team)["cap_space"] for team in (d, g)
        }
        execute_proposal(self.director, proposal)
        proposal.refresh_from_db()
        return proposal

    def test_players_and_contracts_change_clubs(self):
        proposal = self._post()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertIsNotNone(proposal.books_applied_at)
        for player in (self.basallo, self.bernal, self.buehler):
            player.refresh_from_db()
            self.assertEqual(player.team_id, self.gmbh.id)
        for player in (self.rogers, self.bradley, self.ruiz, self.stone):
            player.refresh_from_db()
            self.assertEqual(player.team_id, self.durham.id)
            self.assertEqual(Contract.objects.get(player=player).team_id, self.durham.id)
        self.assertEqual(Contract.objects.get(player=self.buehler).team_id, self.gmbh.id)

    def test_cap_space_moves_by_the_preview_amount_with_carried_salary(self):
        self._post()
        durham = club_books(self.durham)
        gmbh = club_books(self.gmbh)
        self.assertEqual(self.preview_space[self.durham.id] - durham["cap_space"], 8_256_451)
        self.assertEqual(gmbh["cap_space"] - self.preview_space[self.gmbh.id], 8_256_451)
        self.durham.refresh_from_db()
        self.assertEqual(self.durham.cap_space, durham["cap_space"])

    def test_a_carried_credit_travels_with_the_player(self):
        # Lukas: "carried salary credits always travel with the player."
        credits = [
            ClubLedgerEntry.objects.create(
                team=self.durham, year=year, book="payroll", label="Buehler, Walker",
                detail="Carried salary by Valkyries", amount=-1_000_000,
            )
            for year in (YEAR, YEAR + 1)
        ]
        past = ClubLedgerEntry.objects.create(
            team=self.durham, year=YEAR - 1, book="payroll", label="Buehler, Walker",
            detail="Carried salary by Valkyries", amount=-1_000_000,
        )
        for team in (self.durham, self.gmbh):
            refresh_books(team)
        before = {team.pk: club_books(team)["cap_space"] for team in (self.durham, self.gmbh)}
        proposal = self._post()
        for credit in credits:
            credit.refresh_from_db()
            self.assertEqual(credit.team_id, self.gmbh.id)
            self.assertIn(f"(proposal #{proposal.pk})", credit.detail)
        past.refresh_from_db()
        self.assertEqual(past.team_id, self.durham.id)
        # 1,000,000 more than the trade without the credit, on each side.
        self.assertEqual(before[self.durham.id] - club_books(self.durham)["cap_space"], 8_256_451 + 1_000_000)
        self.assertEqual(club_books(self.gmbh)["cap_space"] - before[self.gmbh.id], 8_256_451 + 1_000_000)
        # Replaying the trade does not move them twice.
        manifest_executed_moves()
        self.assertEqual(ClubLedgerEntry.objects.filter(team=self.gmbh, label="Buehler, Walker", amount=-1_000_000).count(), 2)

    def test_the_preview_includes_a_traveling_credit(self):
        ClubLedgerEntry.objects.create(
            team=self.durham, year=YEAR, book="payroll", label="Buehler, Walker",
            detail="Carried salary by Valkyries", amount=-1_000_000,
        )
        from npl.transactions.pending import _traveling_credit_moves

        moves = _traveling_credit_moves(
            {"player": self.buehler, "from_team": self.durham, "to_team": self.gmbh}
        )
        self.assertEqual(sorted(moves), sorted([(self.durham.id, "cap", -1_000_000), (self.gmbh.id, "cap", 1_000_000)]))

    def test_carried_salary_is_on_both_ledgers_for_every_year(self):
        proposal = self._post()
        for year in (YEAR, YEAR + 1, YEAR + 2):
            paid = ClubLedgerEntry.objects.get(team=self.durham, year=year, label="Buehler, Walker")
            self.assertEqual(paid.amount, 2_000_000)
            self.assertEqual(paid.book, "payroll")
            self.assertEqual(paid.detail, f"Carried salary by Tobacconists (proposal #{proposal.pk})")
            relief = ClubLedgerEntry.objects.get(team=self.gmbh, year=year, label="Buehler, Walker")
            self.assertEqual(relief.amount, -2_000_000)
        self.assertFalse(ClubLedgerEntry.objects.filter(year=YEAR + 3, label="Buehler, Walker").exists())
        # GmbH pays the rest of Buehler's 2028 salary.
        self.assertEqual(
            club_books(self.gmbh, YEAR + 1)["mlb_payroll"],
            8_775_000 - 2_000_000,
        )
        self.durham.refresh_from_db()
        self.gmbh.refresh_from_db()
        self.assertEqual(self.durham.carried_salary, 2_000_000)
        # The holder's credit counts in its carried figure, as sheet credit
        # lines do (Lukas's Valkyries total nets them).
        self.assertEqual(self.gmbh.carried_salary, -2_000_000)

    def test_picks_cash_and_ifa_change_hands(self):
        pick = DraftPick.objects.create(
            draft_type="open", draft_round=2, year=str(YEAR), season="offseason", team=self.durham
        )
        d, g = self.durham, self.gmbh
        self._post(
            extra=[
                {"asset_type": "draft_pick", "draft_pick": pick, "from_team": d, "to_team": g},
                {"asset_type": "cash", "amount": 750_000, "from_team": g, "to_team": d},
                {"asset_type": "ifa_pool", "amount": 250_000, "from_team": d, "to_team": g},
            ]
        )
        pick.refresh_from_db()
        self.assertEqual(pick.team_id, g.id)
        d.refresh_from_db()
        g.refresh_from_db()
        self.assertEqual(d.cash, 5_750_000)
        self.assertEqual(g.cash, 4_250_000)
        self.assertEqual(d.ifa, 6_250_000)
        self.assertEqual(g.ifa, 5_250_000)
        self.assertEqual(TeamSeason.objects.get(team=d, season=self.season).cash, 5_750_000)

    def test_replay_does_not_charge_twice_and_survives_a_ledger_wipe(self):
        self._post()
        space = club_books(self.durham)["cap_space"]
        manifest_executed_moves()
        self.assertEqual(club_books(self.durham)["cap_space"], space)
        self.assertEqual(ClubLedgerEntry.objects.filter(label="Buehler, Walker").count(), 6)

        # A sheet reload puts Buehler back on Durham's tab and rebuilds the ledger.
        ClubLedgerEntry.objects.filter(detail__contains="proposal #").delete()
        Player.objects.filter(pk=self.buehler.pk).update(team=self.durham)
        Contract.objects.filter(player=self.buehler).update(team=self.durham)
        manifest_executed_moves()
        self.buehler.refresh_from_db()
        self.assertEqual(self.buehler.team_id, self.gmbh.id)
        self.assertEqual(ClubLedgerEntry.objects.filter(label="Buehler, Walker").count(), 6)
        self.assertEqual(club_books(self.durham)["cap_space"], space)

    def test_replay_leaves_a_later_move_alone(self):
        self._post()
        later = Team.objects.create(full_name="Third Club", short_name="Third", abbreviation="THR")
        Player.objects.filter(pk=self.rogers.pk).update(team=later)
        manifest_executed_moves()
        self.rogers.refresh_from_db()
        self.assertEqual(self.rogers.team_id, later.id)

    def test_trades_posted_before_this_code_are_not_replayed(self):
        proposal = self._post()
        TransactionProposal.objects.filter(pk=proposal.pk).update(books_applied_at=None)
        ClubLedgerEntry.objects.filter(detail__contains="proposal #").delete()
        Player.objects.filter(pk=self.buehler.pk).update(team=self.durham)
        manifest_executed_moves()
        self.buehler.refresh_from_db()
        self.assertEqual(self.buehler.team_id, self.durham.id)
        self.assertFalse(ClubLedgerEntry.objects.filter(label="Buehler, Walker").exists())
