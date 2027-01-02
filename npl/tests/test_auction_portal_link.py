"""The offseason auction portal (a Google sheet) is linked for signed-in users."""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from npl import models

User = get_user_model()
PORTAL = "https://docs.google.com/spreadsheets/d/portal-test/edit"


@override_settings(AUCTION_PORTAL_URL=PORTAL)
class AuctionPortalLinkTests(TestCase):
    def setUp(self):
        LeagueSettings_ = __import__("npl.models", fromlist=["LeagueSettings"]).LeagueSettings
        LeagueSettings_.objects.update_or_create(pk=1, defaults={"site_auctions_public": True})
        self.client = Client()
        self.user = User.objects.create_user(email="portal@example.com", password="secret")
        owner = models.Owner.objects.create(name="Portal Owner", email="portal@example.com", user=self.user)
        team = models.Team.objects.create(full_name="Portal Club", short_name="Portals", abbreviation="POR")
        team.owners.add(owner)

    def test_signed_in_pages_link_the_portal(self):
        self.client.force_login(self.user)
        for path in ("/", "/auctions/"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertContains(response, PORTAL)
            self.assertNotContains(response, "Old auctions")
        # The nav no longer links the sheet; the homepage and /auctions/ still do.
        nav = self.client.get("/").content.decode().split("</nav>", 1)[0]
        self.assertNotIn(PORTAL, nav)

    def test_login_page_hides_the_portal(self):
        response = self.client.get("/accounts/login/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, PORTAL)
