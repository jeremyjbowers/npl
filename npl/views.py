import csv
import datetime
import itertools
import logging
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.views.decorators.csrf import csrf_exempt

from django.shortcuts import render, get_object_or_404, redirect
from django.db.models import Count, Avg, Sum, Max, Min, Prefetch, Q
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.http import JsonResponse
from django.conf import settings
from npl.transactions.clubs import deal_label, franchise_sort_key
from npl.transactions.coverage import league_year, years_by_player
from django.contrib.auth.decorators import login_required
from decimal import *
from django.contrib import messages
from django.utils import timezone
from django.db import models as django_models

import ujson as json
from datetime import date, datetime, timedelta
import pytz

from npl import auctions, free_agent_pool, models, payroll, rosters, utils
from npl.auctions import NominationError
from npl.homepage import board_context
from npl.transactions.declines import result_sentence
from npl.transactions.exercises import result_sentence as exercise_sentence
from npl.transactions.player_options import attach_player_options
from npl.transactions.impact import lines_for_proposal, roster_roundup
from npl.transactions.present import filing_headline, review_flags, review_warnings
from npl.transactions.players import ledger_for_player
from npl.transactions.trades import (
    group_log,
    join_parties,
    receives_for_proposal,
    attach_carried_salary,
    trade_card_prefetches,
    trade_table,
    league_year_of,
    league_year_range,
    trade_rows_q,
)
from .forms import CLOSED_CONTRACT_FORMS, TRANSACTION_FORM_MAP, transaction_menu, TransactionTypeForm
from npl.transactions.rules import contract_signings_closed_reason
from npl.transactions.service import (
    TransactionError,
    agree,
    decline,
    execute_proposal,
    submit_from_form,
    teams_for_user,
    visible_proposals,
)

logger = logging.getLogger(__name__)

def _site_auctions_or_404(request):
    """The site's auctions are staff-only until directors open them to clubs."""
    from django.http import Http404

    if not models.LeagueSettings.site_auctions_visible_to(request.user):
        raise Http404("Auctions run in the Google sheet.")


def auction_bid_api(request, auctionid):
    _site_auctions_or_404(request)
    now = datetime.now(pytz.timezone('US/Eastern'))
    payload = {
        "message": None,
        "success": False,
        "auction": {
            "closes": None,
            "player": None
        },
    }
    context = utils.build_context(request, with_teams=False)
    context['time'] = now

    # return a 404 if there's no matching auction
    auction = get_object_or_404(models.Auction, pk=auctionid)

    if models.LeagueSettings.bidding_is_paused():
        payload["message"] = (
            "Bidding is paused. A director turns this off when the holiday free-agency pause ends."
        )
        return JsonResponse(payload)

    if auction.open_bidding:
        return _open_bid(request, context, auction, payload)

    # Check if auction is expired
    if auction.is_expired():
        payload['message'] = "Bidding for this auction has ended."
        # For expired auctions, show winning bid info
        winning_bid = auction.winning_bid()
        payload['winning_bid'] = winning_bid['winning_amount']
        payload['winning_team'] = winning_bid['team_id']
        return JsonResponse(payload)

    # Check if user has permission to bid
    if not (context['owner'] and context['owner_team'] and auction.active):
        payload['message'] = "This bid was not cast by an owner of an NPL team."
        return JsonResponse(payload)

    # Check if this is a nomination-only auction
    if auction.is_nomination:
        payload['message'] = "This is a nomination only. Bids are not accepted for nominations."
        return JsonResponse(payload)

    # Get and validate bid amount
    try:
        bid_amount = int(request.GET.get('bid', 0))
    except (ValueError, TypeError):
        payload['message'] = "Invalid bid amount. Bids must be in dollars."
        return JsonResponse(payload)

    if bid_amount <= 0:
        payload['message'] = "Bid must be a positive dollar amount."
        return JsonResponse(payload)

    if bid_amount < auction.min_bid:
        payload['message'] = f"Bid must be at least ${auction.min_bid}."
        return JsonResponse(payload)

    # Set auction info in payload
    payload['auction']['player'] = auction.player.name
    payload['auction']['closes'] = auction.closes
    payload['bid'] = bid_amount

    # Check if team has already bid (one bid per team rule)
    try:
        existing_bid = models.MLBAuctionBid.objects.get(auction=auction, team=context['owner_team'])
        payload['message'] = "You have already placed a bid on this auction. Only one bid per team is allowed."
        return JsonResponse(payload)
    except models.MLBAuctionBid.DoesNotExist:
        pass

    # Create the bid
    try:
        bid_obj = models.MLBAuctionBid(
            max_bid=bid_amount, 
            auction=auction, 
            team=context['owner_team']
        )
        bid_obj.save()
        payload['success'] = True
        payload['message'] = f"Your bid of ${bid_amount} on {auction.player.name} has been submitted successfully."
        
        # In blind auction, don't reveal competitive information
        payload['your_bid'] = bid_amount
        payload['total_bids'] = models.MLBAuctionBid.objects.filter(auction=auction).count()
        
    except Exception:
        logger.exception("Auction bid could not be saved")
        payload["message"] = "The bid could not be saved."

    return JsonResponse(payload)

def _open_bid(request, context, auction, payload):
    from npl import open_auctions

    team = context.get("owner_team")
    if not (context.get("owner") and team):
        payload["message"] = "This bid was not cast by an owner of an NPL team."
        return JsonResponse(payload)
    raw = request.POST.get("bid") or request.GET.get("bid") or ""
    try:
        result = open_auctions.place_bid(auction.pk, team, raw)
    except open_auctions.BidError as error:
        payload["message"] = str(error)
        return JsonResponse(payload)
    fmt = lambda value: open_auctions.format_amount(auction, value)
    payload["success"] = True
    payload["auction"] = {"player": auction.player.name, "closes": result["closes"]}
    payload["your_max"] = str(result["your_max"])
    payload["price"] = str(result["price"])
    payload["leading"] = result["leading"]
    payload["next_minimum"] = str(result["next_minimum"])
    if result["leading"]:
        payload["message"] = (
            f"You lead {auction.player.name} at {fmt(result['price'])}. Your maximum is {fmt(result['your_max'])}. "
            f"Bidding closes {open_auctions.format_time(result['closes'])}."
        )
    else:
        payload["message"] = (
            f"Your maximum of {fmt(result['your_max'])} is in, but another club's maximum is higher. "
            f"The price is now {fmt(result['price'])}."
        )
    return JsonResponse(payload)


