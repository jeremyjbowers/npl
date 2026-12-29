"""A signed-in user with no club can read the site and cannot file."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from npl import models
from npl.forms import ReleasePlayerForm

User = get_user_model()

SHEET = {"year": 2027, "sections": [], "error": None}


class NonOwnerAccessTests(TestCase):
    def setUp(self):
        LeagueSettings_ = __import__("npl.models", fromlist=["LeagueSettings"]).LeagueSettings
        LeagueSettings_.objects.update_or_create(pk=1, defaults={"site_auctions_public": True})
        self.client = Client()
        self.user = User.objects.create_user(email="reader@example.com", password="secret")
        self.team = models.Team.objects.create(
            full_name="Readers", short_name="Readers", abbreviation="REA"
        )
        self.player = models.Player.objects.create(
            mlb_id="900001", name="Unaffiliated Player", is_owned=False
        )
        models.Auction.objects.create(
            player=self.player,
            closes=timezone.now() + timedelta(days=2),
            min_bid=1,
            active=True,
            is_nomination=False,
        )
        self.client.force_login(self.user)

    def test_main_nav_and_changed_pages_render(self):
        paths = (
            "/",
            "/auctions/",
            "/nominations/",
            "/transactions/",
            "/transactions/trades/",
            "/transactions/other/",
            "/transactions/roundup/",
            "/transactions/list/",
            "/transactions/form/",
            "/transactions/form/step2/?type=trade",
            "/players/search/",
            f"/players/{self.player.mlb_id}/",
            "/free-agents/",
            "/teams/readers/",
            "/teams/readers/lineup/",
            "/teams/readers/cards/",
            "/teams/my/wishlist/",
            reverse("my_api_keys"),
        )
        with patch("npl.views.free_agents.load_free_agent_sheet", return_value=SHEET):
            for path in paths:
                with self.subTest(path=path):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 200, path)

    def test_nav_hides_filing_and_keeps_the_public_links(self):
        with patch("npl.views.free_agents.load_free_agent_sheet", return_value=SHEET):
            home = self.client.get("/")
        self.assertContains(home, "Account ▼")
        self.assertContains(home, ">My submissions</a>")
        self.assertContains(home, ">API keys</a>")
        self.assertContains(home, 'href="/auctions/"')
        self.assertContains(home, 'href="/nominations/"')
        self.assertContains(home, 'href="/transactions/trades/"')
        self.assertContains(home, 'href="/transactions/other/"')
        self.assertContains(home, 'href="/transactions/roundup/"')
        self.assertContains(home, 'action="/players/search/"')
        self.assertContains(home, 'href="/free-agents/"')
        self.assertNotContains(home, ">Players</a>")
        self.assertNotContains(home, ">Rosters</a>")
        self.assertNotContains(home, ">Season Stats</a>")
        self.assertContains(home, 'href="/teams/readers/"')
        self.assertNotContains(home, "Submit a transaction")
        self.assertNotContains(home, ">My Team</a>")
        self.assertNotContains(home, "File a transaction")
        login = self.client.get("/accounts/login/")
        self.assertNotContains(login, "Submit a transaction")

    def test_filing_roster_edits_and_nominations_stay_closed(self):
        form = self.client.get("/transactions/form/")
        self.assertContains(form, "This account is not linked to a club, so it cannot file a transaction.")
        self.assertNotContains(form, "Trade Proposal")
        step = self.client.post("/transactions/form/step2/?type=trade", {"team": self.team.id})
        self.assertEqual(step.status_code, 200)
        self.assertContains(step, "cannot file a transaction")
        self.assertEqual(models.TransactionProposal.objects.count(), 0)

        log = self.client.get("/transactions/")
        self.assertNotContains(log, "Submit a transaction")
        submissions = self.client.get("/transactions/list/")
        self.assertNotContains(submissions, "Submit a transaction")
        self.assertContains(submissions, "You haven't submitted a transaction yet.")

        auctions = self.client.get("/auctions/")
        self.assertContains(auctions, "Unaffiliated Player")
        self.assertNotContains(auctions, "Log in to bid")
        self.assertNotContains(auctions, 'id="bid-')

        player = self.client.get(f"/players/{self.player.mlb_id}/")
        self.assertNotContains(player, "Nominate")
        search = self.client.get("/players/search/?name=Unaffiliated")
        self.assertNotContains(search, "Nominate")
        self.assertNotContains(search, 'data-kind="ifa"')

        club = self.client.get("/teams/readers/")
        self.assertNotContains(club, "File a transaction")
        lineup = self.client.get("/teams/readers/lineup/")
        self.assertNotContains(lineup, "Save lineup")

        wishlist = self.client.get("/teams/my/wishlist/")
        self.assertContains(wishlist, "This account is not linked to a club.")
        self.assertNotContains(wishlist, "Drag a row")
        bulk = self.client.post("/api/v1/wishlist/bulk/", {"[]": "[]"})
        self.assertEqual(bulk.status_code, 403)
        interesting = self.client.get(f"/api/v1/wishlist/interesting/{self.player.mlb_id}/")
        self.assertEqual(interesting.status_code, 403)

        keys = self.client.get(reverse("my_api_keys"))
        self.assertContains(keys, "This account is not linked to an owner")

        release = ReleasePlayerForm(user=self.user)
        self.assertNotIn("team", release.fields)

    def test_a_director_without_a_club_can_still_open_the_filing_form(self):
        director = User.objects.create_user(email="director@example.com", password="secret", is_staff=True)
        self.client.force_login(director)
        home = self.client.get("/")
        self.assertContains(home, "Submit a transaction")
        form = self.client.get("/transactions/form/")
        self.assertContains(form, "Trade Proposal")
        release = ReleasePlayerForm(user=director)
        self.assertIn("team", release.fields)
