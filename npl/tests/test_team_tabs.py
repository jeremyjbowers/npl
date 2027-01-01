"""Team pages are split into Roster, Financials and Transactions tabs."""

from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.tests.books_helpers import seed_books
from npl.models import Team, Trade, Transaction


class TeamTabTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(
            full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR", cap_space=4_500_000
        )
        self.other = Team.objects.create(full_name="Boise Bears", short_name="Bears", abbreviation="BOI")
        self.third = Team.objects.create(full_name="Akron Quails", short_name="Quails", abbreviation="AKR")
        user = get_user_model().objects.create_user(email="tabs@example.com", password="secret")
        self.client.force_login(user)

    def test_roster_is_the_default_tab_and_sim_links_are_gone(self):
        page = self.client.get("/teams/tobacconists/")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["team_tab"], "roster")
        self.assertContains(page, 'aria-current="page">Roster</a>')
        self.assertContains(page, 'href="/teams/tobacconists/financials/"')
        self.assertContains(page, 'href="/teams/tobacconists/transactions/"')
        self.assertContains(page, "40-man")
        self.assertContains(page, 'href="/teams/tobacconists/stats/"')
        for gone in ("League schedule", ">Schedule<", "Week cards", "This week's card"):
            self.assertNotContains(page, gone)

    def test_financials_tab_shows_money_and_picks(self):
        seed_books(self.team, 0, 4_500_000)
        page = self.client.get("/teams/tobacconists/financials/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'aria-current="page">Financials</a>')
        self.assertContains(page, "$4,500,000")
        self.assertContains(page, "Draft picks (0)")
        self.assertNotContains(page, "No players are rostered.")

    def test_transactions_tab_lists_only_this_clubs_moves(self):
        Transaction.objects.create(date=date(2026, 11, 2), raw_player="Own Release", team=self.team)
        Transaction.objects.create(date=date(2026, 11, 3), raw_player="Claimed Here", acquiring_team=self.team)
        Transaction.objects.create(date=date(2026, 11, 4), raw_player="Elsewhere Guy", team=self.third)
        trade = Trade.objects.create(date=date(2026, 12, 1))
        trade.teams.add(self.team, self.other)
        Transaction.objects.create(
            date=date(2026, 12, 1),
            raw_player="Traded Away",
            raw_transaction_type="Trade",
            team=self.other,
            trade=trade,
        )
        page = self.client.get("/teams/tobacconists/transactions/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'aria-current="page">Transactions</a>')
        self.assertContains(page, "Own Release")
        self.assertContains(page, "Claimed Here")
        self.assertContains(page, "Traded Away")
        self.assertNotContains(page, "Elsewhere Guy")
        # Grouped by league year: trades first, then the other moves.
        body = page.content.decode()
        self.assertLess(body.index(">2027 trades (1)"), body.index(">2027 transactions (2)"))

    def test_transactions_tab_has_a_tab_for_each_earlier_year(self):
        Transaction.objects.create(date=date(2026, 12, 2), raw_player="This Year Guy", team=self.team)
        Transaction.objects.create(date=date(2026, 5, 2), raw_player="Last Year Guy", team=self.team)
        page = self.client.get("/teams/tobacconists/transactions/")
        self.assertContains(page, "This Year Guy")
        self.assertNotContains(page, "Last Year Guy")
        self.assertContains(page, 'href="?year=2026"')
        older = self.client.get("/teams/tobacconists/transactions/?year=2026")
        self.assertContains(older, "Last Year Guy")
        self.assertNotContains(older, "This Year Guy")

    def test_a_club_with_no_moves_says_so(self):
        page = self.client.get("/teams/bears/transactions/")
        self.assertContains(page, "No trades in 2027.")
        self.assertContains(page, "No other transactions in 2027.")


class TeamSummaryGridTests(TestCase):
    """Every tab opens with the old club-books grid: this year and next."""

    def setUp(self):
        from npl.models import ClubLedgerEntry, LeagueSettings, Player, SalaryCap

        self.year = LeagueSettings.year()
        self.team = Team.objects.create(
            full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR",
            cash=3_000_000, ifa=6_500_000,
        )
        seed_books(self.team, 150_000_000, 36_928_269, self.year)
        SalaryCap.objects.filter(season=self.year + 1).delete()
        ClubLedgerEntry.objects.create(
            team=self.team, year=self.year + 1, book=ClubLedgerEntry.PAYROLL,
            label="Opening payroll", amount=90_000_000,
        )
        Player.objects.create(mlb_id="900001", name="On Forty", team=self.team, roster_40man=True, roster_30man=True)
        Player.objects.create(mlb_id="900002", name="Farmhand", team=self.team, roster_singleA=True)
        user = get_user_model().objects.create_user(email="grid@example.com", password="secret")
        self.client.force_login(user)

    def test_grid_shows_both_years_on_every_tab(self):
        for path in ("", "financials/", "transactions/"):
            page = self.client.get(f"/teams/tobacconists/{path}")
            self.assertEqual(page.status_code, 200)
            years = page.context["summary"]["years"]
            self.assertEqual([row["year"] for row in years], [self.year, self.year + 1])
            self.assertContains(page, 'class="sheet summary"')

        now, later = years
        self.assertEqual(now["payroll"], 150_000_000)
        self.assertEqual(now["cap_space"], 36_928_269)
        self.assertEqual(now["cash"], 3_000_000)
        self.assertEqual(now["room"], 39_928_269)
        # No cap stored for next year: no cap space guessed, no cash balance.
        self.assertEqual(later["payroll"], 90_000_000)
        self.assertIsNone(later["cap"])
        self.assertIsNone(later["cap_space"])
        self.assertIsNone(later["cash"])
        self.assertContains(page, "not set")

    def test_roster_counts_against_limits(self):
        page = self.client.get("/teams/tobacconists/")
        rosters = {r["label"]: r for r in page.context["summary"]["rosters"]}
        self.assertEqual(rosters["85-man"]["count"], 2)
        self.assertEqual(rosters["40-man"]["count"], 1)
        self.assertEqual(rosters["30-man"]["count"], 1)
        self.assertContains(page, "1 / 40")