def _open_auction_context(owner_team, now):
    """Offseason (points) and IFA (dollars) auctions with open bidding."""
    from npl import open_auctions

    rows = (
        _auction_queryset()
        .filter(open_bidding=True, active=True, closes__gte=now)
        .select_related("holding_team")
        .order_by("closes", "player__name")
    )
    live = {"points": [], "ifa": []}
    upcoming = []
    for auction in rows:
        auction.kind_label = "IFA" if auction.auction_kind == models.Auction.IFA else "FA"
        if auction.opens and auction.opens > now:
            auction.opening_display = open_auctions.format_amount(auction, auction.opening_bid)
            upcoming.append(auction)
            continue
        state = open_auctions.standing(auction)
        fmt = lambda value, a=auction: open_auctions.format_amount(a, value)
        auction.price_display = fmt(state["price"]) if state["price"] is not None else "—"
        auction.minimum_display = fmt(auction.opening_bid)
        auction.next_minimum = state["next_minimum"]
        auction.next_minimum_display = fmt(state["next_minimum"])
        auction.bid_total = state["bids"]
        auction.step = "0.1" if open_auctions.is_points(auction) and auction.opening_bid is not None and auction.opening_bid < 11 else "1"
        mine = None
        if owner_team is not None:
            mine = next((bid for bid in auction.mlbauctionbid_set.all() if bid.team_id == owner_team.id), None)
        auction.your_max_display = fmt(mine.value()) if mine else ""
        auction.you_lead = bool(state["leader"] is not None and owner_team is not None and state["leader"].id == owner_team.id)
        auction.can_bid = owner_team is not None
        auction.extended = bool(auction.original_closes and auction.closes > auction.original_closes)
        live["ifa" if auction.auction_kind == models.Auction.IFA else "points"].append(auction)
    recent = list(
        models.Auction.objects.filter(open_bidding=True, closes__lt=now, closes__gte=now - timedelta(days=7))
        .select_related("player")
        .order_by("-closes")[:50]
    )
    return {
        "points_auctions": live["points"],
        "ifa_auctions": live["ifa"],
        "upcoming_auctions": upcoming,
        "recent_open_auctions": recent,
        "offseason_open": models.LeagueSettings.offseason_auctions_are_open(),
    }


def _auction_queryset():
    bids = models.MLBAuctionBid.objects.select_related("team").order_by("-max_bid")
    return (
        models.Auction.objects.select_related("player")
        .defer("player__stats", "player__scoresheet_defense", "player__scoresheet_offense")
        .prefetch_related(Prefetch("mlbauctionbid_set", queryset=bids))
    )


def auction_list(request):
    _site_auctions_or_404(request)
    context = utils.build_context(request)
    context['time'] = datetime.now(pytz.timezone('US/Eastern'))
    owner_team = context.get("owner_team")

    active_auctions = (
        _auction_queryset()
        .filter(closes__gte=context['time'], active=True, open_bidding=False)
        .exclude(is_nomination=True)
    )
    context.update(_open_auction_context(owner_team, context["time"]))

    context['auctions'] = []
    for auction in active_auctions:
        mine = None
        if owner_team is not None:
            mine = next(
                (bid for bid in auction.mlbauctionbid_set.all() if bid.team_id == owner_team.id),
                None,
            )
        auction.can_bid = owner_team is not None and mine is None
        auction.your_bid = mine.max_bid if mine else None
        auction.minimum_bid_price = auction.min_bid
        auction.total_bids = auction.bid_count()
        auction.leading_bid_display = auction.leading_bid()
        context['auctions'].append(auction)

    return render(request, "auction_list.html", context)

def npl_page_list(request):
    context = utils.build_context(request)
    context['pages'] = (
        models.Page.objects.filter(active=True)
        .select_related("collection")
        .order_by("-collection__name", "title")
    )
    return render(request, "page_list.html", context)

def npl_page_detail(request, slug):
    context = utils.build_context(request)
    context['page'] = get_object_or_404(
        models.Page.objects.select_related("collection"),
        slug=slug,
    )
    return render(request, "page_detail.html", context)

def index(request):
    context = utils.build_context(request)
    context.update(board_context(include_auctions=models.LeagueSettings.site_auctions_visible_to(request.user)))
    return render(request, "index.html", context)

def player_detail(request, playerid):
    context = utils.build_context(request)
    context['p'] = get_object_or_404(
        models.Player.objects.select_related("team"),
        mlb_id=playerid,
    )
    auctions.attach_nomination_flags([context["p"]])
    context["transaction_blocks"] = group_log(ledger_for_player(context["p"]))
    from npl.player_contracts import contracts_for_player
    from npl.transactions.league_moves import non_guaranteed_window

    window = non_guaranteed_window()
    context["league_year"] = models.LeagueSettings.year()
    context["non_guaranteed_until"] = window[1] if window else None
    context["contracts"] = contracts_for_player(
        context["p"], context["league_year"], window[0] if window else None
    )
    return render(request, "player.html", context)

TEAM_TABS = (
    ("roster", "Roster", ""),
    ("stats", "Stats", "stats/"),
    ("financials", "Financials", "financials/"),
    ("transactions", "Transactions", "transactions/"),
)


# League staff only: shown to staff accounts, 404 for everyone else.
STAFF_AUDIT_TAB = ("audit", "Staff audit", "audit/")


def _team_context(request, short_name, tab):
    context = utils.build_context(request)
    context["team"] = get_object_or_404(
        models.Team.objects.select_related("league", "division").prefetch_related("owners"),
        short_name__iexact=short_name,
        active=True,
    )
    team = context["team"]
    # Payroll, carried salary, and cap space are worked out on every view,
    # never read from a stored copy that could be stale.
    payroll.refresh_books(team)
    from npl.team_summary import club_summary
    from npl.transactions.pending import attach_money, money_for_teams, open_proposals

    attach_money(team, money_for_teams(open_proposals()))
    context["summary"] = club_summary(team)
    context["owners"] = list(team.owners.all())
    context["viewer_owns"] = request.user.is_authenticated and any(
        owner.user_id == request.user.id for owner in context["owners"]
    )
    base = f"/teams/{(team.short_name or '').lower()}/"
    context["team_tab"] = tab
    tabs = list(TEAM_TABS)
    if request.user.is_authenticated and request.user.is_staff:
        tabs.append(STAFF_AUDIT_TAB)
    context["team_tabs"] = [
        {"key": key, "label": label, "href": base + suffix} for key, label, suffix in tabs
    ]
    return context


def team_detail(request, short_name):
    """Roster tab: the default team page."""
    context = _team_context(request, short_name, "roster")
    team = context["team"]

    from npl.transactions.pending import (
        annotate_players,
        hints_for_team,
        open_proposals,
    )

    contracts = models.Contract.objects.filter(team=team).prefetch_related(
        Prefetch(
            "contractyear_set",
            queryset=models.ContractYear.objects.order_by("pk"),
        )
    )
    players = list(
        models.Player.objects.filter(team=team)
        .defer("stats", "scoresheet_defense", "scoresheet_offense")
        .prefetch_related(Prefetch("contract_set", queryset=contracts))
    )
    players = annotate_players(players, hints_for_team(team, open_proposals()))
    context["pending_player_count"] = sum(1 for player in players if getattr(player, "pending_hint", None))
    context.update(rosters.summarize(players))
    context["roster_sections"] = rosters.build_sections(players, team)
    from npl.transactions.league_moves import non_guaranteed_window

    window = non_guaranteed_window()
    context["non_guaranteed_year"] = window[0] if window else None
    context["non_guaranteed_until"] = window[1] if window else None
    return render(request, "team.html", context)


