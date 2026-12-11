"""Outrighted players follow stored MLS, not the 40-man flag."""

import datetime
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from npl.models import Player, Team, Transaction, TransactionProposal, TransactionType
from npl.offseason.outrights import normalize_mls
from npl.rosters import is_active_mlb
from npl.transactions.impact import counts_on_forty, on_85man


def _player(mlb_id, name, team, **fields):
    fields.setdefault("is_owned", True)
    return Player.objects.create(
        mlb_id=mlb_id,
        name=name,
        first_name=name.split()[0],
        last_name=name.split()[-1],
        team=team,
        **fields,
    )


def _type(code, label):
    kind, _created = TransactionType.objects.get_or_create(
        code=code,
        defaults={"transaction_type": label},
    )
    return kind


class OutrightServiceTests(TestCase):
    def test_a_service_year_is_172_days(self):
        self.assertEqual(normalize_mls(Decimal("2.171")), Decimal("2.171"))
        self.assertEqual(normalize_mls(Decimal("2.172")), Decimal("3.000"))
        self.assertEqual(normalize_mls(Decimal("3.000")), Decimal("3.000"))
        self.assertEqual(normalize_mls(Decimal("1.042")), Decimal("1.042"))


class SettleOffseasonOutrightTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(full_name="Lion Kings", short_name="Kings", abbreviation="KING")
        self.under = _player(
            "730001",
            "Connor Phillips",
            self.team,
            service_time=Decimal("1.042"),
            roster_outrighted=True,
            roster_40man=True,
            roster_status="MLB",
        )
        self.short = _player(
            "730002",
            "Marco Raya",
            self.team,
            service_time=Decimal("2.171"),
            roster_outrighted=True,
            roster_40man=True,
        )
        self.veteran = _player(
            "730003",
            "Three Years",
            self.team,
            service_time=Decimal("3.000"),
            roster_outrighted=True,
            roster_40man=True,
        )
        self.rolled = _player(
            "730004",
            "Day Roll",
            self.team,
            mls_time="2.172",
            roster_outrighted=True,
            roster_40man=True,
        )
        self.bought = _player(
            "730005",
            "Already Bought",
            self.team,
            service_time=Decimal("4.010"),
            roster_outrighted=True,
            roster_40man=True,
        )
        self.blank = _player(
            "730006",
            "No Service",
            self.team,
            roster_outrighted=True,
            roster_40man=True,
        )
        self.active = _player(
            "730007",
            "Still Active",
            self.team,
            service_time=Decimal("1.000"),
            roster_40man=True,
        )
        self.gone = _player(
            "730008",
            "Non Tender",
            None,
            service_time=Decimal("1.050"),
            roster_outrighted=True,
            roster_40man=True,
            is_owned=False,
        )
        purchase = _type("purchase_contract", "Contract: Purchased")
        Transaction.objects.create(
            date=datetime.date(2026, 12, 5),
            player=self.bought,
            mlb_id=self.bought.mlb_id,
            team=self.team,
            transaction_type=purchase,
            raw_transaction_type="Contract: Purchased",
        )
        self.replaced = _player(
            "730009",
            "Outright After",
            self.team,
            service_time=Decimal("5.020"),
            roster_outrighted=True,
            roster_40man=True,
        )
        Transaction.objects.create(
            date=datetime.date(2026, 11, 1),
            player=self.replaced,
            mlb_id=self.replaced.mlb_id,
            team=self.team,
            transaction_type=purchase,
            raw_transaction_type="Contract: Purchased",
        )
        outright = _type("waiver_cleared_outright", "Cleared: OR Waivers")
        Transaction.objects.create(
            date=datetime.date(2026, 12, 8),
            player=self.replaced,
            mlb_id=self.replaced.mlb_id,
            team=self.team,
            transaction_type=outright,
            raw_transaction_type="Cleared: OR Waivers",
        )

    def test_preview_lists_the_rule_and_writes_nothing(self):
        out = StringIO()
        before = TransactionProposal.objects.count()
        call_command("settle_offseason_outrights", stdout=out)
        text = out.getvalue()
        self.assertIn("Connor Phillips (730001) — KING — 1.042 — stays outrighted, off the 40-man", text)
        self.assertIn("Marco Raya (730002) — KING — 2.171 — stays outrighted, off the 40-man", text)
        self.assertIn("Three Years (730003) — KING — 3.000 — leaves the club", text)
        self.assertIn("Day Roll (730004) — KING — 3.000 — leaves the club", text)
        self.assertIn(
            "Already Bought (730005) — KING — 4.010 — already purchased, stays on the club and on the 40-man",
            text,
        )
        self.assertIn("No Service (730006) — KING — no stored service — left as he is", text)
        self.assertIn("Outright After (730009) — KING — 5.020 — leaves the club", text)
        self.assertNotIn("Still Active", text)
        self.assertNotIn("Non Tender", text)
        self.assertIn("Pass --confirm", text)
        self.under.refresh_from_db()
        self.assertTrue(self.under.roster_40man)
        self.assertEqual(self.under.team_id, self.team.id)
        self.assertEqual(TransactionProposal.objects.count(), before)

    def test_confirm_drops_the_40_man_flag_and_keeps_him_on_the_85(self):
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        self.under.refresh_from_db()
        self.short.refresh_from_db()
        self.assertEqual(self.under.team_id, self.team.id)
        self.assertTrue(self.under.roster_outrighted)
        self.assertFalse(self.under.roster_40man)
        self.assertFalse(is_active_mlb(self.under))
        self.assertFalse(counts_on_forty(self.under))
        self.assertTrue(on_85man(self.under))
        self.assertFalse(self.short.roster_40man)
        self.assertTrue(self.short.roster_outrighted)
        self.assertEqual(self.short.team_id, self.team.id)
        self.assertTrue(on_85man(self.short))

    def test_three_years_leaves_the_club_and_a_purchase_does_not(self):
        before = TransactionProposal.objects.count()
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        for player in (self.veteran, self.rolled, self.replaced):
            player.refresh_from_db()
            self.assertIsNone(player.team_id)
            self.assertFalse(player.is_owned)
            self.assertFalse(player.roster_outrighted)
            self.assertFalse(player.roster_40man)
            self.assertFalse(on_85man(player))
        self.bought.refresh_from_db()
        self.assertEqual(self.bought.team_id, self.team.id)
        self.assertTrue(self.bought.roster_40man)
        self.assertTrue(self.bought.roster_outrighted)
        self.assertTrue(on_85man(self.bought))
        self.assertTrue(counts_on_forty(self.bought))
        self.assertEqual(TransactionProposal.objects.count(), before)

    def test_a_purchased_player_whose_40_man_flag_was_cleared_gets_it_back(self):
        self.bought.roster_40man = False
        self.bought.save(update_fields=["roster_40man"])
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        self.bought.refresh_from_db()
        self.assertTrue(self.bought.roster_40man)
        self.assertTrue(self.bought.roster_outrighted)
        self.assertEqual(self.bought.team_id, self.team.id)
        self.assertFalse(is_active_mlb(self.bought))

    def test_no_service_and_players_off_the_club_are_left_alone(self):
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        self.blank.refresh_from_db()
        self.gone.refresh_from_db()
        self.active.refresh_from_db()
        self.assertTrue(self.blank.roster_40man)
        self.assertTrue(self.blank.roster_outrighted)
        self.assertEqual(self.blank.team_id, self.team.id)
        self.assertIsNone(self.gone.team_id)
        self.assertTrue(self.gone.roster_40man)
        self.assertTrue(self.active.roster_40man)
        self.assertTrue(is_active_mlb(self.active))

    def test_an_older_purchase_does_not_keep_him(self):
        """A purchase from before this league year's log is not this deadline."""
        old = _player(
            "730010",
            "Old Purchase",
            self.team,
            service_time=Decimal("6.000"),
            roster_outrighted=True,
            roster_40man=True,
        )
        purchase = TransactionType.objects.get(code="purchase_contract")
        Transaction.objects.create(
            date=datetime.date(2025, 12, 1),
            player=old,
            mlb_id=old.mlb_id,
            team=self.team,
            transaction_type=purchase,
            raw_transaction_type="Contract: Purchased",
        )
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        old.refresh_from_db()
        self.assertIsNone(old.team_id)
        self.assertFalse(old.roster_40man)
