"""Nav drops Rosters, Season Stats, and Players. Nomination buttons stay staff-only."""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from npl.models import LeagueSettings, Owner, Player, Team

User = get_user_model()


class NavAndNominationButtonTests(TestCase):
    def setUp(self):
        LeagueSettings.objects.update_or_create(pk=1, defaults={"site_auctions_public": True})
        self.player = Player.objects.create(
            mlb_id="800001",
            name="Open Market",
            first_name="Open",
            last_name="Market",
            is_owned=False,
            has_appeared_in_majors=True,
        )
        self.owner_user = User.objects.create_user(email="owner@example.com", password="secret")
        owner = Owner.objects.create(name="Club Owner", email="owner@example.com", user=self.owner_user)
        self.team = Team.objects.create(full_name="Owners", short_name="Owners", abbreviation="OWN")
        self.team.owners.add(owner)
        self.reader = User.objects.create_user(email="reader@example.com", password="secret")
        self.staff = User.objects.create_user(
            email="staff@example.com", password="secret", is_staff=True
        )
        self.client = Client()

    def _assert_nav(self, html):
        self.assertNotIn(">Rosters</a>", html)
        self.assertNotIn(">Season Stats</a>", html)
        self.assertNotIn(">Players</a>", html)
        self.assertIn('href="/free-agents/" class="block py-0.5 text-sm underline">Free Agents</a>', html)
        self.assertIn('href="/free-agents/" class="block py-0.5 underline">Free Agents</a>', html)
        self.assertIn('href="/free-agency/?section=ifa"', html)
        self.assertIn('href="/free-agency/?section=offseason"', html)
        self.assertIn('action="/players/search/"', html)

    def test_nav_hides_the_three_links_for_owners_readers_and_staff(self):
        for user in (self.owner_user, self.reader, self.staff):
            with self.subTest(email=user.email):
                self.client.force_login(user)
                home = self.client.get("/")
                self.assertEqual(home.status_code, 200)
                self._assert_nav(home.content.decode())

    def test_owners_and_readers_do_not_see_nomination_buttons(self):
        for user in (self.owner_user, self.reader):
            with self.subTest(email=user.email):
                self.client.force_login(user)
                player = self.client.get(f"/players/{self.player.mlb_id}/")
                search = self.client.get("/players/search/?name=Open")
                nominations = self.client.get("/nominations/")
                self.assertEqual(player.status_code, 200)
                self.assertEqual(search.status_code, 200)
                self.assertEqual(nominations.status_code, 200)
                self.assertNotContains(player, "Nominate")
                self.assertNotContains(search, "Nominate")
                self.assertNotContains(search, 'data-kind="fa"')
                self.assertNotContains(search, "FA / IFA")
                self.assertContains(nominations, "Search players")
                self.assertNotContains(nominations, "to nominate one")

    def test_staff_still_see_nomination_buttons(self):
        self.client.force_login(self.staff)
        player = self.client.get(f"/players/{self.player.mlb_id}/")
        search = self.client.get("/players/search/?name=Open")
        nominations = self.client.get("/nominations/")
        self.assertContains(player, "Nominate for FA")
        self.assertContains(search, 'data-kind="fa"')
        self.assertContains(search, "FA / IFA")
        self.assertContains(nominations, "to nominate one")