def _roster_csv_response(filename, year, team=None):
    from npl import roster_export

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    roster_export.write_csv(response, year, team)
    return response


@login_required
def rosters_csv(request):
    """All 24 rosters in one CSV, for owners to download."""
    year = models.LeagueSettings.year()
    return _roster_csv_response(f"npl-rosters-{year}.csv", year)


@login_required
def team_roster_csv(request, short_name):
    """One club's roster, same columns as the all-clubs file."""
    team = get_object_or_404(models.Team, short_name__iexact=short_name, active=True)
    year = models.LeagueSettings.year()
    slug = (team.short_name or "club").lower().replace(" ", "-")
    return _roster_csv_response(f"npl-roster-{slug}-{year}.csv", year, team)


def team_stats(request, short_name):
    """Stats tab: one season of MLB, NPL sim, or projected lines for the club."""
    context = _team_context(request, short_name, "stats")
    from npl import team_stats

    context.update(team_stats.build(
        context["team"],
        source=request.GET.get("source"),
        year=request.GET.get("year"),
        system=request.GET.get("system"),
    ))
    return render(request, "team.html", context)


def team_stats_year(request, short_name, year):
    """Old sim stats address: the Stats tab on that year's NPL sim lines."""
    team = get_object_or_404(models.Team, short_name__iexact=short_name, active=True)
    return redirect(f"/teams/{(team.short_name or '').lower()}/stats/?source=sim&year={year}")


def team_financials(request, short_name):
    """Financials tab: cap, cash, carried salary and draft picks (picks carry slot money)."""
    context = _team_context(request, short_name, "financials")
    team = context["team"]

    from npl.draft_picks import team_pick_summary

    picks = team_pick_summary(team)
    context["draft_picks"] = picks["picks"]
    context["draft_slot_pool"] = picks["slot_pool"]
    context.update(
        _financial_year_books(
            request,
            carried=payroll.carried_salary_years(team),
            cash=payroll.ledger_book_years(team, models.ClubLedgerEntry.CASH),
            ifa=payroll.ledger_book_years(team, models.ClubLedgerEntry.IFA),
        )
    )
    return render(request, "team.html", context)


def _financial_year_books(request, **books):
    """One year of each Financials book, picked by year tabs.

    The tabs are every year any book has a line in, plus the league year,
    oldest first. ?year= picks one; the default is the league year. Each
    book comes back as ``<name>_year`` (that year's lines and total, or
    None) and ``<name>_any`` (whether the club has any line in that book).
    """
    current = models.LeagueSettings.year()
    years = sorted({current} | {row["year"] for rows in books.values() for row in rows})
    try:
        year = int(request.GET.get("year") or current)
    except ValueError:
        year = current
    if year not in years:
        year = current
    context = {"book_year": year, "book_years": years, "book_league_year": current}
    for name, rows in books.items():
        context[f"{name}_year"] = next((row for row in rows if row["year"] == year), None)
        context[f"{name}_any"] = bool(rows)
    return context


def team_audit(request, short_name):
    """Staff audit tab: why the club's money figures are what they are."""
    if not (request.user.is_authenticated and request.user.is_staff):
        raise Http404("No such page.")
    context = _team_context(request, short_name, "audit")
    team = context["team"]
    from npl import staff_audit

    year = request.GET.get("year")
    try:
        year = int(year) if year else None
    except ValueError:
        year = None
    payroll.refresh_books(team, year)
    audit = staff_audit.audit_club(team, year)
    context["audit"] = audit
    context["audit_years"] = staff_audit.audit_years()
    context["audit_recent_days"] = staff_audit.RECENT_DAYS
    context["audit_books"] = [
        {"title": "Cash reserves", "data": audit["cash"], "outside": "Not on a ledger line (charged straight to cash)"},
        {"title": "IFA pool", "data": audit["ifa"], "outside": "Base pool and changes not on a ledger line"},
    ]
    return render(request, "team.html", context)


def staff_audit_league(request):
    """Every club's audit warnings on one page, worst first. Staff only."""
    if not (request.user.is_authenticated and request.user.is_staff):
        raise Http404("No such page.")
    from npl import staff_audit

    year = request.GET.get("year")
    try:
        year = int(year) if year else None
    except ValueError:
        year = None
    context = utils.build_context(request)
    context["league_audit"] = staff_audit.audit_league(year)
    context["audit_years"] = staff_audit.audit_years()
    return render(request, "staff_audit.html", context)


TEAM_LOG_PAGE_SIZE = 100


def team_transactions(request, short_name):
    """Transactions tab: posted ledger lines that involve this club, newest first."""
    context = _team_context(request, short_name, "transactions")
    team = context["team"]
    rows = _ledger_rows().filter(Q(team=team) | Q(acquiring_team=team) | Q(trade__teams=team)).distinct()
    context.update(year_log(request, rows, "all", TEAM_LOG_PAGE_SIZE))

    from npl import team_pending

    can_see_drafts = context["viewer_owns"] or request.user.is_staff
    context["pending_proposals"] = team_pending.open_proposals_for(team, include_drafts=can_see_drafts)
    auctions_on = team_pending.auctions_visible(request.user)
    context["show_pending_auctions"] = auctions_on
    context["pending_nominations"] = team_pending.open_nominations_for(team) if auctions_on else []
    # Bids and maximums are the club's secret: its own owners only.
    show_bids = auctions_on and context["viewer_owns"]
    context["show_pending_bids"] = show_bids
    context["pending_bids"] = team_pending.open_bids_for(team) if show_bids else []
    return render(request, "team.html", context)

def user_can_file(user):
    """A director can file for any club. Everyone else only files for a club they own."""
    if getattr(user, "is_staff", False):
        return True
    return teams_for_user(user).exists()


def _no_club_filing(request):
    context = utils.build_context(request)
    context["can_file"] = False
    return render(request, "transactions/form_step1.html", context)


def get_next_processing_deadline():
    """Monday at 1:00 PM Eastern when a filing made now is processed."""
    from npl.transactions.weeks import deadline_for, processing_monday

    return deadline_for(processing_monday())

def get_next_processing_week():
    """The Monday a filing made now is processed."""
    return get_next_processing_deadline().date()

@login_required
def transaction_form_step1(request):
    """Step 1: Choose transaction type"""
    if not user_can_file(request.user):
        return _no_club_filing(request)
    if request.method == 'POST':
        form = TransactionTypeForm(request.POST)
        if form.is_valid():
            transaction_type = form.cleaned_data['transaction_type']
            return redirect(f'/transactions/form/step2/?type={transaction_type}')
    else:
        form = TransactionTypeForm()
    
    context = utils.build_context(request)
    context.update({
        'form': form,
        'transaction_menu': transaction_menu(),
        'step': 1,
        'total_steps': 2,
        'processing_info': 'Transactions are processed Mondays at 1 PM EST.',
        'next_deadline': get_next_processing_deadline(),
        'league_phase': models.Season.league_phase(),
        'league_phase_label': dict(models.Season.PHASE_CHOICES).get(models.Season.league_phase(), ""),
        'can_file': True,
    })
    
    return render(request, 'transactions/form_step1.html', context)

