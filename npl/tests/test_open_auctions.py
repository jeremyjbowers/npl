"""Offseason and IFA auctions with open bidding (npl.open_auctions)."""

import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase

from npl import auctions, open_auctions
from npl.management.commands.process_expired_auctions import close_open_auction
from npl.models import (
    Auction,
    AuctionBidLog,
    AuctionMinimum,
    LeagueSettings,
    Owner,
    Player,
    PlayerNomination,
    Season,
    Team,
    TransactionProposal,
)

User = get_user_model()
ET = open_auctions.EASTERN


def now():
    return open_auctions.now_eastern()


class OpenAuctionTestCase(TestCase):
    def setUp(self):
        Season.objects.create(year=2027, phase=Season.OFFSEASON, is_current=True)
        LeagueSettings.objects.update_or_create(pk=1, defaults={"league_year": 2027, "offseason_auctions_open": True, "site_auctions_public": True})
        self.durham = Team.objects.create(full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR", cash=5_000_000, ifa=4_000_000)
        self.gmbh = Team.objects.create(full_name="Berlin GmbH", short_name="GmbH", abbreviation="GMB", cash=5_000_000, ifa=4_000_000)
        self.quails = Team.objects.create(full_name="Quails", short_name="Quails", abbreviation="QUA", cash=5_000_000, ifa=4_000_000)
        self.player = Player.objects.create(
            mlb_id="900001", first_name="Free", last_name="Agent", name="Free Agent", has_appeared_in_majors=True
        )

    def _auction(self, minimum="11", hours_left=48, unit=Auction.POINTS, kind=Auction.OFFSEASON, **extra):
        return Auction.objects.create(
            player=self.player,
            opens=now() - datetime.timedelta(hours=1),
            closes=now() + datetime.timedelta(hours=hours_left),
            original_closes=now() + datetime.timedelta(hours=hours_left),
            open_bidding=True,
            opening_bid=Decimal(minimum),
            min_bid=max(int(Decimal(minimum)), 1),
            auction_kind=kind,
            bid_unit=unit,
            **extra,
        )

    def bid(self, auction, team, amount, minutes=0):
        return open_auctions.place_bid(auction.pk, team, amount, when=now() + datetime.timedelta(minutes=minutes))

    def state(self, auction):
        auction.refresh_from_db()
        auction._bid_cache = None
        return open_auctions.standing(auction)


class BiddingTests(OpenAuctionTestCase):
    def test_proxy_price_is_one_increment_over_the_next_maximum(self):
        auction = self._auction("25")
        first = self.bid(auction, self.durham, 50)
        self.assertTrue(first["leading"])
        self.assertEqual(first["price"], Decimal("25"))
        second = self.bid(auction, self.gmbh, 30, minutes=1)
        self.assertFalse(second["leading"])
        self.assertEqual(second["price"], Decimal("31"))
        third = self.bid(auction, self.gmbh, 60, minutes=2)
        self.assertTrue(third["leading"])
        self.assertEqual(third["price"], Decimal("51"))

    def test_equal_maximums_go_to_the_first_club(self):
        auction = self._auction("11")
        self.bid(auction, self.durham, 40)
        result = self.bid(auction, self.gmbh, 40, minutes=1)
        self.assertFalse(result["leading"])
        state = self.state(auction)
        self.assertEqual(state["leader"], self.durham)
        self.assertEqual(state["price"], Decimal("40"))

    def test_increment_rises_with_price(self):
        auction = self._auction("76")
        self.bid(auction, self.durham, 150)
        self.bid(auction, self.gmbh, 81, minutes=1)
        state = self.state(auction)
        self.assertEqual(state["price"], Decimal("86"))
        self.assertEqual(state["next_minimum"], Decimal("91"))
        self.bid(auction, self.gmbh, 250, minutes=2)
        state = self.state(auction)
        self.assertEqual(state["price"], Decimal("155"))
        self.bid(auction, self.durham, 300, minutes=3)
        self.assertEqual(self.state(auction)["price"], Decimal("260"))

    def test_a_bid_under_the_next_minimum_is_refused_and_logged(self):
        auction = self._auction("11")
        self.bid(auction, self.durham, 20)
        self.bid(auction, self.gmbh, 15, minutes=1)  # price 16, next 17
        with self.assertRaisesMessage(open_auctions.BidError, "least you can bid now is 17 pts"):
            self.bid(auction, self.quails, 16, minutes=2)
        self.assertTrue(AuctionBidLog.objects.filter(team=self.quails, accepted=False).exists())

    def test_bids_cannot_be_lowered_but_the_leader_can_raise(self):
        auction = self._auction("11")
        self.bid(auction, self.durham, 20)
        with self.assertRaisesMessage(open_auctions.BidError, "can't be lowered"):
            self.bid(auction, self.durham, 15, minutes=1)
        raised = self.bid(auction, self.durham, 21, minutes=2)
        self.assertEqual(raised["your_max"], Decimal("21"))
        self.assertEqual(raised["price"], Decimal("11"))

    def test_whole_points_only_for_major_league_bids(self):
        auction = self._auction("11")
        with self.assertRaisesMessage(open_auctions.BidError, "whole points"):
            self.bid(auction, self.durham, "11.5")
        with self.assertRaisesMessage(open_auctions.BidError, "between 9.9 and 11"):
            self.bid(auction, self.durham, "10")

    def test_late_bid_adds_24_hours(self):
        auction = self._auction("11", hours_left=5)
        before = auction.closes
        self.bid(auction, self.durham, 11)
        auction.refresh_from_db()
        self.assertEqual(auction.closes, before + datetime.timedelta(hours=24))

    def test_early_bid_does_not_extend(self):
        auction = self._auction("11", hours_left=48)
        before = auction.closes
        self.bid(auction, self.durham, 11)
        auction.refresh_from_db()
        self.assertEqual(auction.closes, before)

    def test_not_open_yet_and_closed(self):
        auction = self._auction("11")
        Auction.objects.filter(pk=auction.pk).update(opens=now() + datetime.timedelta(hours=3))
        with self.assertRaisesMessage(open_auctions.BidError, "Bidding opens"):
            self.bid(auction, self.durham, 11)
        Auction.objects.filter(pk=auction.pk).update(opens=None, closes=now() - datetime.timedelta(minutes=1))
        with self.assertRaisesMessage(open_auctions.BidError, "ended"):
            self.bid(auction, self.durham, 11)

    def test_paused_bidding(self):
        LeagueSettings.objects.filter(pk=1).update(bidding_paused=True)
        auction = self._auction("11")
        with self.assertRaisesMessage(open_auctions.BidError, "paused"):
            self.bid(auction, self.durham, 11)


class MinorLeagueBidTests(OpenAuctionTestCase):
    def test_minor_league_bids_need_a_minimum_under_11(self):
        auction = self._auction("11")
        with self.assertRaisesMessage(open_auctions.BidError, "major-league bids only"):
            self.bid(auction, self.durham, "0.5")

    def test_guaranteed_bid_beats_minor_league_bid(self):
        auction = self._auction("0.1")
        first = self.bid(auction, self.durham, "9.9")
        self.assertEqual(first["price"], Decimal("0.1"))
        second = self.bid(auction, self.gmbh, "11", minutes=1)
        self.assertTrue(second["leading"])
        self.assertEqual(second["price"], Decimal("11"))

    def test_minor_league_bids_go_in_tenths(self):
        auction = self._auction("0.1")
        with self.assertRaisesMessage(open_auctions.BidError, "tenths"):
            self.bid(auction, self.durham, "0.15")
        self.bid(auction, self.durham, "0.3")
        self.bid(auction, self.gmbh, "0.2", minutes=1)
        self.assertEqual(self.state(auction)["price"], Decimal("0.3"))
        self.assertEqual(self.state(auction)["next_minimum"], Decimal("0.4"))

    def test_three_minor_league_contracts_at_most(self):
        for index in range(3):
            other = Player.objects.create(mlb_id=f"91000{index}", name=f"Minor {index}")
            proposal = TransactionProposal.objects.create(
                kind="auction_result",
                originating_team=self.durham,
                contract_terms={"minor_league_contract": True},
            )
            Auction.objects.create(
                player=other,
                closes=now() - datetime.timedelta(days=1),
                open_bidding=True,
                bid_unit=Auction.POINTS,
                auction_kind=Auction.OFFSEASON,
                resulting_proposal=proposal,
                active=False,
            )
        auction = self._auction("0.1")
        with self.assertRaisesMessage(open_auctions.BidError, "three minor-league contracts"):
            self.bid(auction, self.durham, "0.5")
        # A major-league bid is still fine.
        self.bid(auction, self.durham, "11")


class IfaBidTests(OpenAuctionTestCase):
    def test_ifa_bids_are_dollars_within_the_pool(self):
        auction = self._auction("250000", unit=Auction.DOLLARS, kind=Auction.IFA, increment=Decimal("100000"))
        with self.assertRaisesMessage(open_auctions.BidError, "IFA pool space"):
            self.bid(auction, self.durham, 4_500_000)
        self.bid(auction, self.durham, 1_000_000)
        result = self.bid(auction, self.gmbh, 500_000, minutes=1)
        self.assertEqual(result["price"], Decimal("600000"))
        with self.assertRaisesMessage(open_auctions.BidError, "$700,000"):
            self.bid(auction, self.quails, 650_000, minutes=2)

    def test_ifa_close_files_an_ifa_signing(self):
        auction = self._auction("250000", unit=Auction.DOLLARS, kind=Auction.IFA, increment=Decimal("100000"))
        self.bid(auction, self.durham, 1_000_000)
        self.bid(auction, self.gmbh, 500_000, minutes=1)
        Auction.objects.filter(pk=auction.pk).update(closes=now() - datetime.timedelta(minutes=1))
        call_command("process_expired_auctions")
        auction.refresh_from_db()
        proposal = auction.resulting_proposal
        self.assertEqual(proposal.kind, "ifa_signing")
        self.assertEqual(proposal.originating_team, self.durham)
        self.assertEqual(proposal.contract_terms["total"], 600_000)
        self.assertEqual(proposal.status, TransactionProposal.PROPOSED)


class ClosingTests(OpenAuctionTestCase):
    def _expire(self, auction):
        Auction.objects.filter(pk=auction.pk).update(closes=now() - datetime.timedelta(minutes=1))
        auction.refresh_from_db()
        auction._bid_cache = None

    def test_high_bidder_wins_at_the_proxy_price(self):
        auction = self._auction("25")
        self.bid(auction, self.durham, 100)
        self.bid(auction, self.gmbh, 60, minutes=1)
        self._expire(auction)
        call_command("process_expired_auctions")
        auction.refresh_from_db()
        proposal = auction.resulting_proposal
        self.assertFalse(auction.active)
        self.assertEqual(proposal.kind, "auction_result")
        self.assertEqual(proposal.status, TransactionProposal.PROPOSED)
        self.assertEqual(proposal.originating_team, self.durham)
        self.assertEqual(proposal.contract_terms["points"], 61)
        self.assertEqual(proposal.contract_terms["max_bid"], 100)
        self.assertFalse(proposal.contract_terms["minor_league_contract"])
        self.assertIn("Tobacconists at 61 pts", auction.result_note)

    def test_minor_league_win_is_marked(self):
        auction = self._auction("0.1")
        self.bid(auction, self.durham, "2.5")
        self._expire(auction)
        proposal, _note = close_open_auction(auction)
        self.assertTrue(proposal.contract_terms["minor_league_contract"])
        self.assertEqual(proposal.contract_terms["points"], 0.1)

    def test_nominator_wins_at_the_minimum_with_no_bids(self):
        auction = self._auction("25")
        PlayerNomination.objects.create(auction=auction, nominating_team=self.quails)
        self._expire(auction)
        proposal, note = close_open_auction(auction)
        self.assertEqual(proposal.originating_team, self.quails)
        self.assertEqual(proposal.contract_terms["points"], 25)
        self.assertTrue(proposal.contract_terms["won_as_nominator"])
        self.assertIn("nominator", note)

    def test_qualifying_offer_player_with_no_bids_stays(self):
        auction = self._auction("76", holding_team=self.gmbh, holding_status=Auction.QUALIFYING_OFFER)
        self._expire(auction)
        proposal, note = close_open_auction(auction)
        self.assertIsNone(proposal)
        auction.refresh_from_db()
        self.assertFalse(auction.active)
        self.assertIn("stays with GmbH", note)

    def test_unsigned_with_no_bids_and_no_nominator(self):
        auction = self._auction("11")
        self._expire(auction)
        proposal, note = close_open_auction(auction)
        self.assertIsNone(proposal)
        self.assertIn("unsigned", note)


class NominationTests(OpenAuctionTestCase):
    def test_offseason_nomination_posts_tomorrow_at_3pm_with_the_calendar_minimum(self):
        tomorrow = (now() + datetime.timedelta(days=1)).date()
        AuctionMinimum.objects.create(kind=AuctionMinimum.OFFSEASON, starts=tomorrow - datetime.timedelta(days=30), minimum=Decimal("76"))
        auction = auctions.nominate_player(self.durham, self.player, "fa")
        self.assertTrue(auction.open_bidding)
        self.assertEqual(auction.opens.astimezone(ET).date(), tomorrow)
        self.assertEqual(auction.opens.astimezone(ET).hour, 15)
        self.assertEqual(auction.closes - auction.opens, datetime.timedelta(days=3))
        self.assertEqual(auction.opening_bid, Decimal("76"))
        self.assertEqual(PlayerNomination.objects.get(auction=auction).nominating_team, self.durham)
        with self.assertRaisesMessage(auctions.NominationError, "already on an auction"):
            auctions.nominate_player(self.gmbh, self.player, "fa")

    def test_no_minimum_set_yet(self):
        AuctionMinimum.objects.all().delete()
        with self.assertRaisesMessage(auctions.NominationError, "minimum bid for that date"):
            auctions.nominate_player(self.durham, self.player, "fa")

    def test_offseason_nominations_closed(self):
        LeagueSettings.objects.filter(pk=1).update(offseason_auctions_open=False)
        AuctionMinimum.objects.create(kind=AuctionMinimum.OFFSEASON, starts=datetime.date(2020, 1, 1), minimum=Decimal("11"))
        with self.assertRaises(auctions.NominationError):
            auctions.nominate_player(self.durham, self.player, "fa")

    def test_daily_cap_pushes_to_the_next_day(self):
        LeagueSettings.objects.filter(pk=1).update(auction_posts_per_day=1)
        AuctionMinimum.objects.create(kind=AuctionMinimum.OFFSEASON, starts=datetime.date(2020, 1, 1), minimum=Decimal("11"))
        first = auctions.nominate_player(self.durham, self.player, "fa")
        other = Player.objects.create(mlb_id="900002", name="Second Guy", has_appeared_in_majors=True)
        second = auctions.nominate_player(self.durham, other, "fa")
        self.assertEqual(second.opens - first.opens, datetime.timedelta(days=1))

    def test_seeded_calendar(self):
        # The migration seeds the January drops and minor-league contracts.
        self.assertEqual(AuctionMinimum.in_effect("offseason", datetime.date(2027, 1, 20)).minimum, Decimal("25"))
        self.assertEqual(AuctionMinimum.in_effect("offseason", datetime.date(2027, 1, 30)).minimum, Decimal("11"))
        self.assertEqual(AuctionMinimum.in_effect("offseason", datetime.date(2027, 2, 16)).minimum, Decimal("0.1"))
        self.assertIsNone(AuctionMinimum.in_effect("offseason", datetime.date(2027, 1, 5)))


class PageAndApiTests(OpenAuctionTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(email="dur@example.com", password="x")
        owner = Owner.objects.create(name="Durham", email="dur@example.com", user=self.user)
        self.durham.owners.add(owner)
        self.client = Client()
        self.client.force_login(self.user)

    def test_bid_api_and_page(self):
        auction = self._auction("25")
        response = self.client.get(f"/api/v1/auctions/bid/{auction.pk}/?bid=40").json()
        self.assertTrue(response["success"], response)
        self.assertTrue(response["leading"])
        again = self.client.get(f"/api/v1/auctions/bid/{auction.pk}/?bid=45").json()
        self.assertTrue(again["success"], again)
        page = self.client.get("/auctions/")
        self.assertContains(page, "Free agents (points)")
        self.assertContains(page, "Leading")
        self.assertContains(page, "max 45 pts")

    def test_post_auction_command(self):
        call_command(
            "post_auction",
            "--player", self.player.mlb_id,
            "--minimum", "286",
            "--holding-team", "GMB",
            "--status", "qo",
            "--opens", "2027-01-04 15:00",
        )
        auction = Auction.objects.get(player=self.player)
        self.assertEqual(auction.opening_bid, Decimal("286"))
        self.assertEqual(auction.holding_team, self.gmbh)
        self.assertEqual(auction.opens.astimezone(ET).hour, 15)
        self.assertEqual(auction.closes - auction.opens, datetime.timedelta(days=3))


class NominatorPrivacyTests(PageAndApiTests):
    def test_nominations_page_hides_other_clubs_offseason_nominations(self):
        AuctionMinimum.objects.create(kind=AuctionMinimum.OFFSEASON, starts=datetime.date(2020, 1, 1), minimum=Decimal("11"))
        auctions.nominate_player(self.gmbh, self.player, "fa")
        page = self.client.get("/nominations/")
        self.assertNotContains(page, "GmbH")
        mine = Player.objects.create(mlb_id="900003", name="Mine Guy", has_appeared_in_majors=True)
        auctions.nominate_player(self.durham, mine, "fa")
        page = self.client.get("/nominations/")
        self.assertContains(page, "Your offseason and IFA nominations")
        self.assertContains(page, "Mine Guy")


class StaffOnlyTests(OpenAuctionTestCase):
    """Until directors open them, the site's auctions are for staff testing only."""

    def setUp(self):
        super().setUp()
        LeagueSettings.objects.filter(pk=1).update(site_auctions_public=False)
        self.user = User.objects.create_user(email="club@example.com", password="x")
        owner = Owner.objects.create(name="Club", email="club@example.com", user=self.user)
        self.durham.owners.add(owner)
        self.staff = User.objects.create_user(email="lo@example.com", password="x", is_staff=True)
        self.auction = self._auction("25")

    def test_clubs_get_404_and_no_links(self):
        client = Client()
        client.force_login(self.user)
        self.assertEqual(client.get("/auctions/").status_code, 404)
        self.assertEqual(client.get("/nominations/").status_code, 404)
        self.assertEqual(client.get(f"/api/v1/auctions/bid/{self.auction.pk}/?bid=40").status_code, 404)
        self.assertEqual(client.post(f"/api/v1/players/{self.player.mlb_id}/nominate/?kind=fa").status_code, 404)
        home = client.get("/")
        self.assertNotContains(home, 'href="/auctions/"')
        self.assertNotContains(home, 'href="/nominations/"')
        self.assertContains(home, "Auctions run in the Google sheet.")
        self.assertContains(home, "(Google sheet)")
        player = client.get(f"/players/{self.player.mlb_id}/")
        self.assertNotContains(player, "Nominate for FA")

    def test_staff_still_see_them(self):
        client = Client()
        client.force_login(self.staff)
        self.assertEqual(client.get("/auctions/").status_code, 200)
        home = client.get("/")
        self.assertContains(home, 'href="/auctions/"')
        self.assertContains(home, "(beta) Live Auctions")

    def test_mcp_tools_refuse_clubs(self):
        from npl.mcp_app import filings

        class Token:
            allows_write = True

        token = Token()
        token.user = self.user
        token.user_id = self.user.id
        from unittest import mock

        with mock.patch.object(filings, "get_current_token", return_value=token):
            result = filings.place_auction_bid(self.auction.pk, "40")
            self.assertIn("Google sheet", result["error"])
            result = filings.nominate_free_agent(self.player.mlb_id)
            self.assertIn("Google sheet", result["error"])

    def test_switch_opens_them_to_clubs(self):
        LeagueSettings.objects.filter(pk=1).update(site_auctions_public=True)
        client = Client()
        client.force_login(self.user)
        self.assertEqual(client.get("/auctions/").status_code, 200)
        self.assertTrue(auctions.site_auctions_visible(self.user))
        player = client.get(f"/players/{self.player.mlb_id}/")
        self.assertNotContains(player, "Nominate for FA")
        search = client.get("/players/search/?name=Free")
        self.assertNotContains(search, 'data-kind="fa"')
