"""Offseason and IFA auctions with open bidding.

NPL Rules 2.5, 6.2 and 7.2.4, as the league ran them in the 2025-26 sheet:

- Every club sees the current price, never who holds it (2.5.2).
- A bid is a maximum. The site bids for the leader only as high as it takes
  to beat the next-best maximum by one increment (the sheet's "current top
  bid" vs. "current max bid"). Equal maximums go to the club that got there
  first, because there are no tying bids (6.2.2).
- A club may raise its own maximum at any time. Bids are irrevocable, so it
  can never lower one (7.2.1).
- A new bid has to be at least one increment over the current price.
- An auction runs ``auction_length_days`` from its posting time. A bid
  placed with ``auction_extension_hours`` or less left adds that many
  hours to whatever time was left (7.2.4.2).
- Points: major-league bids are whole numbers from 11 up. A minor-league
  contract bid is 0.1 to 9.9 in tenths, only in auctions that posted with a
  minimum under 11, and a club signs at most three per offseason (7.2.1,
  7.2.6.2). A guaranteed bid always beats a minor-league one.
- IFA bids are whole dollars, limited by the club's cash and IFA pool.
- With no bids, the nominator wins at the minimum (7.2.4.1). A QO, player
  option or opt-out player with no bids stays with his club (5.7.2).
"""

import datetime
from decimal import ROUND_DOWN, Decimal, InvalidOperation

import pytz
from django.db import transaction
from django.utils import timezone

from npl import models

EASTERN = pytz.timezone("US/Eastern")
MLB_MINIMUM = Decimal("11")
MLC_MAXIMUM = Decimal("9.9")
TENTH = Decimal("0.1")
MLC_LIMIT = 3

# Points raise by price, read off the 2026 completed-auction sheet: 1 point
# below 75, 5 points from 75, 10 points from 200. Minor-league bids rise by 0.1.
POINT_INCREMENTS = (
    (Decimal("200"), Decimal("10")),
    (Decimal("75"), Decimal("5")),
    (MLB_MINIMUM, Decimal("1")),
)


class BidError(Exception):
    pass


def now_eastern():
    return datetime.datetime.now(EASTERN)


def is_points(auction):
    return auction.bid_unit == models.Auction.POINTS


def is_mlc(value):
    return value < MLB_MINIMUM


def increment_at(auction, price):
    if auction.increment:
        return Decimal(auction.increment)
    if not is_points(auction):
        return Decimal("1")
    if is_mlc(price):
        return TENTH
    for floor, step in POINT_INCREMENTS:
        if price >= floor:
            return step
    return Decimal("1")


def opening(auction):
    if auction.opening_bid is not None:
        return Decimal(auction.opening_bid)
    return Decimal(auction.min_bid or 1)


def ranked_bids(auction):
    bids = [bid for bid in auction._bids()]
    far_future = timezone.now() + datetime.timedelta(days=36500)
    bids.sort(key=lambda bid: (-bid.value(), bid.max_reached_at or bid.created or far_future, bid.pk))
    return bids


def standing(auction):
    """The leader, the price he pays now, and the least a new bid can be."""
    bids = ranked_bids(auction)
    floor = opening(auction)
    if not bids:
        return {"leader": None, "leader_bid": None, "price": None, "next_minimum": floor, "bids": 0}
    top = bids[0]
    top_value = top.value()
    if len(bids) == 1:
        price = floor
    else:
        second = bids[1].value()
        if second == top_value:
            price = top_value
        else:
            price = second + increment_at(auction, second)
    if is_points(auction) and not is_mlc(top_value):
        price = max(price, MLB_MINIMUM)
    price = min(max(price, floor), top_value)
    next_minimum = price + increment_at(auction, price)
    if is_points(auction) and MLC_MAXIMUM < next_minimum < MLB_MINIMUM:
        next_minimum = MLB_MINIMUM
    return {
        "leader": top.team,
        "leader_bid": top,
        "price": price,
        "next_minimum": next_minimum,
        "bids": len(bids),
    }


