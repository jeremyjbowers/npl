"""A trade is one record. Its ledger lines are the receipts under that id."""

import datetime
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from npl.models import Owner, Player, Team, Trade, Transaction
from npl.transactions.service import agree, create_proposal, execute_proposal
from npl.transactions.trades import archive_trade_groups, group_log

User = get_user_model()


def _row(**kwargs):
    base = dict(
        id=1,
        trade_id=None,
        trade=None,
        date=datetime.date(2026, 6, 1),
        transaction_type=None,
        raw_transaction_type="Trade",
        team_id=None,
        team=None,
        raw_team="Alpha",
        acquiring_team_id=None,
        acquiring_team=None,
        raw_acquiring_team="Beta",
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


class GroupingTests(SimpleTestCase):
    # Trade cards look up club abbreviations for names in the sheet.
    databases = {"default"}
    def test_adjacent_pieces_between_the_same_clubs_are_one_trade(self):
        alpha_beta = [
            _row(id=1, raw_team="Alpha", raw_acquiring_team="Beta"),
            _row(id=2, raw_team="Beta", raw_acquiring_team="Alpha"),
        ]
        other = _row(id=3, raw_team="Alpha", raw_acquiring_team="Gamma")
        blocks = group_log(alpha_beta + [other])
        self.assertEqual([block["kind"] for block in blocks], ["trade", "trade"])
        self.assertEqual(blocks[0]["parties"], "Alpha and Beta")
        self.assertEqual(len(blocks[0]["rows"]), 2)
        self.assertEqual(blocks[1]["parties"], "Alpha and Gamma")

    def test_a_trade_id_keeps_pieces_together_past_another_move(self):
        trade = SimpleNamespace(id=9, date=datetime.date(2026, 6, 1), teams=SimpleNamespace(all=lambda: []))
        pieces = [
            _row(id=1, trade_id=9, trade=trade, raw_team="Alpha", raw_acquiring_team="Beta"),
            _row(id=2, raw_transaction_type="Release", raw_team="Gamma", raw_acquiring_team=""),
            _row(id=3, trade_id=9, trade=trade, raw_team="Beta", raw_acquiring_team="Alpha"),
        ]
        blocks = group_log(pieces)
        self.assertEqual(blocks[0]["kind"], "trade")
        self.assertEqual([row.id for row in blocks[0]["rows"]], [1, 3])
        self.assertEqual(blocks[0]["trade"].id, 9)
        self.assertEqual(blocks[1]["kind"], "rows")

    def test_archive_groups_follow_the_log_and_skip_rows_that_already_have_an_id(self):
        trade = SimpleNamespace(id=9, date=datetime.date(2026, 6, 1), teams=SimpleNamespace(all=lambda: []))
        rows = [
            _row(id=1, raw_team="Alpha", raw_acquiring_team="Beta"),
            _row(id=2, raw_team="Beta", raw_acquiring_team="Alpha"),
            _row(id=3, raw_transaction_type="Release", raw_team="Alpha", raw_acquiring_team=""),
            _row(id=4, raw_team="Alpha", raw_acquiring_team="Gamma"),
            _row(id=5, trade_id=9, trade=trade, raw_team="Alpha", raw_acquiring_team="Beta"),
        ]
        groups = archive_trade_groups(rows)
        self.assertEqual([[row.id for row in group] for group in groups], [[1, 2], [4]])

    def test_older_names_for_the_same_franchise_stay_one_trade(self):
        cheddar = SimpleNamespace(
            id=1, tab_id="Cheddar #1", short_name="Cheddar", full_name="Cheesequake Cheddar"
        )
        hitmen = SimpleNamespace(
            id=14, tab_id="Hitmen #14", short_name="Hitmen", full_name="Honolulu Hitmen"
        )
        rows = [
            _row(
                id=1,
                team=cheddar,
                team_id=1,
                raw_team="Nose Pickers",
                acquiring_team=hitmen,
                acquiring_team_id=14,
                raw_acquiring_team="Honolulu Hitmen",
            ),
            _row(
                id=2,
                team=None,
                team_id=None,
                raw_team="Hitmen",
                acquiring_team=None,
                acquiring_team_id=None,
                raw_acquiring_team="Cheesequake Cheddar",
            ),
        ]
        blocks = group_log(rows)
        self.assertEqual([block["kind"] for block in blocks], ["trade"])
        self.assertEqual([row.id for row in blocks[0]["rows"]], [1, 2])


class PostedTradeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="trade-a@example.com", password="secret")
        self.other_user = User.objects.create_user(email="trade-b@example.com", password="secret")
        self.owner = Owner.objects.create(name="Alpha", user=self.user)
        self.other_owner = Owner.objects.create(name="Beta", user=self.other_user)
        self.team = Team.objects.create(full_name="Alpha Club", short_name="Alpha", abbreviation="ALP")
        self.other = Team.objects.create(full_name="Beta Club", short_name="Beta", abbreviation="BET")
        self.team.owners.add(self.owner)
        self.other.owners.add(self.other_owner)
        self.player = Player.objects.create(
            mlb_id="910001",
            name="Deal Player",
            first_name="Deal",
            last_name="Player",
            team=self.team,
        )
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.force_login(self.user)

    def test_posting_a_trade_creates_one_parent_over_the_receipts(self):
        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="trade",
            counterparty_team=self.other,
            assets=[
                {
                    "asset_type": "player",
                    "player": self.player,
                    "from_team": self.team,
                    "to_team": self.other,
                },
                {
                    "asset_type": "cash",
                    "amount": 500000,
                    "raw_label": "Cash",
                    "from_team": self.other,
                    "to_team": self.team,
                },
            ],
        )
        agree(self.other_user, proposal)
        execute_proposal(self.user, proposal)

        trade = Trade.objects.get()
        receipts = list(trade.receipts.order_by("id"))
        self.assertEqual(len(receipts), 2)
        self.assertEqual({row.trade_id for row in receipts}, {trade.id})
        self.assertEqual(trade.date, receipts[0].date)
        self.assertEqual(
            set(trade.teams.values_list("short_name", flat=True)),
            {"Alpha", "Beta"},
        )

        self.client.force_login(self.user)
        log = self.client.get("/transactions/")
        self.assertContains(log, f'id="trade-{trade.public_id}"')
        self.assertContains(log, "ALP</a></span> receives")
        self.assertContains(log, ">BET</a></span> receives")
        self.assertContains(log, ">ALP</a></span> receives")
        self.assertContains(log, "Deal Player")
        self.assertContains(log, "$500,000")
        self.assertContains(log, f'href="/players/{self.player.mlb_id}/"')
        self.assertNotContains(log, "None Deal Player")
        self.assertContains(log, 'class="trade-row"')

        page = self.client.get(f"/transactions/proposals/{proposal.id}/")
        self.assertContains(page, f"Trade {trade.public_id}")
        self.assertContains(page, ">Alpha</a> received")
        self.assertContains(page, ">Beta</a> received")
        self.assertContains(page, "$500,000")
        self.assertContains(page, f'href="/players/{self.player.mlb_id}/"')

    def test_homepage_boxes_a_sheet_trade_that_has_no_id_yet(self):
        today = timezone.localdate()
        when = today - datetime.timedelta(days=today.weekday())
        Transaction.objects.create(
            date=when,
            raw_team="Alpha",
            raw_player="Player A",
            raw_transaction_type="Trade",
            raw_acquiring_team="Beta",
            team=self.team,
            acquiring_team=self.other,
        )
        Transaction.objects.create(
            date=when,
            raw_team="Beta",
            raw_player="Player B",
            raw_transaction_type="Trade",
            raw_acquiring_team="Alpha",
            team=self.other,
            acquiring_team=self.team,
        )
        home = self.client.get("/")
        self.assertContains(home, "ALP</a></span> receives")
        self.assertContains(home, ">ALP</a></span> receives")
        self.assertContains(home, ">BET</a></span> receives")
        self.assertContains(home, "Player A")
        self.assertContains(home, "Player B")
        self.assertContains(home, 'class="trade-card"')
        self.assertEqual(home.content.decode().count('class="trade-card"'), 1)

    def test_trades_and_other_transactions_cover_the_log_without_overlap(self):
        Transaction.objects.create(
            date=datetime.date(2026, 6, 1),
            raw_team="Alpha",
            raw_player="Deal Player",
            raw_transaction_type="Trade",
            team=self.team,
            acquiring_team=self.other,
            player=self.player,
        )
        Transaction.objects.create(
            date=datetime.date(2026, 6, 2),
            raw_team="Alpha",
            raw_player="Released Player",
            raw_transaction_type="Release",
            team=self.team,
        )

        trades = self.client.get("/transactions/trades/?year=2026")
        other = self.client.get("/transactions/other/?year=2026")
        self.assertContains(trades, "Deal Player")
        self.assertContains(trades, 'class="trade-row"')
        self.assertContains(trades, "2026 trades (1)")
        self.assertNotContains(trades, "Released Player")
        self.assertContains(other, "Released Player")
        self.assertContains(other, "Release")
        self.assertContains(other, "2026 transactions (1)")
        self.assertNotContains(other, "Deal Player")
        self.assertNotContains(other, 'class="trade-card"')
        self.assertNotContains(other, 'class="trade-row"')
        self.assertContains(trades, 'href="/transactions/other/?year=2026"')
        self.assertContains(other, 'href="/transactions/trades/?year=2026"')
        self.assertContains(trades, ">League Trade Log</a>")
        self.assertContains(trades, ">League Transaction Log</a>")