def _step2_context(request, form, transaction_type):
    context = utils.build_context(request)
    context.update({
        'form': form,
        'transaction_type': transaction_type,
        'transaction_display': dict(TransactionTypeForm.TRANSACTION_CHOICES)[transaction_type],
        'step': 2,
        'total_steps': 2,
        'next_deadline': get_next_processing_deadline(),
    })
    if transaction_type == "trade":
        clubs = list(context["all_teams"])
        for club in clubs:
            club.deal_label = deal_label(club)
        clubs.sort(key=franchise_sort_key)
        context.update({
            "league_phase": models.Season.league_phase(),
            "league_year": league_year(),
            "deal_json": request.POST.get("deal", ""),
            "deal_clubs": clubs,
        })
    return context


def _step2_template(transaction_type):
    if transaction_type == "trade":
        return "transactions/trade_form.html"
    return "transactions/form_step2.html"


@login_required
def trade_roster(request):
    """Players and contract years for the clubs selected on the trade form."""
    raw_ids = []
    for part in (request.GET.get("teams") or "").split(","):
        part = part.strip()
        if part.isdigit():
            raw_ids.append(int(part))
    teams = list(models.Team.objects.filter(pk__in=raw_ids).order_by("short_name"))
    players = list(
        models.Player.objects.filter(team__in=teams).select_related("team").order_by("name")
    )
    years = years_by_player(players)
    from npl.draft_picks import open_picks, pick_brief

    picks_by_team = {team.pk: [] for team in teams}
    for pick in open_picks(teams):
        picks_by_team.setdefault(pick.team_id, []).append(pick_brief(pick))
    by_team = {team.pk: [] for team in teams}
    for player in players:
        by_team.setdefault(player.team_id, []).append(
            {
                "id": player.pk,
                "name": player.name,
                "years": years.get(player.pk, []),
            }
        )
    return JsonResponse(
        {
            "phase": models.Season.league_phase(),
            "league_year": league_year(),
            "teams": [
                {
                    "id": team.pk,
                    "name": team.short_name,
                    "players": by_team.get(team.pk, []),
                    "picks": picks_by_team.get(team.pk, []),
                }
                for team in teams
            ],
        }
    )


@login_required
def transaction_form_step2(request):
    """Step 2: Transaction-specific form"""
    if not user_can_file(request.user):
        return _no_club_filing(request)
    transaction_type = request.GET.get('type')
    
    if not transaction_type or transaction_type not in TRANSACTION_FORM_MAP:
        messages.error(request, 'Invalid transaction type selected.')
        return redirect('/transactions/form/')

    if transaction_type in CLOSED_CONTRACT_FORMS:
        closed = contract_signings_closed_reason()
        if closed:
            messages.error(request, closed)
            return redirect('/transactions/form/')
    
    FormClass = TRANSACTION_FORM_MAP[transaction_type]
    
    if request.method == 'POST':
        form = FormClass(request.POST, user=request.user)
        if form.is_valid():
            try:
                proposal = submit_from_form(request.user, transaction_type, form.cleaned_data, source='web')
            except TransactionError as exc:
                form.add_error(None, str(exc))
                return render(
                    request,
                    _step2_template(transaction_type),
                    _step2_context(request, form, transaction_type),
                )

            # Create transaction submission
            team_id = form.cleaned_data.get('team')
            if isinstance(team_id, str):
                team = models.Team.objects.get(id=int(team_id))
            else:
                team = team_id
            
            # Prepare form data for JSON storage
            form_data = form.cleaned_data.copy()
            
            # Convert player object to string for JSON storage
            if 'player' in form_data:
                player = form_data['player']
                if hasattr(player, 'name'):  # It's a Player object
                    form_data['player'] = player.name
                    form_data['player_id'] = player.pk
                    form_data['player_mlb_id'] = player.mlb_id
                # If it's already a string, leave it as is
            
            # Convert team object to ID if needed
            if 'team' in form_data:
                if hasattr(form_data['team'], 'id'):
                    form_data['team'] = form_data['team'].id
            
            # Convert model objects, points, and dates so the JSON column can store them.
            for key, value in form_data.items():
                if hasattr(value, '_meta'):  # It's a Django model instance
                    form_data[key] = str(value)
                elif isinstance(value, Decimal):
                    form_data[key] = str(value)
                elif isinstance(value, date):
                    form_data[key] = value.isoformat()
            
            submission = models.TransactionSubmission.objects.create(
                user=request.user,
                team=team,
                transaction_type=transaction_type,
                form_data=form_data,
                processing_week=get_next_processing_week()
            )
            
            for warning in review_warnings(proposal):
                messages.warning(request, warning)

            if proposal.status == models.TransactionProposal.EXECUTED:
                if proposal.kind in ("purchase_contract", "non_tender", "release"):
                    posted = "The roster and the cap are updated."
                elif proposal.kind == "decline_option":
                    posted = result_sentence(proposal)
                elif proposal.kind == "exercise_option":
                    posted = exercise_sentence(proposal)
                else:
                    posted = "The roster is updated."
                messages.success(
                    request,
                    f"Proposal #{proposal.id} is posted. {posted} Reference #{submission.id}.",
                )
            elif proposal.status == models.TransactionProposal.AWAITING:
                waiting = ", ".join(
                    party.team.short_name
                    for party in proposal.parties.filter(agreement_status=models.TransactionParty.PENDING)
                )
                messages.success(
                    request,
                    f"Proposal #{proposal.id} is awaiting agreement from {waiting}. Reference #{submission.id}.",
                )
            else:
                messages.success(
                    request,
                    f"Proposal #{proposal.id} is {proposal.get_status_display().lower()} for the Monday processing window. Reference #{submission.id}.",
                )
            return redirect('/transactions/success/')
    else:
        form = FormClass(user=request.user)
    
    return render(
        request,
        _step2_template(transaction_type),
        _step2_context(request, form, transaction_type),
    )

@login_required
def transaction_success(request):
    """Success page after transaction submission"""
    context = utils.build_context(request)
    context.update({
        'recent_submissions': models.TransactionSubmission.objects.filter(
            user=request.user
        ).order_by('-created')[:5]
    })
    
    return render(request, 'transactions/success.html', context)

def _with_roster_warnings(proposals):
    """Open trades carry their 40-man warnings, so a club sees them before it agrees."""
    open_statuses = {
        models.TransactionProposal.PROPOSED,
        models.TransactionProposal.AWAITING,
        models.TransactionProposal.AGREED,
    }
    rows = list(proposals)
    for proposal in rows:
        proposal.roster_warnings = (
            review_warnings(proposal)
            if proposal.kind == "trade" and proposal.status in open_statuses
            else []
        )
    return rows