def parse_amount(auction, raw):
    try:
        amount = Decimal(str(raw).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, ValueError):
        raise BidError("Enter a bid as a number.")
    if amount <= 0:
        raise BidError("A bid has to be more than zero.")
    if is_points(auction):
        if is_mlc(amount):
            if amount > MLC_MAXIMUM:
                raise BidError("Bids between 9.9 and 11 points are not allowed. Major-league bids start at 11.")
            if amount != amount.quantize(TENTH, rounding=ROUND_DOWN):
                raise BidError("Minor-league bids go in tenths of a point, such as 0.1, 3 or 7.7.")
            if opening(auction) >= MLB_MINIMUM:
                raise BidError("This auction takes major-league bids only, 11 points or more.")
        elif amount != amount.to_integral_value():
            raise BidError("Major-league bids are whole points, such as 11, 48 or 173.")
    elif amount != amount.to_integral_value():
        raise BidError("IFA bids are whole dollars.")
    return amount


def mlc_signings(team, year=None):
    """Minor-league contracts the club has won in this offseason's points auctions."""
    year = year or models.LeagueSettings.year()
    won = 0
    closed = models.Auction.objects.filter(
        open_bidding=True,
        bid_unit=models.Auction.POINTS,
        resulting_proposal__originating_team=team,
        closes__year__in=[year - 1, year],
    ).select_related("resulting_proposal")
    for auction in closed:
        terms = auction.resulting_proposal.contract_terms or {}
        if terms.get("minor_league_contract"):
            won += 1
    return won


def _check_money(team, amount):
    if team.cash is not None and amount > team.cash:
        raise BidError(f"That is more than your cash on hand (${team.cash:,}).")
    if team.ifa is not None and amount > team.ifa:
        raise BidError(f"That is more than your IFA pool space (${team.ifa:,}).")


class _Refused(BidError):
    def __init__(self, message, auction_id, amount):
        super().__init__(message)
        self.auction_id = auction_id
        self.amount = amount


def place_bid(auction_id, team, raw_amount, when=None):
    """Record a club's bid. Returns the new standing for that club.

    A refused bid is logged too, so directors can see what a club tried.
    """
    try:
        return _place_bid(auction_id, team, raw_amount, when)
    except _Refused as refused:
        models.AuctionBidLog.objects.create(
            auction_id=refused.auction_id,
            team=team,
            amount=refused.amount,
            accepted=False,
            message=str(refused)[:255],
        )
        raise BidError(str(refused))


def _place_bid(auction_id, team, raw_amount, when=None):
    when = when or now_eastern()
    if models.LeagueSettings.bidding_is_paused():
        raise BidError("Bidding is paused.")
    if not team.can_transact:
        raise BidError("Your club cannot transact right now.")
    with transaction.atomic():
        auction = models.Auction.objects.select_for_update(of=("self",)).select_related("player").get(pk=auction_id)
        if not auction.open_bidding:
            raise BidError("This auction does not take open bids.")
        if not auction.active or auction.resulting_proposal_id:
            raise BidError("This auction is closed.")
        if auction.opens and auction.opens > when:
            raise BidError(f"Bidding opens {format_time(auction.opens)}.")
        if auction.closes <= when:
            raise BidError("Bidding for this auction has ended.")
        amount = parse_amount(auction, raw_amount)
        state = standing(auction)
        mine = next((bid for bid in auction._bids() if bid.team_id == team.id), None)
        leading = state["leader"] is not None and state["leader"].id == team.id

        def refuse(message):
            return _Refused(message, auction.pk, amount)

        if mine is not None and amount <= mine.value():
            raise refuse(f"Bids can't be lowered or repeated. Your maximum is {format_amount(auction, mine.value())}.")
        if not leading and amount < state["next_minimum"]:
            raise refuse(f"The least you can bid now is {format_amount(auction, state['next_minimum'])}.")
        if is_points(auction) and is_mlc(amount) and mine is None and mlc_signings(team) >= MLC_LIMIT:
            raise refuse("Your club has already signed three minor-league contracts this offseason.")
        if not is_points(auction):
            try:
                _check_money(team, amount)
            except BidError as error:
                raise refuse(str(error))

        if mine is None:
            mine = models.MLBAuctionBid(auction=auction, team=team)
        if is_points(auction):
            mine.max_bid_decimal = amount
            mine.max_bid = int(amount)
        else:
            mine.max_bid_decimal = None
            mine.max_bid = int(amount)
        mine.max_reached_at = when
        mine.save()

        extension = datetime.timedelta(hours=settings_row().auction_extension_hours)
        if extension and auction.closes - when <= extension:
            auction.closes = auction.closes + extension
            auction.save(update_fields=["closes", "last_modified"])
        auction._bid_cache = None
        after = standing(auction)
        models.AuctionBidLog.objects.create(
            auction=auction,
            team=team,
            amount=amount,
            accepted=True,
            price_after=after["price"],
            closes_after=auction.closes,
        )
    return {
        "auction": auction,
        "your_max": amount,
        "price": after["price"],
        "leading": after["leader"] is not None and after["leader"].id == team.id,
        "next_minimum": after["next_minimum"],
        "closes": auction.closes,
    }


