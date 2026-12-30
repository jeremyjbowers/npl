"""League-year arb and pre-arb salaries are marked until the 45-day deadline."""

import datetime
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase

from npl import models
from npl.sheetload import (
    ARBITRATION,
    CLUB_OPTION,
    GUARANTEED,
    PRE_ARB_0,
    PRE_ARB_1,
    PRE_ARB_2,
    non_guaranteed_cell,
)
from npl.tests.test_option_colors import contract, player
from npl.transactions.league_moves import non_guaranteed_window


def cell(year, salary_class, amount=1_000_000, declined=False):
    return SimpleNamespace(
        year=year,
        amount=amount,
        salary_class=salary_class,
        salary_label=dict(models.ContractYear.SALARY_CLASSES).get(salary_class, ""),
        declined=declined,
    )


class NonGuaranteedCellTests(SimpleTestCase):
    def test_arb_and_pre_arb_in_the_league_year_are_marked(self):
        for name in (PRE_ARB_0, PRE_ARB_1, PRE_ARB_2, ARBITRATION):
            self.assertTrue(non_guaranteed_cell(cell(2027, name), 2027))

    def test_guaranteed_options_other_years_and_blanks_are_not(self):
        self.assertFalse(non_guaranteed_cell(cell(2027, GUARANTEED), 2027))
        self.assertFalse(non_guaranteed_cell(cell(2027, CLUB_OPTION), 2027))
        self.assertFalse(non_guaranteed_cell(cell(2028, ARBITRATION), 2027))
        self.assertFalse(non_guaranteed_cell({"amount": "-", "salary_class": ""}, 2027))
        self.assertFalse(non_guaranteed_cell(cell(2027, ARBITRATION, declined=True), 2027))

    def test_nothing_is_marked_once_the_window_closes(self):
        self.assertFalse(non_guaranteed_cell(cell(2027, ARBITRATION), None))

    def test_row_marks_only_the_league_year_tender(self):
        years = [
            cell(2027, ARBITRATION, 2_010_000),
            cell(2028, GUARANTEED, 5_000_000),
        ] + [{"amount": "-", "salary_class": "", "salary_label": ""}] * 6
        row = player(contract=contract(years=years))
        on = render_to_string(
            "includes/player_row.html",
            {"p": row, "team": True, "user": AnonymousUser(), "non_guaranteed_year": 2027,
             "non_guaranteed_until": datetime.date(2027, 3, 22)},
        )
        self.assertEqual(on.count('class="salary-non_guaranteed"'), 1)
        self.assertIn("$2,010,000 <abbr", on)
        self.assertIn("Mar 22", on)
        self.assertIn('title="Not guaranteed">NG</abbr>', on)

        off = render_to_string(
            "includes/player_row.html",
            {"p": row, "team": True, "user": AnonymousUser(), "non_guaranteed_year": None},
        )
        self.assertNotIn("salary-non_guaranteed", off)
        self.assertIn("$2,010,000</td>", off)


class NonGuaranteedWindowTests(TestCase):
    def setUp(self):
        models.LeagueSettings.objects.all().delete()
        self.season = models.Season.objects.create(
            year=2027,
            is_current=True,
            phase=models.Season.OFFSEASON,
            term_pay_2=datetime.date(2027, 3, 22),
        )
        models.LeagueSettings.objects.create(league_year=2027)

    def test_open_through_the_45_day_deadline(self):
        self.assertEqual(
            non_guaranteed_window(datetime.date(2026, 12, 30)), (2027, datetime.date(2027, 3, 22))
        )
        self.assertIsNotNone(non_guaranteed_window(datetime.date(2027, 3, 22)))

    def test_closed_after_the_deadline(self):
        self.assertIsNone(non_guaranteed_window(datetime.date(2027, 3, 23)))

    def test_closed_in_season_or_without_a_date(self):
        self.season.phase = models.Season.REGULAR
        self.season.save()
        self.assertIsNone(non_guaranteed_window(datetime.date(2027, 1, 5)))
        self.season.phase = models.Season.OFFSEASON
        self.season.term_pay_2 = None
        self.season.save()
        self.assertIsNone(non_guaranteed_window(datetime.date(2027, 1, 5)))
