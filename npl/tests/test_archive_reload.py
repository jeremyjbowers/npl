"""Reloading the transaction sheet keeps every trade's pieces."""

import datetime
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from googleapiclient.errors import HttpError

from npl import models
from npl.mcp_app import services

LOADER = "npl.management.commands.initial_load_transactions.utils.get_sheet"


class _Resp(dict):
    def __init__(self, status):
        super().__init__()
        self.status = status
        self.reason = "Bad Request"


def missing_tab():
    return HttpError(_Resp(400), b'{"error": {"message": "Unable to parse range: \'2027 Transactions\'!A:H"}}')


TRADE_ROWS = [
    ["12/11/2025", "Valkyries", "Rodriguez, Endy", "1391", "682848", "Trade", "DockHounds", ""],
    ["12/11/2025", "DockHounds", "Straw, Myles", "578", "664702", "Trade", "Valkyries", ""],
    ["12/12/2025", "Valkyries", "Somebody Else", "", "", "Release", "-", ""],
]


def sheet(tabs):
    def read(sheet_id, sheet_range, value_cutoff=None):
        title = sheet_range.split("!")[0]
        if title not in tabs:
            raise missing_tab()
        value = tabs[title]
        if isinstance(value, Exception):
            raise value
        return value

    return read


class ArchiveReloadTests(TestCase):
    def setUp(self):
        self.valks = models.Team.objects.create(short_name="Valkyries", abbreviation="VALKYRIES", tab_id="13")
        self.hounds = models.Team.objects.create(short_name="DockHounds", abbreviation="HOUNDS", tab_id="14")

    def load(self, tabs, years=(2027, 2026)):
        with patch(LOADER, side_effect=sheet(tabs)):
            call_command("initial_load_transactions", years=list(years))

    def test_a_missing_tab_is_skipped_and_the_rest_loads(self):
        self.load({"2026 Transactions": TRADE_ROWS})
        self.assertEqual(models.Transaction.objects.filter(is_archive_transaction=True).count(), 3)

    def test_a_failed_read_leaves_the_archive_alone(self):
        self.load({"2026 Transactions": TRADE_ROWS})
        before = models.Transaction.objects.filter(is_archive_transaction=True).count()
        boom = HttpError(_Resp(500), b'{"error": {"message": "backend error"}}')
        with self.assertRaises(HttpError):
            self.load({"2026 Transactions": boom})
        self.assertEqual(models.Transaction.objects.filter(is_archive_transaction=True).count(), before)

    def test_no_readable_tab_leaves_the_archive_alone(self):
        self.load({"2026 Transactions": TRADE_ROWS})
        with self.assertRaises(CommandError):
            self.load({})
        self.assertEqual(models.Transaction.objects.filter(is_archive_transaction=True).count(), 3)

    def test_a_reload_puts_the_pieces_back_under_the_same_trade(self):
        self.load({"2026 Transactions": TRADE_ROWS})
        trade = models.Trade.objects.get()
        self.assertEqual(trade.receipts.count(), 2)
        self.assertEqual(set(trade.teams.values_list("short_name", flat=True)), {"Valkyries", "DockHounds"})

        self.load({"2026 Transactions": TRADE_ROWS})
        self.assertEqual(models.Trade.objects.count(), 1)
        again = models.Trade.objects.get()
        self.assertEqual(again.public_id, trade.public_id)
        self.assertEqual(again.receipts.count(), 2)

        payload = services.list_trades(season=2025)
        self.assertEqual(payload["total"], 1)
        names = sorted(piece["player"] or piece["label"] for piece in payload["trades"][0]["pieces"])
        self.assertEqual(len(names), 2)
        self.assertTrue(any("Rodriguez" in name for name in names))

    def test_a_trade_that_already_lost_its_lines_gets_them_back(self):
        orphan = models.Trade.objects.create(date=datetime.date(2025, 12, 11))
        orphan.teams.add(self.valks, self.hounds)
        self.load({"2026 Transactions": TRADE_ROWS})
        self.assertEqual(models.Trade.objects.count(), 1)
        self.assertEqual(models.Trade.objects.get().public_id, orphan.public_id)
        self.assertEqual(orphan.receipts.count(), 2)
