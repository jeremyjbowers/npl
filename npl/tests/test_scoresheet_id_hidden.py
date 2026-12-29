"""Scoresheet ids stay stored. Pages do not show them."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from npl import models

User = get_user_model()


class ScoresheetIdHiddenTests(TestCase):
    def setUp(self):
        models.LeagueSettings.objects.update_or_create(
            pk=1, defaults={"site_auctions_public": True}
        )
        self.player = models.Player.objects.create(
            mlb_id="900101",
            name="Hidden Id Player",
            first_name="Hidden",
            last_name="Id",
            scoresheet_id="4242",
            is_owned=False,
        )
        models.Auction.objects.create(
            player=self.player,
            closes=timezone.now() + timedelta(days=2),
            min_bid=1,
            active=True,
            is_nomination=False,
        )
        self.owner_user = User.objects.create_user(
            email="owner-ss@example.com", password="secret"
        )
        owner = models.Owner.objects.create(
            name="Owner", email="owner-ss@example.com", user=self.owner_user
        )
        team = models.Team.objects.create(
            full_name="Hidden Club", short_name="Hidden", abbreviation="HID"
        )
        team.owners.add(owner)
        self.staff = User.objects.create_user(
            email="staff-ss@example.com", password="secret", is_staff=True, is_superuser=True
        )

    def test_auction_page_hides_the_scoresheet_id_from_owners_and_staff(self):
        for user in (self.owner_user, self.staff):
            client = Client()
            client.force_login(user)
            response = client.get("/auctions/")
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Hidden Id")
            self.assertContains(response, "900101")
            self.assertNotContains(response, "SS#")
            self.assertNotContains(response, "4242")
        self.player.refresh_from_db()
        self.assertEqual(self.player.scoresheet_id, "4242")

    def test_staff_admin_hides_the_scoresheet_id(self):
        client = Client()
        client.force_login(self.staff)
        listing = client.get("/admin/npl/player/")
        self.assertEqual(listing.status_code, 200)
        self.assertNotContains(listing, "Scoresheet id")
        self.assertNotContains(listing, "4242")
        change = client.get(f"/admin/npl/player/{self.player.mlb_id}/change/")
        self.assertEqual(change.status_code, 200)
        self.assertNotContains(change, "Scoresheet id")
        self.assertNotContains(change, 'name="scoresheet_id"')
        self.player.refresh_from_db()
        self.assertEqual(self.player.scoresheet_id, "4242")
