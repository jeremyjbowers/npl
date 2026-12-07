"""Google Sheets A1 notation for tab names."""

from django.test import SimpleTestCase

from npl import utils


class QuoteSheetRangeTests(SimpleTestCase):
    def test_a_year_first_tab_is_quoted(self):
        self.assertEqual(
            utils.quote_sheet_range("2027 Transactions!A:H"),
            "'2027 Transactions'!A:H",
        )

    def test_an_already_quoted_range_is_left_alone(self):
        quoted = "'2027 Transactions'!A:H"
        self.assertEqual(utils.quote_sheet_range(quoted), quoted)

    def test_a_tab_with_an_apostrophe_doubles_it(self):
        self.assertEqual(
            utils.quote_sheet_range("Jeremy's Tab!A1"),
            "'Jeremy''s Tab'!A1",
        )