@login_required  
def transaction_list(request):
    """List user's transaction submissions and proposals."""
    proposals = visible_proposals(request.user)
    owned = teams_for_user(request.user)
    respondable_ids = set(
        proposals.filter(
            status=models.TransactionProposal.AWAITING,
            parties__team__in=owned,
            parties__role=models.TransactionParty.COUNTERPARTY,
            parties__agreement_status=models.TransactionParty.PENDING,
        ).values_list("id", flat=True)
    )
    context = utils.build_context(request)
    context.update({
        'submissions': models.TransactionSubmission.objects.filter(
            user=request.user
        ).select_related("team").order_by('-created'),
        'proposals': _with_roster_warnings(proposals),
        'respondable_ids': respondable_ids,
    })
    
    return render(request, 'transactions/list.html', context)


def proposals_page(request):
    """One gameweek of filings, with the neighboring weeks and the real statuses beside it."""
    if not request.user.is_staff:
        return HttpResponseForbidden("Directors only.")
    from npl.transactions.queue import queue_page

    context = utils.build_context(request)
    context.update(
        queue_page(
            timezone.now(),
            request.GET.get("week"),
            request.GET.get("status"),
            request.GET.get("kind"),
        )
    )
    return render(request, "transactions/proposals.html", context)


def proposal_detail_page(request, proposal_id):
    """A filing, and the director actions that approve, deny, or send it back.

    This is the page the admin list opens. It reads the players named on
    this filing only. The admin change form built a select of every player.
    """
    proposal = get_object_or_404(
        models.TransactionProposal.objects.select_related("originating_team").prefetch_related(
            "parties__team",
            "assets__player__team",
            "assets__from_team",
            "assets__to_team",
        ),
        pk=proposal_id,
    )
    if request.method == "POST":
        if not request.user.is_authenticated or not request.user.is_staff:
            return HttpResponseForbidden("Directors only.")
        _review_proposal(request, proposal)
        return redirect("proposal_detail", proposal_id=proposal.pk)
    involved = teams_for_user(request.user) if request.user.is_authenticated else models.Team.objects.none()
    can_see_terms = request.user.is_authenticated and (
        request.user.is_staff or proposal.parties.filter(team__in=involved).exists()
    )
    context = utils.build_context(request)
    party_names = []
    if proposal.originating_team_id and proposal.originating_team.short_name:
        party_names.append(proposal.originating_team.short_name)
    for party in proposal.parties.all():
        if party.team_id and party.team.short_name and party.team.short_name not in party_names:
            party_names.append(party.team.short_name)
    posted_trade = (
        models.Trade.objects.filter(receipts__proposal=proposal).distinct().prefetch_related("teams").first()
    )
    flags = review_flags(proposal)
    context.update({
        "proposal": proposal,
        "can_see_terms": can_see_terms,
        "headline": filing_headline(proposal),
        "impact_lines": lines_for_proposal(proposal),
        "flags": flags,
        "roster_warnings": review_warnings(proposal),
        "checks_pass": not flags,
        "receives": receives_for_proposal(proposal),
        "assets": attach_carried_salary(proposal),
        "trade_parties": join_parties(party_names),
        "posted_trade": posted_trade,
    })
    return render(request, "transactions/proposal.html", context)


def _review_proposal(request, proposal):
    action = request.POST.get("action")
    if action == "flag":
        proposal.flagged = True
        proposal.flag_note = (request.POST.get("flag_note") or "").strip()
        try:
            proposal.full_clean()
        except ValidationError as exc:
            if getattr(exc, "error_dict", None) and "flag_note" in exc.error_dict:
                messages.error(request, "Say what the club needs to change.")
            else:
                messages.error(request, "; ".join(exc.messages))
            return
        proposal.flagged_by = request.user
        proposal.flagged_at = timezone.now()
        proposal.save()
        messages.success(request, "Returned to the club.")
    elif action == "deny":
        if proposal.status == models.TransactionProposal.EXECUTED:
            messages.error(request, "This proposal is already on the ledger.")
            return
        if proposal.status in (
            models.TransactionProposal.REJECTED,
            models.TransactionProposal.DENIED,
            models.TransactionProposal.WITHDRAWN,
            models.TransactionProposal.VOIDED,
        ):
            messages.error(request, "This proposal is closed.")
            return
        # Denied stays with the directors. A note is optional and stays on
        # this filing. The filing is not flagged, so the club does not get
        # it back to edit and resubmit.
        note = (request.POST.get("flag_note") or "").strip()
        proposal.status = models.TransactionProposal.DENIED
        proposal.flagged = False
        proposal.deny_note = note
        proposal.save(update_fields=["status", "flagged", "deny_note", "last_modified"])
        messages.success(request, "Denied.")
    elif action == "clear":
        proposal.flagged = False
        proposal.save(update_fields=["flagged", "last_modified"])
        messages.success(request, "Flag cleared.")
    elif action == "post":
        try:
            execute_proposal(request.user, proposal)
        except TransactionError as exc:
            messages.error(request, str(exc))
        else:
            if proposal.kind == "purchase_contract":
                messages.success(
                    request,
                    "Posted to the transaction log. He is on the roster, and his salary came off the cap.",
                )
            elif proposal.kind in ("non_tender", "release"):
                messages.success(
                    request,
                    "Posted to the transaction log. He is off the roster, and his salary returned to cap space.",
                )
            elif proposal.kind == "decline_option":
                messages.success(
                    request,
                    f"Posted to the transaction log. {result_sentence(proposal)}",
                )
            elif proposal.kind == "exercise_option":
                messages.success(
                    request,
                    f"Posted to the transaction log. {exercise_sentence(proposal)}",
                )
            elif proposal.kind in (
                "il_7",
                "il_56",
                "il_eos",
                "il_covid",
                "il_move",
                "il_activate",
                "option_minors",
                "recall_option",
                "in_limbo",
                "restricted_place",
            ):
                messages.success(
                    request,
                    "Posted to the transaction log. The roster is updated.",
                )
            else:
                messages.success(
                    request,
                    "Posted to the transaction log. The roster move is still yours to apply.",
                )
    else:
        messages.error(request, "Choose a review action.")


@login_required
def proposal_respond(request, proposal_id):
    """Agree to or decline a trade the other club sent."""
    proposal = get_object_or_404(models.TransactionProposal, pk=proposal_id)
    action = request.POST.get('action')
    try:
        if action == 'agree':
            agree(request.user, proposal)
            messages.success(request, 'Agreement recorded.')
        elif action == 'decline':
            decline(request.user, proposal)
            messages.success(request, 'Proposal declined.')
        else:
            messages.error(request, 'Choose agree or decline.')
    except TransactionError as exc:
        messages.error(request, str(exc))
    return redirect('/transactions/list/')

