"""The Financials tab lists every cash and IFA pool change on the club's ledger."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.models import ClubLedgerEntry, Team
from npl.payroll import ledger_book_years

User = get_user_model()


class LedgerBookChangesTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(
            full_name="Durham Tobacconists",
            short_name="Tobacconists",
            abbreviation="DUR",
            cash=11_182_283,
            ifa=6_500_000,
        )
        self.other = Team.objects.create(full_name="Other Club", short_name="Other", abbreviation="OTH")
        lines = [
            (2027, ClubLedgerEntry.CASH, "Carried $ Reserves (Prior Seasons)", "", 6_432_283, 1),
            (2027, ClubLedgerEntry.CASH, "NPL Distributed Funds", "", 4_750_000, 2),
            (2027, ClubLedgerEntry.CASH, "Cash in trade", "Sent to Bears (proposal #12)", -500_000, 3),
            (2026, ClubLedgerEntry.CASH, "Luxury tax", "", -250_000, 1),
            (2027, ClubLedgerEntry.IFA, "IFA pool space", "From GmbH (proposal #13)", 1_000_000, 1),
            (2027, ClubLedgerEntry.PAYROLL, "Nootbaar, Lars", "Carried salary by Villagers", 3_000_000, 1),
        ]
        for year, book, label, detail, amount, order in lines:
            ClubLedgerEntry.objects.create(
                team=self.team, year=year, book=book, label=label, detail=detail, amount=amount, row_order=order
            )
        ClubLedgerEntry.objects.create(
            team=self.other, year=2027, book=ClubLedgerEntry.CASH, label="Someone else's cash", amount=99
        )
        self.client.force_login(User.objects.create_user(email="reader@example.com", password="secret"))

    def test_cash_years_group_lines_and_total_them(self):
        years = ledger_book_years(self.team, ClubLedgerEntry.CASH)
        self.assertEqual([row["year"] for row in years], [2026, 2027])
        self.assertEqual([line.label for line in years[1]["lines"]], [
            "Carried $ Reserves (Prior Seasons)",
            "NPL Distributed Funds",
            "Cash in trade",
        ])
        self.assertEqual(years[0]["total"], -250_000)
        self.assertEqual(years[1]["total"], 10_682_283)

    def test_ifa_years_keep_only_ifa_lines(self):
        years = ledger_book_years(self.team, ClubLedgerEntry.IFA)
        self.assertEqual(len(years), 1)
        self.assertEqual([line.amount for line in years[0]["lines"]], [1_000_000])

    def test_financials_tab_lists_cash_and_ifa_changes(self):
        response = self.client.get("/teams/tobacconists/financials/")
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        cash_at = page.index("Cash changes")
        ifa_at = page.index("IFA pool changes")
        self.assertLess(cash_at, page.index("NPL Distributed Funds"))
        self.assertLess(page.index("NPL Distributed Funds"), ifa_at)
        self.assertContains(response, "$4,750,000")
        self.assertContains(response, "Sent to Bears (proposal #12)")
        self.assertContains(response, "−$500,000")
        self.assertContains(response, "2027 total")
        self.assertContains(response, "$10,682,283")
        self.assertGreater(page.index("From GmbH (proposal #13)"), ifa_at)
        self.assertContains(response, "2027 net change")
        self.assertNotContains(response, "Someone else's cash")
        # 2026 is its own tab.
        self.assertNotContains(response, "Luxury tax")
        response = self.client.get("/teams/tobacconists/financials/?year=2026")
        self.assertContains(response, "Luxury tax")
        self.assertContains(response, "−$250,000")
        self.assertNotContains(response, "NPL Distributed Funds")
        self.assertContains(response, "No IFA pool changes in 2026.")
        self.assertContains(response, "No carried salary in 2026.")

    def test_year_tabs_open_on_the_league_year(self):
        ClubLedgerEntry.objects.create(
            team=self.team, year=2029, book=ClubLedgerEntry.CASH, label="NPL Distributed Funds", amount=4_750_000
        )
        response = self.client.get("/teams/tobacconists/financials/")
        self.assertEqual(response.context["book_years"], [2026, 2027, 2029])
        self.assertEqual(response.context["book_year"], 2027)
        self.assertContains(response, 'href="?year=2029#financials"')
        self.assertContains(response, 'class="is-current" aria-current="page">2027</a>')
        # An unknown or bad year falls back to the league year.
        for value in ("1999", "abc"):
            response = self.client.get(f"/teams/tobacconists/financials/?year={value}")
            self.assertEqual(response.context["book_year"], 2027)
        response = self.client.get("/teams/tobacconists/financials/?year=2029")
        self.assertContains(response, "2029 total")
        self.assertContains(response, "No carried salary in 2029.")

    def test_a_club_with_no_lines_says_so(self):
        Team.objects.create(full_name="Empty Club", short_name="Empty", abbreviation="EMP")
        response = self.client.get("/teams/empty/financials/")
        self.assertContains(response, "No cash changes are on the books.")
        self.assertContains(response, "No IFA pool changes are on the books.")


class CarriedCashReservesTests(TestCase):
    """A future year opens with what the club had at the end of the year before."""

    def setUp(self):
        self.team = Team.objects.create(full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR")
        lines = [
            (2026, "Carried $ Reserves (Prior Seasons)", "", 5_000_000),
            (2027, "Carried $ Reserves (Prior Seasons)", "", 6_432_283),
            (2027, "NPL Distributed Funds", "", 4_750_000),
            (2027, "Austin, Tyler", "Buyout, declined 2027 option (proposal #145)", -375_000),
            # The sheet stored these before the buyout: $375,000 too high.
            (2028, "Carried $ Reserves (Prior Seasons)", "", 11_182_283),
            (2028, "NPL Distributed Funds", "", 4_750_000),
            (2029, "Carried $ Reserves (Prior Seasons)", "", 15_932_283),
            (2029, "NPL Distributed Funds", "", 4_750_000),
        ]
        for order, (year, label, detail, amount) in enumerate(lines):
            ClubLedgerEntry.objects.create(
                team=self.team, year=year, book=ClubLedgerEntry.CASH, label=label, detail=detail,
                amount=amount, row_order=order,
            )
        self.client.force_login(User.objects.create_user(email="reader@example.com", password="secret"))

    def test_future_years_carry_the_year_before(self):
        years = {row["year"]: row for row in ledger_book_years(self.team, ClubLedgerEntry.CASH)}
        # The league year (2027) and earlier keep their stored reserves.
        self.assertEqual(years[2026]["total"], 5_000_000)
        self.assertEqual(years[2027]["lines"][0].amount, 6_432_283)
        self.assertEqual(years[2027]["total"], 10_807_283)
        self.assertEqual(years[2028]["lines"][0].amount, 10_807_283)
        self.assertEqual(years[2028]["total"], 15_557_283)
        self.assertEqual(years[2029]["lines"][0].amount, 15_557_283)
        self.assertEqual(years[2029]["total"], 20_307_283)
        # Nothing is written.
        stored = ClubLedgerEntry.objects.get(team=self.team, year=2028, label__startswith="Carried $")
        self.assertEqual(stored.amount, 11_182_283)

    def test_a_new_cash_change_reaches_later_years(self):
        ClubLedgerEntry.objects.create(
            team=self.team, year=2027, book=ClubLedgerEntry.CASH, label="Cash in trade", amount=-1_000_000, row_order=99
        )
        years = {row["year"]: row for row in ledger_book_years(self.team, ClubLedgerEntry.CASH)}
        self.assertEqual(years[2028]["lines"][0].amount, 9_807_283)
        self.assertEqual(years[2029]["total"], 19_307_283)

    def test_financials_page_and_mcp_ledger_show_the_calculated_reserves(self):
        response = self.client.get("/teams/tobacconists/financials/?year=2028")
        self.assertContains(response, "$10,807,283")
        self.assertNotContains(response, "$11,182,283")
        from npl.mcp_app import services

        data = services.list_team_ledger(abbreviation="DUR", year=2028, book="cash")
        self.assertEqual(data["entries"][0]["amount"], 10_807_283)
        data = services.list_team_ledger(abbreviation="DUR", year=2027, book="cash")
        self.assertEqual(data["entries"][0]["amount"], 6_432_283)
