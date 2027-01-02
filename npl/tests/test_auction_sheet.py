"""The read-only mirror of the auction portal sheet (/free-agency/)."""

from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings

from npl import auction_sheet, models
from npl.auction_sheet import Cell, auction_state, parse_auction_tab

ET = ZoneInfo("America/New_York")
ORANGE = (255, 153, 0)
BLUE = (0, 0, 255)
PURPLE = (234, 209, 220)

# The Offseason tab's real layout (rows 1-11), then auctions shaped like the
# 2026 archive rows.
HEADER = [
    "Player", "SS#", "MLB#", "POS", "Team", "MLS", "OPT", "STA", "Winner", "Current Price",
    "Minimum Increment", "Expires At (ET)", "Time Remaining", "Bid Count", "Auction Minimum",
    "Post Time (EST)", "Top Bid Time (EST)",
]


def row(values, fg=None, bg=None):
    cells = [Cell(value) for value in values]
    if cells:
        cells[0].fg = fg
        cells[0].bg = bg
    return cells


def offseason_grid():
    return [
        row(["", "", "", "", "NPL Offseason Free Agent Bidding"]),
        [],
        row(["Instructions and Rules:", " - ..."]),
        [],
        row(["BID FORM:", "https://forms.example/bid"]),
        row(["NOMINATION FORM:", "https://forms.example/nominate"]),
        [],
        row(["LName, FName", "Indicates 2027 QO free agent"], fg=ORANGE),
        row(["LName, FName", "Indicates 2027 player option"], fg=BLUE),
        [],
        row(HEADER),
        row(["Turner, Trea", "1507", "607208", "SS", "PHI", "8.159", "99", "QO", "Guys", "140.0", "5.00",
             "1/15/2027 15:00:00", "1:00:00", "2", "78.0", "1/12/2027 15:00:00", "1/14/2027 13:49:00"], fg=ORANGE),
        row(["Trout, Mike", "651", "545361", "OF", "LAA", "13.092", "99", "", "King", "286.0", "10.00",
             "1/14/2027 15:00:00", "-", "0", "286.0", "1/11/2027 15:00:00", "-"], fg=BLUE),
        row(["Later, Guy", "", "111111", "RHP", "NYM", "4.000", "1", "", "Ropes", "78.0", "5.00",
             "1/18/2027 15:00:00", "", "0", "78.0", "1/15/2027 15:00:00", "-"], bg=PURPLE),
        row(["Cheap, Arm", "", "222222", "LHP", "SEA", "0.100", "3", "", "Quails", "0.5", "0.10",
             "1/15/2027 15:00:00", "", "3", "0.1", "1/12/2027 15:00:00", "1/13/2027 9:00:00"]),
        row(["TEMPLATE - DO NOT EDIT", "", "", "", "", "", "", "", "#N/A", "#N/A", "#N/A", "#N/A"]),
    ]


NOW = datetime(2027, 1, 14, 18, 0, tzinfo=ET)


class ParseTests(SimpleTestCase):
    def setUp(self):
        self.parsed = parse_auction_tab(offseason_grid(), "offseason")
        self.by_name = {a["player"]: a for a in self.parsed["auctions"]}

    def test_reads_the_form_links_and_skips_the_template(self):
        self.assertEqual(self.parsed["links"]["bid_form"], "https://forms.example/bid")
        self.assertEqual(self.parsed["links"]["nomination_form"], "https://forms.example/nominate")
        self.assertEqual(list(self.by_name), ["Turner, Trea", "Trout, Mike", "Later, Guy", "Cheap, Arm"])

    def test_next_bid_is_price_with_no_bids_and_price_plus_increment_after(self):
        self.assertEqual(self.by_name["Turner, Trea"]["next_bid"], "145")
        self.assertEqual(self.by_name["Trout, Mike"]["next_bid"], "286")
        self.assertEqual(self.by_name["Cheap, Arm"]["next_bid"], "0.6")
        self.assertTrue(self.by_name["Cheap, Arm"]["milb"])

    def test_labels_come_from_the_sheet_colors(self):
        self.assertTrue(self.by_name["Turner, Trea"]["qo"])
        self.assertTrue(self.by_name["Trout, Mike"]["player_option"])
        self.assertFalse(self.by_name["Trout, Mike"]["qo"])

    def test_end_times_are_eastern(self):
        self.assertEqual(self.by_name["Turner, Trea"]["expires"], datetime(2027, 1, 15, 15, 0, tzinfo=ET))

    def test_state_follows_the_clock(self):
        self.assertEqual(auction_state(self.by_name["Turner, Trea"], NOW), "open")
        self.assertEqual(auction_state(self.by_name["Trout, Mike"], NOW), "closed")
        self.assertEqual(auction_state(self.by_name["Later, Guy"], NOW), "upcoming")
        later = datetime(2027, 1, 16, 12, 0, tzinfo=ET)
        self.assertEqual(auction_state(self.by_name["Later, Guy"], later), "open")
        self.assertEqual(auction_state(self.by_name["Turner, Trea"], later), "closed")

    def test_ifa_amounts_are_dollars(self):
        grid = [
            row(["Player", "SS#", "MLB#", "POS", "Team", "MLS", "Winner", "Current Price", "Auction Increment",
                 "Expires At (EST)", "Time Remaining", "Bid Count", "Minimum", "Post Time (EST)", "Top Bid Time (EST)"]),
            row(["Prospect, Teen", "", "", "SS", "", "", "Bears", "$1,250,000", "$250,000",
                 "1/20/2027 15:00:00", "", "2", "$1,000,000", "1/15/2027 15:00:00", ""]),
        ]
        auction = parse_auction_tab(grid, "ifa", dollars=True)["auctions"][0]
        self.assertEqual(auction["next_bid"], "$1,500,000")
        self.assertFalse(auction["milb"])

    def test_a_changed_tab_says_so(self):
        self.assertFalse(parse_auction_tab([row(["Something else"])], "offseason")["found_header"])