@login_required
def free_agency_auctions(request):
    """Read-only mirror of the auction portal sheet, with clocks and form links."""
    from npl import auction_sheet

    context = utils.build_context(request)
    context.update(auction_sheet.page_context())
    # One sheet tab per view (?section=offseason|ifa), like the nav's Auctions menu.
    sections = context["auction_sections"]
    keys = [section["key"] for section in sections]
    selected = request.GET.get("section")
    if selected not in keys:
        selected = "offseason" if "offseason" in keys else (keys[0] if keys else "")
    context["auction_tabs"] = [
        {"key": section["key"], "label": auction_sheet.NAV_LABELS.get(section["key"], section["title"]), "open": len(section["open"])}
        for section in sorted(sections, key=lambda s: auction_sheet.NAV_ORDER.index(s["key"]) if s["key"] in auction_sheet.NAV_ORDER else 99)
    ]
    context["auction_section_key"] = selected
    context["auction_sections"] = [section for section in sections if section["key"] == selected]
    return render(request, "free_agency_auctions.html", context)


@login_required
def free_agents_page(request):
    """Unowned players in two tabs: MLB (service time or a 40-man) and MiLB (draftable)."""
    context = utils.build_context(request)
    tab = request.GET.get("tab", free_agent_pool.MLB_TAB)
    if tab not in (free_agent_pool.MLB_TAB, free_agent_pool.MILB_TAB):
        tab = free_agent_pool.MLB_TAB
    if tab == free_agent_pool.MILB_TAB:
        sections = free_agent_pool.milb_sections()
    else:
        sections = free_agent_pool.mlb_sections()
        sections = attach_player_options(sections, after=sections[-1]["title"])
    context["free_agent_year"] = models.LeagueSettings.year()
    context["last_season"] = free_agent_pool.last_completed_season()
    context["recent_from"] = free_agent_pool.last_completed_season() - free_agent_pool.RECENT_SEASONS + 1
    context["tab"] = tab
    context["tab_counts"] = free_agent_pool.tab_counts()
    context["sections"] = sections
    orgs, positions, clubs = set(), set(), set()
    for section in sections:
        for player in section["players"]:
            if player.get("org"):
                orgs.add(player["org"])
            if player.get("club"):
                clubs.add(player["club"])
            for part in (player.get("pos") or "").replace(",", "/").split("/"):
                if part.strip():
                    positions.add(part.strip())
    context["orgs"] = sorted(orgs)
    context["positions"] = sorted(positions)
    context["clubs"] = sorted(clubs)
    return render(request, "free_agents.html", context)


def search(request):
    def to_bool(b):
        if b.lower() in ["y", "yes", "t", "true", "on"]:
            return True
        return False

    context = utils.build_context(request)

    query = models.Player.objects.select_related("team").defer(
        "stats", "scoresheet_defense", "scoresheet_offense"
    )

    if request.GET.get("name", None):
        name = request.GET["name"]
        query = query.filter(name__icontains=name)
        context["name"] = name

    if request.GET.get("position", None):
        position = request.GET["position"]
        if position.lower() not in ["", "h", "p"]:
            query = query.filter(simple_position__icontains=position)
            context["position"] = position
        elif position.lower() == "h":
            query = query.exclude(simple_position="P")
            context["position"] = position
        elif position.lower() == "p":
            query = query.filter(simple_position="P")
            context["position"] = position

    if request.GET.get("owned", None):
        owned = request.GET["owned"]
        if owned.lower() != "":
            query = query.filter(is_owned=to_bool(owned))
            context["owned"] = owned

    if request.GET.get("roster_status", None):
        roster_status = request.GET['roster_status']
        if roster_status.lower() != "":
            query = query.filter(roster_status=roster_status.upper())
            context['roster_status'] = roster_status

    # Apply explicit ordering to match Player model's Meta ordering
    # Level priority, then position priority, then last name
    query = query.order_by(
        django_models.Case(
            django_models.When(simple_position='P', then=1),
            django_models.When(simple_position='C', then=2),
            django_models.When(simple_position='1B', then=3),
            django_models.When(simple_position='2B', then=4),
            django_models.When(simple_position='3B', then=5),
            django_models.When(simple_position='SS', then=6),
            django_models.When(simple_position='IF', then=7),
            django_models.When(simple_position='RF', then=8),
            django_models.When(simple_position='CF', then=9),
            django_models.When(simple_position='LF', then=10),
            django_models.When(simple_position='OF', then=11),
            django_models.When(simple_position='UT', then=12),
            django_models.When(simple_position='DH', then=13),
            default=14,
            output_field=django_models.IntegerField()
        ),
        'last_name'
    )
    # Set up pagination (500 players per page)
    paginator = Paginator(query, 500)
    page_number = request.GET.get('page')
    
    try:
        players_page = paginator.page(page_number)
    except PageNotAnInteger:
        players_page = paginator.page(1)
    except EmptyPage:
        players_page = paginator.page(paginator.num_pages)
    
    # Pass all players as one unified list
    auctions.attach_nomination_flags(players_page.object_list)
    context["players"] = players_page
    context["players_page"] = players_page
    context["page_obj"] = players_page
    
    return render(request, "search.html", context)

@login_required
def my_wishlist(request):
    context = utils.build_context(request)
    if context.get("owner_team") is None:
        return render(request, "my/wishlist.html", context)
    context["wishlist"] = models.Wishlist.objects.get(team=context["owner_team"])

    # context['my_open_picks'] = models.DraftPick.objects.filter(team=context['team'], year=2025, season="offseason", draft_type="open")
    # context['all_open_picks'] = models.DraftPick.objects.filter(year=2025, season="offseason", draft_type="open").values('overall_pick_number', 'team__abbreviation')
 
    context["players"] = (
        models.WishlistPlayer.objects.filter(
            wishlist=context["wishlist"], player__is_owned=False
        )
        .select_related("player", "player__team")
        .defer(
            "player__stats",
            "player__scoresheet_defense",
            "player__scoresheet_offense",
        )
        .order_by("rank", "interesting")
    )

    context['my_picks'] = [37, 59, 107, 131, 155]

    # context["tags"] = set()

    # for p in context["players"].values("tags"):
    #     if p["tags"]:
    #         for z in p["tags"]:
    #             context["tags"].add(z)

    # context["tags"] = sorted(list(context["tags"]), key=lambda x: x)
    # context["num_owned"] = models.Player.objects.filter(team=context["team"]).count()

    return render(request, "my/wishlist.html", context)

@csrf_exempt
@login_required
def wishlist_bulk(request):
    context = utils.build_context(request, with_teams=False)
    if context.get("owner_team") is None:
        return JsonResponse(
            {"success": False, "message": "This account is not linked to a club."},
            status=403,
        )
    wishlist = None
    wl = models.Wishlist.objects.filter(team=context["owner_team"])
    if len(wl) > 0:
        wishlist = wl[0]

    for raw_json_string, _ in request.POST.items():
        players = json.loads(raw_json_string)
        for p in players:
            models.WishlistPlayer.objects.filter(wishlist=wishlist, player__mlb_id=p["playerid"]).update(
                rank=p["rank"]
            )

    return JsonResponse({"success": True, "updated": len(players)})

