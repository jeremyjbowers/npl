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
        self.assertNotContains(page, "Cap $")
        for gone in ("League schedule", ">Schedule<", ">Stats<", "Week cards", "This week's card"):
            self.assertNotContains(page, gone)

    def test_financials_tab_shows_money_and_picks(self):
        seed_books(self.team, 0, 4_500_000)
        page = self.client.get("/teams/tobacconists/financials/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'aria-current="page">Financials</a>')
        self.assertContains(page, "Cap $4,500,000")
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

    def test_a_club_with_no_moves_says_so(self):
        page = self.client.get("/teams/bears/transactions/")
        self.assertContains(page, "No transactions are recorded for this club.")
