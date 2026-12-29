"""The team Transactions tab lists pending proposals, nominations and the club's own bids."""

import datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from npl.models import Auction, MLBAuctionBid, Owner, Player, PlayerNomination, Team
from npl import team_pending
from npl.transactions.service import create_proposal

User = get_user_model()


class TeamPendingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="dur@example.com", password="secret")
        self.rival = User.objects.create_user(email="bea@example.com", password="secret")
        self.team = Team.objects.create(full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR", cash=1_000_000)
        self.other = Team.objects.create(full_name="Boise Bears", short_name="Bears", abbreviation="BOI", cash=1_000_000)
        self.team.owners.add(Owner.objects.create(name="Dur", user=self.user))
        self.other.owners.add(Owner.objects.create(name="Bea", user=self.rival))
        self.player = Player.objects.create(
            mlb_id="200001", name="Trade Bait", first_name="Trade", last_name="Bait",
            team=self.team, roster_40man=True, options=1,
        )
        self.free_agent = Player.objects.create(mlb_id="200002", name="Open Market", first_name="Open", last_name="Market")
        self.trade = create_proposal(
            user=self.user,
            team=self.team,
            code="trade",
            counterparty_team=self.other,
            assets=[{"asset_type": "player", "player": self.player}],
        )
        closes = timezone.now() + datetime.timedelta(days=2)
        self.auction = Auction.objects.create(player=self.free_agent, closes=closes, min_bid=1)
        PlayerNomination.objects.create(auction=self.auction, nominating_team=self.team)
        MLBAuctionBid.objects.create(team=self.team, auction=self.auction, max_bid=777_777)

    def _open_auctions(self, is_open=True):
        patcher = mock.patch.object(team_pending, "auctions_visible", return_value=is_open)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_owner_sees_proposals_nominations_and_own_bids(self):
        self._open_auctions()
        self.client.force_login(self.user)
        page = self.client.get("/teams/tobacconists/transactions/")
        self.assertContains(page, f"/transactions/proposals/{self.trade.id}/")
        self.assertContains(page, "Waiting on Bears")
        self.assertContains(page, "Nominations (1)")
        self.assertContains(page, "Open Market")
        self.assertContains(page, "Your bids (1)")
        self.assertContains(page, "$777,777")

    def test_the_other_club_sees_the_trade_waiting_on_it_but_no_bids(self):
        self._open_auctions()
        self.client.force_login(self.rival)
        mine = self.client.get("/teams/bears/transactions/")
        self.assertContains(mine, f"/transactions/proposals/{self.trade.id}/")
        self.assertContains(mine, "Waiting on this club to agree")
        self.assertContains(mine, "from Tobacconists")

        theirs = self.client.get("/teams/tobacconists/transactions/")
        self.assertContains(theirs, "Nominations (1)")
        self.assertNotContains(theirs, "Your bids")
        self.assertNotContains(theirs, "777,777")
        self.assertEqual(theirs.context["pending_bids"], [])

    def test_a_closed_auction_drops_off(self):
        self._open_auctions()
        self.auction.closes = timezone.now() - datetime.timedelta(hours=1)
        self.auction.save()
        self.client.force_login(self.user)
        page = self.client.get("/teams/tobacconists/transactions/")
        self.assertNotContains(page, "Nominations (")
        self.assertContains(page, "Your bids (0)")

    def test_while_site_auctions_are_staff_only_owners_see_proposals_but_no_auctions(self):
        self._open_auctions(False)
        self.client.force_login(self.user)
        page = self.client.get("/teams/tobacconists/transactions/")
        self.assertContains(page, f"/transactions/proposals/{self.trade.id}/")
        self.assertNotContains(page, "Nominations (")
        self.assertNotContains(page, "Your bids")
        self.assertNotContains(page, "777,777")

    def test_staff_who_do_not_own_the_club_never_see_its_bids(self):
        staff = User.objects.create_user(email="staff@example.com", password="secret", is_staff=True)
        self.client.force_login(staff)
        page = self.client.get("/teams/tobacconists/transactions/")
        self.assertContains(page, "Nominations (1)")
        self.assertNotContains(page, "777,777")

    def test_without_the_switch_deployed_only_staff_see_auctions(self):
        rival = User.objects.get(email="bea@example.com")
        self.assertFalse(team_pending.auctions_visible(rival))