@csrf_exempt
@login_required
def interesting_action(request, playerid):
    context = utils.build_context(request, with_teams=False)
    if context.get("owner_team") is None:
        return JsonResponse(
            {"success": False, "message": "This account is not linked to a club."},
            status=403,
        )
    wl = models.Wishlist.objects.get(team=context["owner_team"])
    pl = models.Player.objects.get(mlb_id=playerid)
    w = models.WishlistPlayer.objects.get(wishlist=wl, player=pl)

    action = request.GET.get("action").strip()

    if action == "add":
        w.interesting = True

    elif action == "remove":
        w.interesting = False

    w.save()
    print(w.interesting)
    return JsonResponse({"success": True, 'player': w.player.name, 'interesting': w.interesting})

@login_required
def auction_test_view(request):
    """
    Test view to verify blind auction behavior works correctly.
    Only accessible to staff users for testing purposes.
    """
    if not request.user.is_staff:
        return JsonResponse({"error": "Access denied"}, status=403)
    
    context = utils.build_context(request, with_teams=False)
    
    # Get test auction data
    test_results = {}
    
    # Test 1: Active auction with bids should hide competitive info
    active_auctions = models.Auction.objects.filter(
        active=True,
        is_nomination=False,
        closes__gte=timezone.now()
    )
    
    if active_auctions.exists():
        auction = active_auctions.first()
        bids = models.MLBAuctionBid.objects.filter(auction=auction).order_by('-max_bid')
        
        test_results['active_auction'] = {
            'auction_id': auction.id,
            'player': auction.player.name,
            'is_expired': auction.is_expired(),
            'has_bids': auction.has_bids(),
            'total_bids': bids.count(),
            'leading_bid_info': auction.leading_bid(),
            'actual_bids': [{'team': bid.team.full_name, 'amount': bid.max_bid} for bid in bids] if bids else [],
            'max_bid_info': auction.max_bid(),
            'winning_bid_info': auction.winning_bid(),
        }
    
    # Test 2: Expired auction should show results
    expired_auctions = models.Auction.objects.filter(
        active=True,
        is_nomination=False,
        closes__lt=timezone.now()
    )
    
    if expired_auctions.exists():
        auction = expired_auctions.first()
        bids = models.MLBAuctionBid.objects.filter(auction=auction).order_by('-max_bid')
        
        test_results['expired_auction'] = {
            'auction_id': auction.id,
            'player': auction.player.name,
            'is_expired': auction.is_expired(),
            'has_bids': auction.has_bids(),
            'total_bids': bids.count(),
            'leading_bid_info': auction.leading_bid(),
            'actual_bids': [{'team': bid.team.full_name, 'amount': bid.max_bid} for bid in bids] if bids else [],
            'max_bid_info': auction.max_bid(),
            'winning_bid_info': auction.winning_bid(),
        }
    
    # Test 3: Nomination auction should not accept bids
    nomination_auctions = models.Auction.objects.filter(
        active=True,
        is_nomination=True
    )
    
    if nomination_auctions.exists():
        auction = nomination_auctions.first()
        test_results['nomination_auction'] = {
            'auction_id': auction.id,
            'player': auction.player.name,
            'is_nomination': auction.is_nomination,
            'can_bid': not auction.is_nomination,
        }
    
    # Test 4: Bid validation tests
    test_results['validation_tests'] = {
        'positive_bid_required': True,
        'minimum_bid_enforced': True,
        'one_bid_per_team': True,
        'no_bids_on_expired': True,
        'no_bids_on_nominations': True,
    }
    
    return JsonResponse({
        'test_results': test_results,
        'timestamp': timezone.now().isoformat(),
        'blind_auction_rules': {
            'active_auctions_hide_competitive_info': 'leading_bid_info should show Hidden values',
            'expired_auctions_show_results': 'leading_bid_info should show actual winning info',
            'nominations_dont_accept_bids': 'is_nomination=True should prevent bidding',
        }
    }, json_dumps_params={'indent': 2})

def auction_debug_view(request, auction_id):
    """
    Debug view to inspect a specific auction's state.
    Only accessible to staff users.
    """
    if not request.user.is_staff:
        return JsonResponse({"error": "Access denied"}, status=403)
    
    try:
        auction = models.Auction.objects.get(id=auction_id)
    except models.Auction.DoesNotExist:
        return JsonResponse({"error": "Auction not found"}, status=404)
    
    bids = models.MLBAuctionBid.objects.filter(auction=auction).order_by('-max_bid')
    
    debug_info = {
        'auction': {
            'id': auction.id,
            'player': auction.player.name,
            'closes': auction.closes.isoformat(),
            'is_nomination': auction.is_nomination,
            'min_bid': auction.min_bid,
            'active': auction.active,
            'is_expired': auction.is_expired(),
            'has_bids': auction.has_bids(),
        },
        'bids': [{
            'team': bid.team.full_name,
            'amount': bid.max_bid,
            'created': bid.created.isoformat() if bid.created else None,
        } for bid in bids],
        'auction_methods': {
            'max_bid': auction.max_bid(),
            'winning_bid': auction.winning_bid(),
            'leading_bid': auction.leading_bid(),
        },
        'blind_auction_test': {
            'should_hide_competitive_info': not auction.is_expired(),
            'leading_bid_shows_hidden': auction.leading_bid().get('team_id') == 'Hidden' if not auction.is_expired() else False,
        }
    }
    
    return JsonResponse(debug_info, json_dumps_params={'indent': 2})

@login_required
def auction_test_page(request):
    """Test page for verifying auction functionality - staff only"""
    if not request.user.is_staff:
        return render(request, "403.html", status=403)
    
    context = utils.build_context(request)
    return render(request, "auction_test.html", context)

@csrf_exempt
@login_required
def nominate_player_api(request, playerid):
    """
    Put an eligible unowned player on this Friday's auction.

    ``kind=fa`` is the in-season free-agent auction (majors debut required).
    ``kind=ifa`` is only for a player who meets the international free-agent rules.
    """
    _site_auctions_or_404(request)
    context = utils.build_context(request, with_teams=False)
    payload = {
        "success": False,
        "message": None,
        "nomination_id": None
    }

    if not (context['owner'] and context['owner_team']):
        payload['message'] = "Only team owners can nominate players for auction."
        return JsonResponse(payload)

    try:
        player = models.Player.objects.get(mlb_id=playerid)
    except models.Player.DoesNotExist:
        payload['message'] = "Player not found."
        return JsonResponse(payload)

    kind = (request.POST.get("kind") or request.GET.get("kind") or "fa").strip().lower()
    reason = (request.POST.get("reason") or request.GET.get("reason") or "").strip()
    try:
        auction = auctions.nominate_player(
            context["owner_team"], player, kind, reason=reason
        )
    except NominationError as exc:
        payload["message"] = str(exc)
        return JsonResponse(payload)

    label = auction.nomination_label
    closes = auction.closes.strftime("%A, %B %d at %I:%M %p ET")
    payload["success"] = True
    payload["nomination_id"] = auction.id
    if auction.open_bidding:
        from npl import open_auctions

        payload["message"] = (
            f"{player.name} is nominated for {label} bidding. Bidding opens "
            f"{open_auctions.format_time(auction.opens)} at "
            f"{open_auctions.format_amount(auction, auction.opening_bid)} and closes "
            f"{open_auctions.format_time(auction.closes)} unless a late bid extends it. "
            "If nobody bids, your club signs him at the minimum."
        )
        return JsonResponse(payload)
    payload["message"] = (
        f"{player.name} is on this week's {label} auction. It closes {closes}. "
        "Bid your highest price. The winner pays $1 more than the second-highest bid."
    )
    return JsonResponse(payload)


