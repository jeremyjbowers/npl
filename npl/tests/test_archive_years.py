"""The transaction reload follows the league year."""

from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from npl import models
from npl.management.commands.initial_load_transactions import default_archive_years


class ArchiveYearTests(TestCase):
    def test_the_default_is_the_league_year_and_the_two_years_before(self):
        self.assertEqual(
            default_archive_years(),
            (settings.LEAGUE_YEAR, settings.LEAGUE_YEAR - 1, settings.LEAGUE_YEAR - 2),
        )
        self.assertEqual(default_archive_years(), (2027, 2026, 2025))

    @patch("npl.management.commands.initial_load_transactions.utils.get_sheet", return_value=[])
    def test_a_reload_reads_the_league_year_tab_and_two_before(self, get_sheet):
        call_command("initial_load_transactions")
        ranges = [call.args[1] for call in get_sheet.call_args_list]
        self.assertEqual(
            ranges,
            ["2027 Transactions!A:H", "2026 Transactions!A:H", "2025 Transactions!A:H"],
        )

    @patch("npl.management.commands.initial_load_transactions.utils.get_sheet", return_value=[])
    def test_an_explicit_year_is_the_only_tab(self, get_sheet):
        call_command("initial_load_transactions", years=[2025])
        ranges = [call.args[1] for call in get_sheet.call_args_list]
        self.assertEqual(ranges, ["2025 Transactions!A:H"])

    @patch(
        "npl.management.commands.initial_load_transactions.utils.get_sheet",
        return_value=[
            ["9/30/2026", "Bears", "Too Early", "", "", "Trade", "-", ""],
            ["10/1/2026", "Bears", "On Opening Day", "", "", "Trade", "-", ""],
            ["1/1/2028", "Bears", "Too Late", "", "", "Trade", "-", ""],
        ],
    )
    def test_rows_outside_the_league_year_window_are_skipped(self, get_sheet):
        models.TransactionType.objects.get_or_create(
            transaction_type="Trade",
            defaults={"code": "trade", "category": "trade"},
        )
        call_command("initial_load_transactions", years=[2027])
        self.assertEqual(models.Transaction.objects.filter(is_archive_transaction=True).count(), 1)
        self.assertEqual(
            models.Transaction.objects.get(is_archive_transaction=True).raw_player,
            "On Opening Day",
        )
