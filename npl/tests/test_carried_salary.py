"""The team page lists carried-salary ledger lines for every signed-in reader."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.models import ClubLedgerEntry, Owner, Team
from npl.payroll import carried_salary_years

User = get_user_model()


class CarriedSalaryPageTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(
            full_name="Old Sturbridge Villagers",
            short_name="Villagers",
            abbreviation="VIL",
            carried_salary=1_250_000,
            mlb_payroll=10_000_000,
            cap_space=5_000_000,
            cash=1_000_000,
            cash_borrowing=0,
            ifa=500_000,
            luxury_cap_space=2_000_000,
        )
        ClubLedgerEntry.objects.create(
            team=self.team,
            year=2026,
            book=ClubLedgerEntry.PAYROLL,
            label="Nootbaar, Lars",
            detail="Carried salary by Villagers",
            amount=3_508_598,
            row_order=1,
        )
        ClubLedgerEntry.objects.create(
            team=self.team,
            year=2026,
            book=ClubLedgerEntry.PAYROLL,
            label="Moncada, Yoan",
            detail="Carried salary by McFlys",
            amount=-2_625_000,
            row_order=2,
        )
        ClubLedgerEntry.objects.create(
            team=self.team,
            year=2027,
            book=ClubLedgerEntry.PAYROLL,
            label="Verdugo, Alex",
            detail="Carried by Villagers",
            amount=1_250_000,
            row_order=3,
        )
        ClubLedgerEntry.objects.create(
            team=self.team,
            year=2027,
            book=ClubLedgerEntry.PAYROLL,
            label="Mesa Jr., Victor",
            detail="Released player",
            amount=777_000,
            row_order=4,
        )
        ClubLedgerEntry.objects.create(
            team=self.team,
            year=2026,
            book=ClubLedgerEntry.CASH,
            label="Carried $ Reserves (Prior Seasons)",
            amount=2_193_432,
            row_order=5,
        )
        self.reader = User.objects.create_user(email="reader@example.com", password="secret")
        self.client.force_login(self.reader)

    def test_years_keep_carried_lines_and_drop_other_books(self):
        years = carried_salary_years(self.team)
        self.assertEqual([row["year"] for row in years], [2026, 2027])
        self.assertEqual(
            [(line.label, line.amount) for line in years[0]["lines"]],
            [("Nootbaar, Lars", 3_508_598), ("Moncada, Yoan", -2_625_000)],
        )
        self.assertEqual(years[0]["total"], 883_598)
        self.assertEqual([line.label for line in years[1]["lines"]], ["Verdugo, Alex"])
        self.assertEqual(years[1]["total"], 1_250_000)

    def test_team_page_lists_each_line_and_keeps_the_header_total(self):
        response = self.client.get("/teams/villagers/financials/?year=2026")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["summary"]["years"][0]["carried"], 1_250_000)
        self.assertContains(response, 'id="financials"')
        self.assertContains(response, "Nootbaar, Lars")
        self.assertContains(response, "Carried salary by Villagers")
        self.assertContains(response, "$3,508,598")
        self.assertContains(response, "Moncada, Yoan")
        self.assertContains(response, "Carried salary by McFlys")
        self.assertContains(response, "−$2,625,000")
        self.assertContains(response, "2026 total")
        self.assertContains(response, "$883,598")
        # One year at a time: 2027's line is on the 2027 tab only.
        self.assertNotContains(response, "Verdugo, Alex")
        self.assertNotContains(response, "Mesa Jr., Victor")
        # The cash reserves line is listed with cash changes, not carried salary.
        page = response.content.decode()
        self.assertGreater(page.index("Carried $ Reserves"), page.index("Cash changes"))
        self.assertNotContains(response, "File a transaction")
        self.assertNotContains(response, "This week's card")

        response = self.client.get("/teams/villagers/financials/?year=2027")
        self.assertContains(response, "Verdugo, Alex")
        self.assertContains(response, "Carried by Villagers")
        self.assertContains(response, "2027 total")
        self.assertNotContains(response, "Nootbaar, Lars")

    def test_an_owner_still_sees_club_actions(self):
        owner_user = User.objects.create_user(email="owner@example.com", password="secret")
        owner = Owner.objects.create(name="Villagers Owner", email="owner@example.com", user=owner_user)
        self.team.owners.add(owner)
        self.client.force_login(owner_user)
        response = self.client.get("/teams/villagers/financials/?year=2026")
        self.assertContains(response, "Nootbaar, Lars")
        self.assertContains(response, "File a transaction")

    def test_a_club_with_no_carried_lines_says_so(self):
        empty = Team.objects.create(
            full_name="Empty Club", short_name="Empty", abbreviation="EMP", carried_salary=0
        )
        response = self.client.get("/teams/empty/financials/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No carried salary is on the books.")
        self.assertEqual(response.context["summary"]["years"][0]["carried"], 0)
        self.assertEqual(carried_salary_years(empty), [])