User = get_user_model()


@override_settings(
    AUCTION_FORMS={
        "offseason": {"bid_form": "https://fallback/bid", "nomination_form": "https://fallback/nom",
                      "bid_prefill": "https://forms.example/bid?usp=pp_url&entry.1={player}"},
        "ifa": {"bid_form": "https://fallback/ifa-bid", "nomination_form": "https://fallback/ifa-nom"},
    },
    TENDER_SHEET_URL="https://files.example/tender.xlsx",
)
class PageTests(TestCase):
    def setUp(self):
        auction_sheet.clear_auction_sheet_cache()
        self.client = Client()
        self.user = User.objects.create_user(email="fa@example.com", password="secret")
        models.Team.objects.create(full_name="Guys Club", short_name="Guys", abbreviation="GUY")

    def tearDown(self):
        auction_sheet.clear_auction_sheet_cache()

    def _read(self, tab, gid):
        return (offseason_grid() if tab == "Offseason" else []), True

    def test_signed_in_page_mirrors_the_sheet(self):
        self.client.force_login(self.user)
        with patch.object(auction_sheet, "_read_tab", side_effect=self._read), \
                patch("npl.auction_sheet.timezone.now", return_value=NOW):
            response = self.client.get("/free-agency/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Turner, Trea")
        self.assertContains(response, 'href="/teams/guys/"')
        self.assertContains(response, "https://forms.example/nominate")
        self.assertContains(response, "entry.1=Turner%2C+Trea")
        self.assertContains(response, "Download the tender sheet")
        self.assertContains(response, 'data-until="2027-01-15T15:00:00-05:00"')
        self.assertContains(response, "Closed, waiting for the directors (1)")
        self.assertContains(response, "Posted, not yet open (1)")
        self.assertContains(response, "Open (2)")
        # One tab per view: offseason by default, with tabs to switch.
        self.assertContains(response, 'href="?section=ifa"')
        self.assertContains(response, "Offseason MLB / MiLB (2 open)")
        self.assertNotContains(response, "changed shape")
        with patch.object(auction_sheet, "_read_tab", side_effect=self._read), \
                patch("npl.auction_sheet.timezone.now", return_value=NOW):
            ifa = self.client.get("/free-agency/?section=ifa")
        # The IFA tab had no header row.
        self.assertContains(ifa, "changed shape")
        self.assertNotContains(ifa, "Turner, Trea")

    def test_unreadable_sheet_still_renders(self):
        self.client.force_login(self.user)
        with patch.object(auction_sheet, "_read_tab", return_value=(None, False)):
            response = self.client.get("/free-agency/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "could not be read just now")

    def test_signed_out_is_sent_to_login(self):
        response = self.client.get("/free-agency/")
        self.assertEqual(response.status_code, 302)


class TenderSheetFileTests(SimpleTestCase):
    @override_settings(TENDER_SHEET_URL="")
    def test_committed_tender_sheet_is_offered(self):
        self.assertTrue(auction_sheet.tender_sheet_url().endswith("files/npl-tender-sheet-2027.xlsx"))