class TradeCardNotesTests(SimpleTestCase):
    def test_shared_note_shown_once_and_cash_echo_dropped(self):
        from types import SimpleNamespace

        from npl.transactions.trades import _card_notes

        summary = "Alpha send A and B to Beta for C."
        rows = [
            SimpleNamespace(notes=summary, cash_considerations=None),
            SimpleNamespace(notes=summary, cash_considerations=None),
            SimpleNamespace(notes="Alpha carry $2,000,000.", cash_considerations=None),
            SimpleNamespace(notes="$50,120", cash_considerations=50120),
        ]
        self.assertEqual(_card_notes(rows), [summary])
        self.assertEqual([row.card_note for row in rows], ["", "", "Alpha carry $2,000,000.", ""])


class TransactionLogYearTests(TestCase):
    def test_first_view_is_this_league_year_with_trades_then_other_moves(self):
        from npl.models import LeagueSettings

        team = Team.objects.create(full_name="Alpha Club", short_name="Alpha", abbreviation="ALP")
        other = Team.objects.create(full_name="Beta Club", short_name="Beta", abbreviation="BET")
        current = LeagueSettings.year()
        Transaction.objects.create(
            date=datetime.date(current - 1, 12, 1), raw_player="New Deal", raw_transaction_type="Trade",
            team=team, acquiring_team=other,
        )
        Transaction.objects.create(
            date=datetime.date(current - 1, 12, 2), raw_player="New Release", raw_transaction_type="Release", team=team,
        )
        Transaction.objects.create(
            date=datetime.date(current - 1, 6, 1), raw_player="Old Release", raw_transaction_type="Release", team=team,
        )

        self.client.force_login(User.objects.create_user(email="log-year@example.com", password="secret"))
        page = self.client.get("/transactions/")
        body = page.content.decode()
        self.assertIn(f"{current} trades (1)", body)
        self.assertIn(f"{current} transactions (1)", body)
        self.assertLess(body.index(f">{current} trades ("), body.index(f">{current} transactions ("))
        self.assertIn("New Deal", body)
        self.assertNotIn("Old Release", body)
        self.assertIn(f'href="?year={current - 1}"', body)

        older = self.client.get(f"/transactions/?year={current - 1}")
        self.assertContains(older, "Old Release")
        self.assertNotContains(older, "New Release")
