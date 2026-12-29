"""The archived transaction years follow the league year."""

from django.conf import settings
from django.test import TestCase

from npl.transactions.sheet_rows import default_archive_years


class ArchiveYearTests(TestCase):
    def test_the_default_is_the_league_year_and_the_two_years_before(self):
        self.assertEqual(
            default_archive_years(),
            (settings.LEAGUE_YEAR, settings.LEAGUE_YEAR - 1, settings.LEAGUE_YEAR - 2),
        )
        self.assertEqual(default_archive_years(), (2027, 2026, 2025))
