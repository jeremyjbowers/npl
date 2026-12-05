"""The league salary cap is one database row per season."""

from django.test import TestCase

from npl.mcp_app.services import get_season_context
from npl.models import SalaryCap, Season


class SalaryCapTests(TestCase):
    def test_the_two_known_seasons_are_stored_in_whole_dollars(self):
        stored = list(SalaryCap.objects.order_by("season").values_list("season", "amount"))
        self.assertEqual(stored, [(2026, 182_462_308), (2027, 186_928_269)])

    def test_amount_for_reads_the_row_for_that_season(self):
        self.assertEqual(SalaryCap.amount_for(2026), 182_462_308)
        self.assertEqual(SalaryCap.amount_for("2027"), 186_928_269)
        season = Season.objects.create(year=2026)
        self.assertEqual(season.cap_amount(), 182_462_308)

    def test_a_changed_row_is_what_gets_read(self):
        SalaryCap.objects.filter(season=2026).update(amount=100)
        self.assertEqual(SalaryCap.amount_for(2026), 100)
        self.assertEqual(Season.objects.create(year=2026).cap_amount(), 100)

    def test_years_without_a_stored_cap_are_missing(self):
        self.assertIsNone(SalaryCap.amount_for(2025))
        self.assertIsNone(SalaryCap.amount_for(2028))
        self.assertIsNone(SalaryCap.amount_for(None))
        self.assertIsNone(SalaryCap.amount_for(""))
        self.assertIsNone(SalaryCap.amount_for("nope"))
        self.assertIsNone(Season.objects.create(year=2025).cap_amount())

    def test_season_context_uses_the_stored_cap(self):
        Season.objects.create(year=2026, is_current=True, salary_cap=1)
        self.assertEqual(get_season_context()["salary_cap"], 182_462_308)

    def test_season_context_uses_the_sheet_copy_when_no_cap_row_exists(self):
        Season.objects.create(year=2024, is_current=True, salary_cap=123)
        self.assertEqual(get_season_context()["salary_cap"], 123)

    def test_season_context_without_a_current_season_uses_the_league_year(self):
        self.assertIsNone(Season.current())
        payload = get_season_context()
        self.assertEqual(payload["year"], 2027)
        self.assertEqual(payload["salary_cap"], 186_928_269)
