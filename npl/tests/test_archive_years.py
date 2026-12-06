"""The transaction reload follows the league year."""

from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from npl.management.commands.initial_load_transactions import default_archive_years


class ArchiveYearTests(TestCase):
    def test_the_default_is_the_league_year_and_the_year_before(self):
        self.assertEqual(default_archive_years(), (settings.LEAGUE_YEAR, settings.LEAGUE_YEAR - 1))
        self.assertEqual(default_archive_years(), (2027, 2026))

    @patch("npl.management.commands.initial_load_transactions.utils.get_sheet", return_value=[])
    def test_a_reload_reads_the_2027_tab(self, get_sheet):
        call_command("initial_load_transactions")
        ranges = [call.args[1] for call in get_sheet.call_args_list]
        self.assertEqual(ranges, ["2027 Transactions!A:H", "2026 Transactions!A:H"])

    @patch("npl.management.commands.initial_load_transactions.utils.get_sheet", return_value=[])
    def test_an_explicit_year_is_the_only_tab(self, get_sheet):
        call_command("initial_load_transactions", years=[2025])
        ranges = [call.args[1] for call in get_sheet.call_args_list]
        self.assertEqual(ranges, ["2025 Transactions!A:H"])