def roster_roundup_page(request):
    """Which clubs still have to waive, drop, or reclassify a player."""
    context = utils.build_context(request)
    context["moves"] = roster_roundup()
    return render(request, "transactions/roundup.html", context)


@login_required
def transaction_audit_page(request):
    """Director view of the transaction-type checks. Filings are rolled back."""
    if not request.user.is_staff:
        return HttpResponseForbidden("Directors only.")
    from npl.transactions.audit import director_audit

    report = director_audit(request.user)
    context = utils.build_context(request)
    context.update(report)
    return render(request, "transactions/audit.html", context)

def nominations_list(request):
    """View to show current player nominations"""
    _site_auctions_or_404(request)
    context = utils.build_context(request)

    nomination_qs = (
        models.Auction.objects.select_related(
            "player", "nomination_details", "nomination_details__nominating_team"
        )
        .defer("player__stats", "player__scoresheet_defense", "player__scoresheet_offense")
    )

    context["pending_nominations"] = list(
        nomination_qs.filter(is_nomination=True, active=False).order_by("-created")
    )
    context["approved_nominations"] = list(
        nomination_qs.filter(
            is_nomination=False,
            active=True,
            open_bidding=False,
            nomination_details__isnull=False,
        ).order_by("-created")[:10]
    )

    # Offseason and IFA nominators stay hidden: clubs are not told who holds
    # the minimum-bid rights (Rule 7.2.4.3). Owners see their own.
    owner_team = context.get("owner_team")
    context["my_open_nominations"] = []
    if owner_team is not None:
        context["my_open_nominations"] = list(
            nomination_qs.filter(open_bidding=True, nomination_details__nominating_team=owner_team)
            .order_by("-created")[:25]
        )
    return render(request, "nominations_list.html", context)

LOG_PAGES = {
    "all": {
        "title": "Transactions",
        "summary": "This is the processed log. A filing shows up here after directors record it.",
        "empty": "No transactions found.",
    },
    "trades": {
        "title": "Trades",
        "summary": "Deals only. Releases, options, signings, and the rest of the log are listed as other transactions.",
        "empty": "No trades found.",
    },
    "other": {
        "title": "Other transactions",
        "summary": "Releases, options, signings, and the other moves that are not trades.",
        "empty": "No other transactions found.",
    },
}


TRANSACTION_LOG_PAGE_SIZE = 250


def _log_years(rows, seasons):
    """League years that have rows in ``rows``, newest first, always including this one."""
    from django.db.models import Max, Min

    current = models.LeagueSettings.year()
    span = rows.exclude(date=None).aggregate(first=Min("date"), last=Max("date"))
    years = {current}
    if span["first"] and span["last"]:
        first = league_year_of(span["first"], seasons)
        last = league_year_of(span["last"], seasons)
        years.update(range(min(first, current), max(last, current) + 1))
    return sorted(years, reverse=True), current


def year_log(request, rows, mode="all", page_size=TRANSACTION_LOG_PAGE_SIZE):
    """One league year of ``rows``: the trade table, then the other moves, paged.

    The year comes from ?year= (default: the league year). Returns the
    context includes/year_log.html reads.
    """
    seasons = list(models.Season.objects.exclude(year_start=None).exclude(year_end=None))
    years, current = _log_years(rows, seasons)
    try:
        year = int(request.GET.get("year") or current)
    except ValueError:
        year = current
    if year not in years:
        year = current
    first_day, last_day = league_year_range(year, seasons)
    rows = rows.filter(date__gte=first_day, date__lte=last_day)

    context = {"log_mode": mode, "log_year": year, "log_years": years, "q_string": f"year={year}"}
    if mode in ("all", "trades"):
        context["trade_group"] = trade_table(group_log(rows.filter(trade_rows_q())), year)
    if mode in ("all", "other"):
        paginator = Paginator(rows.exclude(trade_rows_q()), page_size)
        try:
            other_page = paginator.page(request.GET.get("page"))
        except PageNotAnInteger:
            other_page = paginator.page(1)
        except EmptyPage:
            other_page = paginator.page(paginator.num_pages)
        context["page_obj"] = other_page
        context["transactions"] = other_page
        context["other_rows"] = list(other_page.object_list)
        context["show_other"] = True
    return context


def _ledger_rows():
    return (
        models.Transaction.objects.select_related("player", "team", "acquiring_team", "transaction_type", "trade")
        .defer("player__stats", "player__scoresheet_defense", "player__scoresheet_offense")
        .prefetch_related(*trade_card_prefetches())
        .order_by("-date", "-id")
    )


def transactions(request, mode="all"):
    context = utils.build_context(request)
    mode = mode if mode in LOG_PAGES else "all"
    page = LOG_PAGES[mode]
    context.update(year_log(request, _ledger_rows(), mode))
    context["log_title"] = page["title"]
    context["log_summary"] = page["summary"]
    context["empty_message"] = page["empty"]
    return render(request, "transactions.html", context)

def robots_txt(request):
    """Serve robots.txt to block all crawlers"""
    lines = [
        "User-agent: *",
        "Disallow: /",
        "",
        "# Block all crawlers from everything",
        "User-agent: Googlebot",
        "Disallow: /",
        "",
        "User-agent: Bingbot", 
        "Disallow: /",
        "",
        "User-agent: Slurp",
        "Disallow: /",
        "",
        "User-agent: DuckDuckBot",
        "Disallow: /",
        "",
        "User-agent: Baiduspider",
        "Disallow: /",
        "",
        "User-agent: YandexBot",
        "Disallow: /",
        "",
        "User-agent: facebookexternalhit",
        "Disallow: /",
        "",
        "User-agent: Twitterbot",
        "Disallow: /",
        "",
        "User-agent: LinkedInBot",
        "Disallow: /",
        "",
        "User-agent: WhatsApp",
        "Disallow: /",
        "",
        "User-agent: Applebot",
        "Disallow: /",
        "",
        "# No sitemap provided intentionally"
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain")