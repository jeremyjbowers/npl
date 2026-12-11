"""Offseason free agents leave their clubs. The 5.000 Triple-A group does not."""

import datetime
from decimal import Decimal
from io import StringIO

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from npl.models import Contract, ContractYear, Player, Team, Transaction, TransactionType


def _player(mlb_id, name, team, **fields):
    return Player.objects.create(
        mlb_id=mlb_id,
        name=name,
        first_name=name.split()[0],
        last_name=name.split()[-1],
        team=team,
        is_owned=True,
        **fields,
    )


def _contract(player, team, year):
    contract = Contract.objects.create(player=player, team=team, total_years=1, total_amount=780000)
    ContractYear.objects.create(contract=contract, year=year, amount=780000, salary_class="guaranteed")


class ReleaseOffseasonFreeAgentTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(full_name="Release Club", short_name="Release", abbreviation="REL")
        self.year = settings.LEAGUE_YEAR
        self.veteran = _player("720001", "Six Years", self.team, service_time=Decimal("6.000"), roster_40man=True)
        self.extended = _player("720002", "Still Signed", self.team, service_time=Decimal("6.124"), roster_40man=True)
        _contract(self.extended, self.team, self.year)
        self.short = _player("720003", "Five Years", self.team, service_time=Decimal("5.172"), roster_40man=True)
        self.outright = _player(
            "720004",
            "Outright Three",
            self.team,
            service_time=Decimal("3.000"),
            roster_outrighted=True,
        )
        _contract(self.outright, self.team, self.year)
        self.outright_short = _player(
            "720005",
            "Outright Two",
            self.team,
            service_time=Decimal("2.171"),
            roster_outrighted=True,
        )
        self.triple_a = _player(
            "720006",
            "Triple Five",
            self.team,
            service_time=Decimal("5.000"),
            roster_tripleA=True,
        )
        self.both = _player(
            "720007",
            "Both Rules",
            self.team,
            service_time=Decimal("6.050"),
            roster_outrighted=True,
        )

    def test_the_two_rules_are_listed_and_the_triple_a_group_is_not(self):
        out = StringIO()
        call_command("release_offseason_free_agents", stdout=out)
        text = out.getvalue()
        self.assertIn(f"Six Years (720001) — REL — no {self.year} contract year and service 6.000 (6.000 or more)", text)
        self.assertIn(
            "Outright Three (720004) — REL — assigned outright and service 3.000 (3.000 or more)",
            text,
        )
        self.assertIn("no 2027 contract year and service 6.050 (6.000 or more)", text)
        self.assertIn("assigned outright and service 6.050 (3.000 or more)", text)
        self.assertNotIn("Still Signed", text)
        self.assertNotIn("Five Years", text)
        self.assertNotIn("Outright Two", text)
        self.assertNotIn("Triple Five", text)
        self.assertIn("Pass --confirm", text)
        self.veteran.refresh_from_db()
        self.assertEqual(self.veteran.team_id, self.team.id)
        self.assertTrue(self.veteran.is_owned)

    def test_confirm_clears_the_club_and_leaves_everyone_else(self):
        out = StringIO()
        call_command("release_offseason_free_agents", "--confirm", stdout=out)
        self.assertIn("Cleared the club assignment for 3 players.", out.getvalue())
        for player in (self.veteran, self.outright, self.both):
            player.refresh_from_db()
            self.assertIsNone(player.team_id)
            self.assertFalse(player.is_owned)
        for player in (self.extended, self.short, self.outright_short, self.triple_a):
            player.refresh_from_db()
            self.assertEqual(player.team_id, self.team.id)
            self.assertTrue(player.is_owned)

    def test_a_standing_purchase_keeps_an_outrighted_player_on_the_club(self):
        bought = _player(
            "720008",
            "Purchased Outright",
            self.team,
            service_time=Decimal("4.000"),
            roster_outrighted=True,
        )
        _contract(bought, self.team, self.year)
        kind, _created = TransactionType.objects.get_or_create(
            code="purchase_contract",
            defaults={"transaction_type": "Contract: Purchased"},
        )
        Transaction.objects.create(
            date=datetime.date(2026, 12, 5),
            player=bought,
            mlb_id=bought.mlb_id,
            team=self.team,
            transaction_type=kind,
            raw_transaction_type="Contract: Purchased",
        )
        out = StringIO()
        call_command("release_offseason_free_agents", "--confirm", stdout=out)
        self.assertNotIn("Purchased Outright", out.getvalue())
        bought.refresh_from_db()
        self.assertEqual(bought.team_id, self.team.id)
        self.assertTrue(bought.is_owned)