def settings_row():
    return models.LeagueSettings.load()


def format_amount(auction, value):
    if value is None:
        return "—"
    value = Decimal(value)
    if is_points(auction):
        if is_mlc(value):
            return f"{value.quantize(TENTH)} pts (MiLB)"
        return f"{int(value)} pts"
    return f"${int(value):,}"


def format_time(moment):
    return moment.astimezone(EASTERN).strftime("%a %b %-d, %-I:%M %p ET")


# --- Posting -------------------------------------------------------------


def minimum_for(kind, day):
    return models.AuctionMinimum.in_effect(kind, day)


def next_posting_time(kind, when=None):
    """The next posting slot: the posting hour, the day after a nomination.

    Weekends are skipped when the league settings say so, and a full day
    (``auction_posts_per_day``) pushes the posting to the next day.
    """
    when = (when or now_eastern()).astimezone(EASTERN)
    row = settings_row()
    day = when.date() + datetime.timedelta(days=1)
    for _ in range(60):
        if not row.auction_post_weekends and day.weekday() >= 5:
            day += datetime.timedelta(days=1)
            continue
        slot = EASTERN.localize(datetime.datetime.combine(day, datetime.time(row.auction_post_hour)))
        if row.auction_posts_per_day:
            posted = models.Auction.objects.filter(
                open_bidding=True,
                opens__gte=slot - datetime.timedelta(hours=1),
                opens__lt=slot + datetime.timedelta(hours=1),
            ).count()
            if posted >= row.auction_posts_per_day:
                day += datetime.timedelta(days=1)
                continue
        return slot
    raise BidError("No posting day is free in the next two months.")


def post_auction(player, kind, opens, minimum=None, increment=None, holding_team=None, holding_status="", nominating_team=None):
    """Put a player up for open bidding. ``kind`` is ``offseason`` or ``ifa``."""
    row = settings_row()
    opens = opens.astimezone(EASTERN)
    period = minimum_for(kind, opens.date())
    if minimum is None:
        if period is None:
            raise BidError(
                "The directors have not set the minimum bid for that date yet, so this player can't be posted."
            )
        minimum = period.minimum
    if increment is None and period is not None and kind == models.AuctionMinimum.IFA:
        increment = period.increment
    minimum = Decimal(minimum)
    closes = opens + datetime.timedelta(days=row.auction_length_days)
    if kind == models.AuctionMinimum.IFA:
        auction_kind, unit = models.Auction.IFA, models.Auction.DOLLARS
    else:
        auction_kind, unit = models.Auction.OFFSEASON, models.Auction.POINTS
    with transaction.atomic():
        auction = models.Auction.objects.create(
            player=player,
            opens=opens,
            closes=closes,
            original_closes=closes,
            is_nomination=False,
            open_bidding=True,
            min_bid=max(int(minimum), 1),
            opening_bid=minimum,
            increment=increment,
            auction_kind=auction_kind,
            bid_unit=unit,
            holding_team=holding_team,
            holding_status=holding_status or "",
            active=True,
        )
        if nominating_team is not None:
            models.PlayerNomination.objects.create(auction=auction, nominating_team=nominating_team)
    return auction


# --- Closing -------------------------------------------------------------


def result_for(auction):
    """Who wins a closed open auction, and for how much.

    Returns ``(team, amount, how)`` where ``how`` is ``bid``, ``nominator``,
    ``stays`` (QO/option/opt-out kept by his club) or ``unsigned``.
    """
    state = standing(auction)
    if state["leader"] is not None:
        return state["leader"], state["price"], "bid"
    if auction.holding_team_id:
        return auction.holding_team, None, "stays"
    nomination = models.PlayerNomination.objects.filter(auction=auction).select_related("nominating_team").first()
    if nomination is not None:
        return nomination.nominating_team, opening(auction), "nominator"
    return None, None, "unsigned"
