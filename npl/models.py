import datetime
import os
import uuid

from dateutil import parser
from dateutil.relativedelta import *
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.contrib.postgres.fields import JSONField, ArrayField
from django.db.models.signals import post_save, m2m_changed
from django.utils.text import slugify
from django.dispatch import receiver
from django.conf import settings
from nameparser import HumanName
from django_quill.fields import QuillField
import pytz
import requests

from decimal import *

from npl import utils
from users.models import User


class BaseModel(models.Model):
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True, blank=True, null=True)
    last_modified = models.DateTimeField(auto_now=True, blank=True, null=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.__unicode__()


class League(BaseModel):
    name = models.CharField(max_length=255, blank=True, null=True)

    def __unicode__(self):
        return self.name


class Division(BaseModel):
    name = models.CharField(max_length=255, blank=True, null=True)
    league = models.ForeignKey(League, on_delete=models.SET_NULL, blank=True, null=True)
    def __unicode__(self):
        return f"{self.league}: {self.name}"


class Season(BaseModel):
    OFFSEASON = "offseason"
    REGULAR = "regular"
    POSTSEASON = "postseason"
    PHASE_CHOICES = (
        (OFFSEASON, "Offseason"),
        (REGULAR, "Regular season"),
        (POSTSEASON, "Postseason"),
    )
    PHASE_NEXT = {
        OFFSEASON: REGULAR,
        REGULAR: POSTSEASON,
        POSTSEASON: OFFSEASON,
    }

    year = models.IntegerField()
    year_start = models.DateField(null=True, blank=True)
    year_end = models.DateField(null=True, blank=True)
    nontender_deadline = models.DateField(
        null=True,
        blank=True,
        help_text="Non-tender deadline. A release of an arbitration or pre-arbitration player on or before it owes no termination pay.",
    )
    term_pay_1 = models.DateField(
        null=True, blank=True, help_text="30-day termination pay deadline (30/187 of the salary through this date)."
    )
    term_pay_2 = models.DateField(
        null=True, blank=True, help_text="45-day termination pay deadline (45/187 of the salary through this date)."
    )
    opening_day	= models.DateField(null=True, blank=True)
    end_of_season = models.DateField(null=True, blank=True)
    ifa_deadline = models.DateField(null=True, blank=True)
    league_min = models.IntegerField(null=True, blank=True)
    qo_salary = models.IntegerField(null=True, blank=True)
    salary_cap = models.IntegerField(null=True, blank=True)
    phase = models.CharField(
        max_length=16,
        choices=PHASE_CHOICES,
        default=OFFSEASON,
        help_text="Offseason, then regular season, then postseason, then offseason again. Transaction rules follow this.",
    )
    is_current = models.BooleanField(
        default=False,
        help_text="The league is in this season. Only one season should be current.",
    )
    enforce_usage = models.BooleanField(
        default=True,
        help_text=(
            "The sim holds players to their real MLB playing time and sits players on the MLB injured list. "
            "Rest between starts and for relievers applies either way. Turn it off only to test a week before MLB stats load."
        ),
    )

    def __unicode__(self):
        current = " (current)" if self.is_current else ""
        return f"The {self.year} NPL season — {self.get_phase_display()}{current}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.is_current:
            Season.objects.filter(is_current=True).exclude(pk=self.pk).update(is_current=False)

    def advance(self):
        self.phase = self.PHASE_NEXT.get(self.phase, self.REGULAR)
        self.save(update_fields=["phase", "last_modified"])
        return self.phase

    @classmethod
    def current(cls):
        season = cls.objects.filter(is_current=True).order_by("-year").first()
        if season is not None:
            return season
        # No season is marked current. Fall back to the league year, not
        # the latest row: the books import stores future seasons (through
        # the last projected contract year) to hold their cap figures.
        year = LeagueSettings.year()
        season = cls.objects.filter(year=year).order_by("-id").first()
        if season is None:
            season = cls.objects.filter(year__lte=year).order_by("-year", "-id").first()
        return season

    @classmethod
    def league_phase(cls):
        season = cls.current()
        if season is None:
            return cls.OFFSEASON
        return season.phase

    def cap_amount(self):
        """League salary cap for this season, in whole dollars."""
        return SalaryCap.amount_for(self.year)


class LeagueSettings(BaseModel):
    """The one row directors edit instead of the settings file.

    A date does not flip these. The offseason calendar says when a director should.
    The season phase stays on Season.
    """

    league_year = models.PositiveIntegerField(
        default=2027,
        verbose_name="League year",
        help_text="The contract year. This replaces LEAGUE_YEAR in the settings file. The settings file is only the fallback before this row exists.",
    )
    mlb_signings_open = models.BooleanField(
        default=False,
        verbose_name="Contract signings",
        help_text=(
            "Shows Free Agent or Contract Signing, IFA Signing, and Offseason Transactions. "
            "Free agency begins December 14, 2026. Leave this off until you open them. The offseason phase does not."
        ),
    )
    contract_purchases_open = models.BooleanField(
        default=True,
        verbose_name="Contract purchases",
        help_text=(
            "Turn this off on December 11, 2026. That is the deadline to purchase non-roster players "
            "on non-guaranteed contracts above $1.44 million or 3.000 service time, outrighted players "
            "who are eligible for arbitration, and outrighted players over three years of service on guaranteed contracts."
        ),
    )
    option_decisions_open = models.BooleanField(
        default=True,
        verbose_name="Qualifying offers and options",
        help_text=(
            "Turn this off on December 11, 2026, when qualifying offers and option decisions are due. "
            "Players decide on those offers by December 21."
        ),
    )
    site_auctions_public = models.BooleanField(
        default=False,
        verbose_name="Site auctions open to clubs",
        help_text=(
            "Off: the site's auction pages, nominate buttons, bidding and the MCP nominate and bid tools are "
            "staff-only, for testing, and clubs use the Google sheet. Turn on to open them to every club."
        ),
    )
    offseason_auctions_open = models.BooleanField(
        default=False,
        verbose_name="Offseason auctions",
        help_text=(
            "Clubs can nominate offseason free agents and IFA players on the site, and bid in points or dollars. "
            "Free agency begins January 4, 2027. Turn this off when offseason free agency closes (March 22, 2027)."
        ),
    )
    auction_length_days = models.PositiveIntegerField(
        default=3,
        verbose_name="Offseason auction length (days)",
        help_text="How long an offseason or IFA auction runs from its posting time before any extension.",
    )
    auction_extension_hours = models.PositiveIntegerField(
        default=24,
        verbose_name="Extension (hours)",
        help_text=(
            "A bid placed with this many hours or fewer left adds this many hours to the clock, "
            "on top of whatever time was left."
        ),
    )
    auction_post_hour = models.PositiveIntegerField(
        default=15,
        verbose_name="Posting hour (ET)",
        help_text="Nominated players go up for bidding at this hour, Eastern, the day after they are nominated.",
    )
    auction_posts_per_day = models.PositiveIntegerField(
        default=0,
        verbose_name="New auctions per day",
        help_text="The most nominated players posted on one day. 0 means no limit. The rulebook says three.",
    )
    auction_post_weekends = models.BooleanField(
        default=True,
        verbose_name="Post on weekends",
        help_text="Turn off to hold Saturday and Sunday postings until Monday, as the rulebook says.",
    )
    bidding_paused = models.BooleanField(
        default=False,
        verbose_name="Bidding paused",
        help_text=(
            "Turn this on for December 24–27, 2026. During that holiday pause, players may not be bid on. "
            "Turn it off on December 28."
        ),
    )

    class Meta:
        verbose_name = "league settings"
        verbose_name_plural = "league settings"

    def __unicode__(self):
        return f"League settings — {self.league_year}"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def _row(cls):
        return cls.objects.filter(pk=1).first()

    @classmethod
    def year(cls):
        row = cls._row()
        if row is not None:
            return int(row.league_year)
        return int(getattr(settings, "LEAGUE_YEAR", 2027))

    @classmethod
    def signings_are_open(cls):
        row = cls._row()
        return bool(row and row.mlb_signings_open)

    @classmethod
    def purchases_are_open(cls):
        row = cls._row()
        if row is None:
            return True
        return bool(row.contract_purchases_open)

    @classmethod
    def option_decisions_are_open(cls):
        row = cls._row()
        if row is None:
            return True
        return bool(row.option_decisions_open)

    @classmethod
    def site_auctions_visible_to(cls, user):
        """Staff always see the site's auctions; clubs only once directors open them."""
        if getattr(user, "is_staff", False):
            return True
        row = cls._row()
        return bool(row and row.site_auctions_public)

    @classmethod
    def offseason_auctions_are_open(cls):
        row = cls._row()
        return bool(row and row.offseason_auctions_open)

    @classmethod
    def bidding_is_paused(cls):
        row = cls._row()
        return bool(row and row.bidding_paused)


class SalaryCap(BaseModel):
    """The league salary cap for one season, in whole dollars.

    The cap does not change during the season. Read it with
    ``SalaryCap.amount_for(year)`` instead of writing the figure into a view.
    ``Season.salary_cap`` is the copy loaded from the roster sheet.
    """

    season = models.IntegerField(
        unique=True,
        help_text="Season year. One cap covers that whole season.",
    )
    amount = models.IntegerField(help_text="Salary cap in whole dollars.")

    class Meta:
        ordering = ["-season"]
        verbose_name = "salary cap"
        verbose_name_plural = "salary caps"

    def __unicode__(self):
        return f"{self.season} salary cap"

    @classmethod
    def amount_for(cls, year):
        """Salary cap for a season year, in whole dollars, or None.

        ``year`` is the season year. A missing row means that season has
        no stored cap. Views should call this instead of embedding a figure.
        """
        if year is None or year == "":
            return None
        try:
            year = int(year)
        except (TypeError, ValueError):
            return None
        return cls.objects.filter(season=year).values_list("amount", flat=True).first()


class QualifyingOfferAmount(BaseModel):
    """The league's qualifying offer salary for one season, in whole dollars.

    A qualifying offer is a guaranteed one-year contract for this season.
    The league office sets the figure after the prior regular season: the
    average of the 120 highest-paid players (NPL Rules 5.7.1.2). Read it with
    ``QualifyingOfferAmount.amount_for(year)``. ``Season.qo_salary`` is an
    older copy that nothing loads; it is only a fallback.
    """

    season = models.IntegerField(
        unique=True,
        help_text="Season year the one-year qualifying offer covers. The 2026-27 offseason offers are for 2027.",
    )
    amount = models.IntegerField(help_text="Qualifying offer salary in whole dollars.")

    class Meta:
        ordering = ["-season"]
        verbose_name = "qualifying offer amount"
        verbose_name_plural = "qualifying offer amounts"

    def __unicode__(self):
        return f"{self.season} qualifying offer"

    @classmethod
    def amount_for(cls, year):
        """Qualifying offer salary for a season year, in whole dollars, or None."""
        if year is None or year == "":
            return None
        try:
            year = int(year)
        except (TypeError, ValueError):
            return None
        return cls.objects.filter(season=year).values_list("amount", flat=True).first()


class Owner(BaseModel):
    name = models.CharField(max_length=255, null=True, blank=True)
    twitter = models.CharField(max_length=255, null=True, blank=True)
    phone = models.CharField(max_length=255, null=True, blank=True)
    email = models.CharField(max_length=255, null=True, blank=True)
    hometown = models.CharField(max_length=255, null=True, blank=True)
    bio = models.TextField(null=True, blank=True)
    year_joined = models.IntegerField(null=True, blank=True)
    year_left = models.IntegerField(null=True, blank=True)
    title = models.CharField(max_length=255, null=True, blank=True)
    discord = models.CharField(max_length=255, null=True, blank=True)

    user = models.OneToOneField(User, on_delete=models.CASCADE, blank=True, null=True)

    def __unicode__(self):
        return f"{self.name}"


class Team(BaseModel):
    full_name = models.CharField(max_length=255, null=True)
    short_name = models.CharField(max_length=255, null=True)
    abbreviation = models.CharField(max_length=25, null=True)
    initial_season = models.IntegerField(blank=True, null=True)
    final_season = models.IntegerField(blank=True, null=True)
    owners = models.ManyToManyField(Owner, blank=True)

    # League + division / denormalized
    league = models.ForeignKey(League, on_delete=models.SET_NULL, blank=True, null=True)
    division = models.ForeignKey(Division, on_delete=models.SET_NULL, blank=True, null=True)
    tab_id = models.CharField(max_length=255, blank=True, null=True)

    # Farm system
    triple_a_name = models.CharField(max_length=255, blank=True, null=True)
    double_a_name = models.CharField(max_length=255, null=True, blank=True)
    single_a_name = models.CharField(max_length=255, null=True, blank=True)

    # Financials / denormalized from the current team tab
    mlb_payroll = models.IntegerField(blank=True, null=True)
    contract_salary = models.IntegerField(blank=True, null=True)
    carried_salary = models.IntegerField(blank=True, null=True)
    cash_borrowing = models.IntegerField(blank=True, null=True)
    cap_space = models.IntegerField(blank=True, null=True)
    luxury_cap_space = models.IntegerField(blank=True, null=True)
    cash = models.IntegerField(blank=True, null=True)
    ifa = models.IntegerField(blank=True, null=True)
    can_transact = models.BooleanField(
        default=True,
        help_text="Unpaid or vacant clubs are frozen and cannot submit transactions.",
    )

    class Meta:
        ordering = ["full_name"]

    def __unicode__(self):
        return self.name

    def players(self):
        return Player.objects.filter(team=self)

    @property
    def name(self):
        return self.full_name

    @property
    def nickname(self):
        return self.short_name


class TeamSeason(BaseModel):
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, blank=True, null=True)
    season = models.ForeignKey(Season, on_delete=models.SET_NULL, blank=True, null=True)
    league = models.ForeignKey(League, on_delete=models.SET_NULL, blank=True, null=True)
    division = models.ForeignKey(Division, on_delete=models.SET_NULL, blank=True, null=True)

    # Performance
    wins = models.IntegerField(blank=True, null=True)
    losses = models.IntegerField(blank=True, null=True)
    division_place = models.IntegerField(blank=True, null=True)
    wild_card = models.BooleanField(default=False)
    won_division = models.BooleanField(default=False)
    won_wild_card = models.BooleanField(default=False)
    won_divisional_series = models.BooleanField(default=False)
    won_league_championship = models.BooleanField(default=False)
    won_world_series = models.BooleanField(default=False)

    # Rosters
    roster_85_man = models.IntegerField(blank=True, null=True)
    roster_40_man = models.IntegerField(blank=True, null=True)
    roster_30_man = models.IntegerField(blank=True, null=True)

    # Financials
    mlb_payroll = models.IntegerField(blank=True, null=True)
    contract_salary = models.IntegerField(blank=True, null=True)
    carried_salary = models.IntegerField(blank=True, null=True)
    cash_borrowing = models.IntegerField(blank=True, null=True)
    cap_space = models.IntegerField(blank=True, null=True)
    luxury_cap_space = models.IntegerField(blank=True, null=True)
    cash = models.IntegerField(blank=True, null=True)
    ifa = models.IntegerField(blank=True, null=True)

    def __unicode__(self):
        return f"{self.season} Season: {self.team}"


class ClubLedgerEntry(BaseModel):
    """One line from a team tab's FINANCIALS block.

    Payroll lines are termination pay, carried salary, and cap-overage cover.
    Cash lines are the annual IFA infusion, draft-bonus overages, penalties,
    and cash included in trades. IFA lines are pool space sent or received.
    """

    PAYROLL = "payroll"
    CASH = "cash"
    IFA = "ifa"
    BOOK_CHOICES = (
        (PAYROLL, "Payroll"),
        (CASH, "Cash reserves"),
        (IFA, "IFA pool"),
    )
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="ledger_entries")
    year = models.IntegerField()
    book = models.CharField(max_length=16, choices=BOOK_CHOICES)
    label = models.CharField(max_length=255, blank=True, default="")
    detail = models.CharField(max_length=255, blank=True, default="")
    amount = models.IntegerField()
    row_order = models.IntegerField(default=0)

    class Meta:
        ordering = ["team", "year", "row_order"]

    def __unicode__(self):
        return f"{self.year} {self.team.short_name} {self.label}: {self.amount}"

class Player(BaseModel):
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, blank=True, null=True)
    is_owned = models.BooleanField(default=False)

    first_name = models.CharField(max_length=255, null=True)
    last_name = models.CharField(max_length=255, null=True)
    name = models.CharField(max_length=255)
    height = models.CharField(max_length=15, blank=True, null=True)
    weight = models.CharField(max_length=3, blank=True, null=True)
    birthdate = models.DateField(blank=True, null=True)
    raw_name = models.CharField(max_length=255, blank=True, null=True)
    raw_age = models.IntegerField(default=None, blank=True, null=True)

    # On the field
    position = models.CharField(max_length=255, blank=True, null=True)
    simple_position = models.CharField(max_length=255, blank=True, null=True)
    bats = models.CharField(max_length=3, blank=True, null=True)
    throws = models.CharField(max_length=3, blank=True, null=True)

    # Scoresheet
    scoresheet_defense = models.JSONField(null=True, blank=True)
    scoresheet_offense = models.JSONField(null=True, blank=True)

    # Identifiers
    mlb_id = models.CharField(max_length=255, primary_key=True)
    scoresheet_id = models.CharField(max_length=255, blank=True, null=True)
    fg_id = models.CharField(max_length=255, blank=True, null=True)
    bp_id = models.CharField(max_length=255, blank=True, null=True)
    bref_id = models.CharField(max_length=255, blank=True, null=True)

    # Real MLB status
    mlb_org = models.CharField(max_length=255, blank=True, null=True)
    roster_status = models.CharField(max_length=255, blank=True, null=True)
    mlb_debut_date = models.DateField(blank=True, null=True)
    has_appeared_in_majors = models.BooleanField(
        null=True,
        blank=True,
        default=None,
        help_text="True after an MLB debut. False when the stats API has no debut. Empty until that check has run.",
    )
    mlb_status_checked = models.DateTimeField(blank=True, null=True)
    birth_country = models.CharField(max_length=80, blank=True, default="")
    stateside_seasons = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        help_text="Calendar years with a game in an affiliated U.S. minor league. DSL and VSL do not count. Empty until the IFA check has run.",
    )
    npb_kbo_seasons = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        help_text="Seasons with a game in NPB or KBO. Empty until the IFA check has run.",
    )
    international_signee = models.BooleanField(
        blank=True,
        null=True,
        help_text="True when the first MLB signing was an international free-agent contract. Empty until the IFA check has run.",
    )
    international_signing_date = models.DateField(blank=True, null=True)
    international_mlb_contract = models.BooleanField(
        blank=True,
        null=True,
        help_text="True when that international signing was a major-league contract. Those players are offseason free agents, not IFA.",
    )
    ifa_checked = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When the signing and minor-league seasons used for IFA eligibility were last read.",
    )

    # Contract status
    mls_time = models.CharField(max_length=255, blank=True, null=True)
    status = models.CharField(max_length=255, blank=True, null=True)
    mls_year = models.CharField(max_length=255, blank=True, null=True)

    # NPL statuses
    npl_status = models.CharField(max_length=255, blank=True, null=True)
    
    # Computed player_level field for consistent sorting
    LEVEL_CHOICES = [
        ('MLB', 'MLB'),
        ('AAA', 'AAA'),
        ('AA', 'AA'),
        ('A', 'A'),
        ('Rookie', 'Rookie'),
        ('Foreign', 'Foreign'),
        ('IL', 'Injured List'),
        ('Restricted', 'Restricted'),
        ('Retired', 'Retired'),
        ('Unknown', 'Unknown'),
    ]
    player_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, default='Unknown', help_text="Computed field for sorting")

    fg_role_type = models.CharField(max_length=255, blank=True, null=True)
    fg_role = models.CharField(max_length=255, blank=True, null=True)
    fg_injury_description = models.CharField(max_length=255, blank=True, null=True)

    fg_is_injured = models.BooleanField(default=False)
    fg_is_starter = models.BooleanField(default=False)
    fg_is_bench = models.BooleanField(default=False)
    fg_is_mlb40man = models.BooleanField(default=False)

    grad_year = models.IntegerField(default=None, blank=True, null=True)
    service_time = models.DecimalField(max_digits=5, decimal_places=3, blank=True, null=True)
    mlb_days = models.IntegerField(blank=True, null=True)
    option_days = models.IntegerField(blank=True, null=True)
    nonroster_days = models.IntegerField(blank=True, null=True)
    sos_service_years = models.IntegerField(blank=True, null=True)
    sos_service_days = models.IntegerField(blank=True, null=True)
    option_used = models.BooleanField(default=False)
    offseason_fa = models.BooleanField(
        default=False,
        help_text="Italic name on the roster sheet: offseason free-agent signing, cannot be traded until June 1.",
    )
    options = models.IntegerField(default=3, blank=True, null=True)
    has_been_rostered = models.BooleanField(default=False)
    has_been_npl40 = models.BooleanField(default=False)
    has_been_qo = models.BooleanField(default=False)
    has_been_outright = models.BooleanField(default=False)
    five_plus_service = models.BooleanField(
        default=False,
        help_text=(
            "Five or more years of service (5.000). He will not accept an outright "
            "assignment. The flag stays set if he is released and repurchased."
        ),
    )
    roster_85man = models.BooleanField(default=False)
    roster_40man = models.BooleanField(default=False)
    roster_30man = models.BooleanField(default=False)
    roster_7dayIL = models.BooleanField(default=False)
    roster_56dayIL = models.BooleanField(default=False)
    roster_eosIL = models.BooleanField(default=False)
    roster_restricted = models.BooleanField(default=False)
    roster_tripleA = models.BooleanField(default=False)
    roster_tripleA_option = models.BooleanField(default=False)
    roster_outrighted = models.BooleanField(default=False)
    roster_foreign = models.BooleanField(default=False)
    roster_retired = models.BooleanField(default=False)
    roster_nonroster = models.BooleanField(default=False)
    roster_doubleA = models.BooleanField(default=False)
    roster_singleA = models.BooleanField(default=False)
    roster_owaivers = models.BooleanField(default=False)
    roster_r5waivers = models.BooleanField(default=False)
    recall_eligible = models.BooleanField(default=False)
    activation_eligible = models.BooleanField(default=False)
    waiver_clear = models.BooleanField(default=False)
    sta = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Roster status flags from the sheets: QO, OR, R5, ORFA.",
    )
    is_r5 = models.BooleanField(default=False)
    r5_return_team = models.ForeignKey(Team, on_delete=models.SET_NULL, blank=True, null=True, related_name="r5_return_team")

    # STATS
    # Here's the schema for a stats dictionary
    # required keys: year, level, type, timestamp
    # YEAR — the season these stats accrued in, or "career"
    # LEVEL - the levels these stats cover, e.g., A/AA or AA/AAA or MLB
    # TYPE — the type of stats, e.g., majors, minors
    # note: we combine all minor league stats in a single record
    # but we do not combine major leage WITH minor league.
    # this is because major league stats are used for the game
    # but minor / other pro league stats are not.
    # TIMESTAMP - a UNIX timestamp of when this record was created
    #
    # Any actual stats keys are fine following these.
    # Pitching and hitting stats can be in the same dictionary.
    #
    stats = models.JSONField(null=True, blank=True)

    class Meta():
        ordering = [
            # First: Level priority (MLB, AAA, AA, A, Rookie, etc.)
            models.Case(
                models.When(player_level='MLB', then=1),
                models.When(player_level='IL', then=2),
                models.When(player_level='Restricted', then=3),
                models.When(player_level='Retired', then=4),
                models.When(player_level='AAA', then=5),
                models.When(player_level='AA', then=6),
                models.When(player_level='A', then=7),
                models.When(player_level='Rookie', then=8),
                models.When(player_level='Foreign', then=9),
                default=10,
                output_field=models.IntegerField()
            ),
            # Second: Position priority (P, C, 1B, 2B, 3B, SS, IF, RF, CF, LF, OF, UT, DH)
            models.Case(
                models.When(simple_position='P', then=1),
                models.When(simple_position='C', then=2),
                models.When(simple_position='1B', then=3),
                models.When(simple_position='2B', then=4),
                models.When(simple_position='3B', then=5),
                models.When(simple_position='SS', then=6),
                models.When(simple_position='IF', then=7),
                models.When(simple_position='RF', then=8),
                models.When(simple_position='CF', then=9),
                models.When(simple_position='LF', then=10),
                models.When(simple_position='OF', then=11),
                models.When(simple_position='UT', then=12),
                models.When(simple_position='DH', then=13),
                default=14,
                output_field=models.IntegerField()
            ),
            # Third: Last name
            'last_name'
        ]

    def __unicode__(self):
        if self.team:
            return f"{self.position} {self.name} {self.mlb_org} ({self.team.short_name})"
        return f"{self.position} {self.name} {self.mlb_org}"

    @property
    def age(self):
        if self.birthdate:
            now = datetime.datetime.utcnow().date()
            return relativedelta(now, self.birthdate).years
        elif self.raw_age:
            return self.raw_age
        return None

    @property
    def get_roster_status(self):
        if self.roster_status == "MLB":
            return "Majors"

        if self.roster_status == "MINORS":
            return "Minors"

        return self.roster_status

    @property
    def get_npl_status(self):
        if self.npl_status == "is_roster_30_man":
            return "MLB 30-man"

        if self.npl_status == "is_roster_aaa_outright":
            return "AAA Outright"

        if self.npl_status == "is_roster_aaa_option":
            return "AAA On Option"

        if self.npl_status == "is_roster_7_day_il":
            return "IL-7"

        return self.npl_status

    @property
    def is_sp(self):
        return False
        # starter = False
        # mlb_checked = False
        # all_games = 0
        # started_games = 0
        # if self.simple_position:
        #     if "P" in self.simple_position:
        #         if self.pit_stats:
        #             for stat in self.pit_stats:
        #                 gs = stat.get('gamesStarted', 0)
        #                 g = stat.get('gamesPitched', 0)

        #                 if stat.get('level', '') == "MLB":
        #                     mlb_checked = True
        #                     if gs > 0 and g > 0:
        #                         if (gs / g) > 0.3: 
        #                             starter = True
        #                         else:
        #                             starter = False
        #                 else:
        #                     all_games += g
        #                     started_games += gs

        #             if started_games > 0 and all_games > 0:
        #                 if (started_games / all_games) > 0.3:
        #                     if not mlb_checked:
        #                         starter = True
        # return starter

    @property
    def get_npl_status(self):
        if self.npl_status == "is_roster_30_man":
            return "MLB 30-man"

        if self.npl_status == "is_roster_aaa_outright":
            return "AAA Outright"

        if self.npl_status == "is_roster_aaa_option":
            return "AAA On Option"

        if self.npl_status == "is_roster_7_day_il":
            return "IL-7"

        return self.npl_status

    @property
    def level(self):
        if self.team:
            if self.is_roster_40_man:
                return "MLB"

            if self.mls_year:
                try:
                    if datetime.datetime.now().year - 1 < int(self.mls_year) < datetime.datetime.now().year + 2:
                        return "AA"
                    if int(self.mls_year) >= datetime.datetime.now().year + 2:
                        return "A"
                except:
                    pass
            return "AAA"
        return None


    def mlb_headshot_url(self, width=213):
        """MLB headshot. The d_people fallback is MLB's generic silhouette."""
        return (
            "https://img.mlbstatic.com/mlb-photos/image/upload/"
            f"d_people:generic:headshot:67:current.png/w_{int(width)},q_auto:best/"
            f"v1/people/{self.mlb_id}/headshot/67/current"
        )

    @property
    def mlb_image_url(self):
        return self.mlb_headshot_url()

    @property
    def age(self):
        if self.birthdate:
            now = datetime.datetime.utcnow().date()
            return relativedelta(now, self.birthdate).years
        elif self.raw_age:
            return self.raw_age
        return None

    @property
    def mlb_url(self):
        if self.mlb_id:
            return f"https://www.mlb.com/player/{self.mlb_id}/"
        return None

    @property
    def mlb_api_url(self):
        if self.mlb_id:
            return f"https://statsapi.mlb.com/api/v1/people/{self.mlb_id }"
        return None

    @property
    def fg_url(self):
        if self.fg_id:
            return f"https://www.fangraphs.com/statss.aspx?playerid={self.fg_id}"
        return None

    @property
    def contract(self):
        if not self.team_id:
            return None
        # Team pages prefetch contract_set. Use that cache instead of a
        # query per row; fall back to the lookup when nothing was prefetched.
        prefetched = getattr(self, "_prefetched_objects_cache", None) or {}
        if "contract_set" in prefetched:
            matches = [c for c in self.contract_set.all() if c.team_id == self.team_id]
            if len(matches) == 1:
                return matches[0]
            if not matches:
                return None
        try:
            return Contract.objects.get(player=self, team_id=self.team_id)
        except Contract.DoesNotExist:
            return None

    def update_mlb_info(self):
        r = requests.get(self.mlb_api_url + "?hydrate=currentTeam,team")
        results = r.json().get('people', None)
        if results:
            if len(results) == 1:
                person = results[0]
                self.active = utils.to_bool(person['active'])

                if self.active:
                    self.first_name = person['firstName']
                    self.last_name = person['lastName']
                    self.birthdate = person['birthDate']

                    self.position = person['primaryPosition']['abbreviation']

                    try:
                        self.mlb_org = person['currentTeam']['abbreviation']
                    except KeyError:
                        pass
        
                    self.height = person['height']
                    self.weight = person['weight']
                    self.bats = person['batSide']['code']

                    try:
                        self.throws = person['pitchHand']['code']
                    except KeyError:
                        print(person)


    def set_simple_position(self):
        if self.position:
            if self.position.upper() in ["P", "SP", "RP", "LHP", "RHP", "SR"]:
                self.simple_position = "P"

            if self.position.upper() in ["IF", "1B", "2B", "3B", "SS"]:
                self.simple_position = "IF"

            if self.position.upper() in ["OF", "CF", "LF", "RF"]:
                self.simple_position = "OF"

            if "/" in self.position:
                self.simple_position = "UT"

            if self.position.upper() in ["C", "CA"]:
                self.simple_position = "C"

            if self.position.upper() == "UT":
                self.simple_position = "UT"

    def set_owned(self):
        if self.team == None:
            self.is_owned = False
        else:
            self.is_owned = True

    def set_name(self):
        if not self.name and not self.first_name and not self.last_name:
            if self.raw_name:
                self.name = self.raw_name

        if self.first_name and self.last_name:
            name_string = "%s" % self.first_name
            name_string += " %s" % self.last_name
            self.name = name_string

        if self.name:
            if not self.first_name and not self.last_name:
                n = HumanName(self.name)
                self.first_name = n.first
                if n.middle:
                    self.first_name = n.first + " " + n.middle
                self.last_name = n.last
                if n.suffix:
                    self.last_name = n.last + " " + n.suffix

    def set_options(self):
        """Zero years left stays zero. A count above three, other than 99, is three.

        None stays None. The roster sheet left that cell blank, and a new
        player still gets the field default of three when the count is omitted.
        """
        if self.options is None:
            return
        if self.options != 99 and self.options > 3:
            self.options = 3

    def set_player_level(self):
        """
        Set the player_level field based on roster status for consistent sorting
        """
        # Check for special statuses first (IL, Restricted, Retired)
        if self.roster_7dayIL or self.roster_56dayIL or self.roster_eosIL:
            return 'IL'
        if self.roster_restricted:
            return 'Restricted'
        if self.roster_retired:
            return 'Retired'
        if self.roster_foreign:
            return 'Foreign'
        # Then check regular roster levels
        if self.roster_40man:
            return 'MLB'
        # Rule 3.2.1: Triple-A holds optioned players and players assigned outright.
        if self.roster_tripleA or self.roster_tripleA_option or self.roster_outrighted:
            return 'AAA'
        if self.roster_doubleA:
            return 'AA'
        if self.roster_singleA:
            return 'A'
        if self.roster_nonroster:
            return 'Rookie'
        return "Unknown"

    def save(self, *args, **kwargs):
        self.set_name()
        self.set_owned()
        self.set_simple_position()
        self.set_options()
        self.player_level = self.set_player_level()

        super().save(*args, **kwargs)

    def set_stats(self, stats_dict):
        if not self.stats:
            self.stats = {}

        if type(self.stats) is not dict:
            self.stats = {}

        self.stats[stats_dict["slug"]] = stats_dict

    def _stat_season_rows(self):
        cached = getattr(self, "_stat_season_cache", None)
        if cached is None:
            cached = list(self.stat_seasons.all())
            self._stat_season_cache = cached
        return cached

    def _legacy_lines(self, side, count_key):
        if not isinstance(self.stats, dict):
            return []
        payload = []
        for stats in self.stats.values():
            if not isinstance(stats, dict) or stats.get("side") != side:
                continue
            if (stats.get(count_key) or 0) >= 1:
                payload.append(stats)
        return payload

    def _season_lines(self, side):
        from npl.ulmg_import import hitting_line, pitching_line

        builder = hitting_line if side == "hit" else pitching_line
        payload = []
        for season in self._stat_season_rows():
            if season.is_career:
                continue
            line = builder(season.as_import_row())
            if line:
                payload.append(line)
        return payload

    def _lines(self, side, count_key):
        by_slug = {}
        for line in self._legacy_lines(side, count_key):
            by_slug[line.get("slug") or f"legacy-{line.get('year')}-{side}"] = line
        for line in self._season_lines(side):
            by_slug[line["slug"]] = line
        return sorted(by_slug.values(), key=lambda row: int(row["year"]))

    def pit_stats(self):
        return self._lines("pitch", "g")

    def hit_stats(self):
        return self._lines("hit", "plate_appearances")


class PlayerStatSeason(BaseModel):
    """One year of batting, pitching, and roster status for a player."""

    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="stat_seasons")
    season = models.IntegerField()
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="player_seasons",
        help_text="The NPL club for a simulated line. MLB lines leave this empty.",
    )
    is_career = models.BooleanField(default=False)
    classification = models.CharField(max_length=255, blank=True, default="")
    level = models.CharField(max_length=255, blank=True, default="")
    hit_stats = models.JSONField(null=True, blank=True)
    pitch_stats = models.JSONField(null=True, blank=True)
    fielding_stats = models.JSONField(
        null=True,
        blank=True,
        help_text="FanGraphs fielding rows keyed by position, with innings (inn) and fielding runs (frp). Copied from ULMG.",
    )
    split_stats = models.JSONField(
        null=True,
        blank=True,
        help_text="FanGraphs splits keyed bat_vs_lhp, bat_vs_rhp, pit_vs_lhh, pit_vs_rhh. Copied from ULMG.",
    )
    minors = models.BooleanField(default=False)
    is_mlb = models.BooleanField(default=False)
    is_starter = models.BooleanField(default=False)
    is_bench = models.BooleanField(default=False)
    is_injured = models.BooleanField(default=False)
    injury_description = models.CharField(max_length=255, blank=True, default="")
    role = models.CharField(max_length=255, blank=True, default="")
    role_type = models.CharField(max_length=255, blank=True, default="")
    roster_status = models.CharField(max_length=255, blank=True, default="")
    current_mlb_roster_status = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="MLB depth-chart roster status from ULMG. The player roster line prefers this over the FanGraphs roster status.",
    )
    mlb_org = models.CharField(max_length=255, blank=True, default="")
    is_mlb40man = models.BooleanField(default=False)

    class Meta:
        ordering = ["-season", "classification"]
        constraints = [
            models.UniqueConstraint(
                fields=["player", "season", "classification", "is_career", "team"],
                name="npl_stat_season_player_year_class",
                nulls_distinct=False,
            )
        ]
        indexes = [
            models.Index(fields=["player", "season"], name="npl_players_player__6a0e1d_idx"),
        ]

    def __unicode__(self):
        label = "career" if self.is_career else self.season
        return f"{self.player} @ {label} @ {self.classification}"

    def as_import_row(self):
        return {
            "season": self.season,
            "classification": self.classification,
            "level": self.level,
            "hit_stats": self.hit_stats,
            "pitch_stats": self.pitch_stats,
        }


class TransactionType(BaseModel):
    transaction_type = models.CharField(max_length=255)
    code = models.CharField(max_length=64, blank=True, null=True, unique=True)
    category = models.CharField(max_length=32, blank=True, null=True)
    requires_agreement = models.BooleanField(default=False)
    requires_contract = models.BooleanField(default=False)

    class Meta():
        ordering = ['transaction_type']

    def __unicode__(self):
        return self.transaction_type


class Transaction(BaseModel):
    raw_date = models.CharField(max_length=255, blank=True, null=True)
    date = models.DateField(blank=True, null=True)

    raw_player = models.CharField(max_length=255, blank=True, null=True)
    player = models.ForeignKey(Player, on_delete=models.CASCADE, blank=True, null=True)
    mlb_id = models.CharField(max_length=255, blank=True, null=True)

    cash_considerations = models.IntegerField(blank=True, null=True)

    raw_draft_pick = models.CharField(max_length=255, blank=True, null=True)
    # draft_pick = models.ForeignKey(DraftPick, on_delete=models.CASCADE)

    raw_team = models.CharField(max_length=255, blank=True, null=True)
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="team", null=True)

    raw_acquiring_team = models.CharField(max_length=255, blank=True, null=True)
    acquiring_team = models.ForeignKey(Team, on_delete=models.CASCADE, blank=True, null=True, related_name="acquiring_team")

    raw_transaction_type = models.CharField(max_length=255, blank=True, null=True)
    transaction_type = models.ForeignKey(TransactionType, on_delete=models.CASCADE, null=True)

    is_archive_transaction = models.BooleanField(default=False)

    notes = models.TextField(null=True, blank=True)
    impact_summary = models.TextField(
        blank=True,
        default="",
        help_text="Cap, cash, and roster effect recorded when this row was posted.",
    )
    proposal = models.ForeignKey(
        "TransactionProposal",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="ledger_rows",
    )
    trade = models.ForeignKey(
        "Trade",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="receipts",
        help_text="The trade this ledger line belongs to. The trade is the parent; these rows are its receipts.",
    )

    class Meta():
        ordering = ['-date', 'transaction_type__transaction_type']


    def __unicode__(self):
        if self.acquiring_team:
            return f"{self.date}: {self.team} * {self.transaction_type} * {self.player} to {self.acquiring_team}"
        return f"{self.date}: {self.team} * {self.transaction_type} * {self.player}"

    @property
    def calculated_player(self):
        if self.player:
            return self.player
        try:
            if self.raw_player.strip() == "-":
                return None
        except:
            pass
        return self.raw_player

    @property
    def player_display(self):
        """Name to show in the log. The sheet text stays as it was written."""
        raw = (self.raw_player or "").strip()
        if raw in {"-", "—"}:
            raw = ""
        if raw:
            return raw
        if self.player_id and getattr(self, "player", None) and self.player.name:
            return self.player.name
        return ""

    @property
    def calculated_team(self):
        if self.team:
            return self.team.nickname
        try:
            if self.raw_team.strip() == "-":
                return None
        except:
            pass
        return self.raw_team

    @property
    def calculated_acquiring_team(self):
        if self.acquiring_team:
            return self.acquiring_team.nickname
        try:
            if self.raw_acquiring_team.strip() == "-":
                return None
        except:
            pass
        return self.raw_acquiring_team

    def set_player(self):
        if self.mlb_id and not self.player:
            try:
                self.player = Player.objects.get(mlb_id=self.mlb_id)
            except:
                pass

    def set_team(self):
        if self.raw_team and not self.team:
            from npl.transactions.clubs import team_for_label

            self.team = team_for_label(self.raw_team)

    def set_acquiring_team(self):
        if self.raw_acquiring_team and not self.acquiring_team:
            from npl.transactions.clubs import team_for_label

            self.acquiring_team = team_for_label(self.raw_acquiring_team)

    def save(self, *args, **kwargs):
        if self.raw_date and not self.date:
            self.date = parser.parse(self.raw_date)

        self.set_team()
        self.set_acquiring_team()
        self.set_player()

        super().save(*args, **kwargs)

class Contract(BaseModel):
    player = models.ForeignKey(Player, on_delete=models.CASCADE)
    team = models.ForeignKey(Team, on_delete=models.CASCADE)
    total_amount = models.IntegerField(blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    can_buyout = models.BooleanField(default=False)
    buyout = models.TextField(blank=True, null=True)
    total_years = models.IntegerField(blank=True, null=True)
    buyout_amount = models.IntegerField(blank=True, null=True)
    terms_pending = models.BooleanField(
        default=False,
        help_text="Italic salary or terms on the sheet: the contract is signed, but the terms are not final.",
    )

    class Meta:
        ordering = ['-total_years', '-total_amount']

    def __unicode__(self):
        return f"Contract: {self.player.name} to {self.team.nickname} — {self.total_years}y, ${self.total_amount}"

    def years(self):
        prefetched = getattr(self, "_prefetched_objects_cache", None) or {}
        if "contractyear_set" in prefetched:
            contract_years = list(self.contractyear_set.all())
        else:
            contract_years = list(ContractYear.objects.filter(contract=self))
        by_year = {item.year: item for item in contract_years}
        start = LeagueSettings.year()
        if not start:
            start = min(by_year) if by_year else None
        blank = {"amount": "-", "salary_class": "", "salary_label": ""}
        if not start:
            return [blank for _ in range(8)]
        return [by_year.get(year) or blank for year in range(int(start), int(start) + 8)]


class ContractYear(BaseModel):
    SALARY_CLASSES = (
        ("guaranteed", "Guaranteed"),
        ("club_option", "Club option"),
        ("vesting_option", "Vesting option"),
        ("player_option", "Player option or opt-out"),
        ("pre_arb_0", "Pre-arbitration, 0.000–0.171"),
        ("pre_arb_1", "Pre-arbitration, 1.000–1.171"),
        ("pre_arb_2", "Pre-arbitration, 2.000+"),
        ("arbitration", "Arbitration"),
        ("recall_hold", "Recall hold"),
        ("pending_fa", "Pending free agent"),
        ("pending_terms", "Terms pending"),
    )
    year = models.IntegerField()
    contract = models.ForeignKey(Contract, null=True, blank=True, on_delete=models.SET_NULL)
    amount = models.IntegerField()
    salary_class = models.CharField(max_length=32, choices=SALARY_CLASSES, default="guaranteed")
    declined = models.BooleanField(
        default=False,
        help_text=(
            "The club filed a decline for this club, player, or vesting option. "
            "The salary figure stays as written. It does not count as his salary."
        ),
    )
    decline_settled = models.BooleanField(
        default=False,
        help_text=(
            "Roster and cap for this declined option have been applied. "
            "A second pass does not credit the cap again."
        ),
    )

    class Meta:
        ordering = ["year"]

    def __unicode__(self):
        return f"{self.year}: {self.contract.player.name}"

    @property
    def salary_label(self):
        return dict(self.SALARY_CLASSES).get(self.salary_class, "")

class Collection(BaseModel):
    name = models.CharField(max_length=255)
    slug = models.CharField(max_length=255)

    class Meta:
        ordering = ["-name"]

    def __unicode__(self):
        return f"{self.name}"

    def slugify(self):
        self.slug = slugify(self.name)

    def save(self, *args, **kwargs):
        self.slugify()

        super().save(*args, **kwargs)

    @property
    def pages(self):
        return Page.objects.filter(collection=self)

class Page(BaseModel):
    title = models.CharField(max_length=255)
    slug = models.CharField(max_length=255)
    collection = models.ForeignKey(Collection, on_delete=models.SET_NULL, blank=True, null=True)
    summary = QuillField(blank=True,null=True)
    body = QuillField()

    class Meta:
        ordering = ["-title"]

    def __unicode__(self):
        return f"{self.title} — {self.last_modified}"

    def slugify(self):
        self.slug = slugify(self.title)

    def save(self, *args, **kwargs):
        self.slugify()

        super().save(*args, **kwargs)


class Event(BaseModel):
    date = models.DateField()
    title = models.CharField(max_length=255)
    collection = models.ForeignKey(Collection, on_delete=models.SET_NULL, blank=True, null=True)
    body = QuillField(blank=True, null=True)

    class Meta:
        ordering = ['-date']

    def __unicode__(self):
        return f"{self.date}: {self.title}"


class Auction(BaseModel):
    player = models.ForeignKey(Player, null=True, on_delete=models.SET_NULL)
    closes = models.DateTimeField()
    # Track whether this is a nomination or a binding auction
    is_nomination = models.BooleanField(default=False, help_text="Nominations are non-binding; bids are required to win")
    # Auction-specific settings
    min_bid = models.IntegerField(default=1, help_text="Minimum bid amount in dollars or whole points")
    IN_SEASON = "in_season_dollars"
    OFFSEASON = "offseason_points"
    IFA = "ifa_dollars"
    MLC = "mlc_points"
    AUCTION_KIND_CHOICES = (
        (IN_SEASON, "In-season free agency (dollars)"),
        (OFFSEASON, "Offseason free agency (points)"),
        (IFA, "IFA (dollars)"),
        (MLC, "Minor-league contract (points)"),
    )
    auction_kind = models.CharField(
        max_length=32, choices=AUCTION_KIND_CHOICES, default=IN_SEASON
    )
    DOLLARS = "dollars"
    POINTS = "points"
    BID_UNIT_CHOICES = (
        (DOLLARS, "Dollars"),
        (POINTS, "Points"),
    )
    bid_unit = models.CharField(max_length=16, choices=BID_UNIT_CHOICES, default=DOLLARS)
    resulting_proposal = models.ForeignKey(
        "TransactionProposal",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="source_auction",
    )
    # Open bidding is the offseason and IFA auction (NPL Rules 2.5, 6.2.2,
    # 7.2.4): everyone sees the price, clubs may raise their bid, each bid
    # is a maximum the site bids up to, and late bids extend the clock.
    # The in-season auction stays blind with one bid per club.
    open_bidding = models.BooleanField(
        default=False,
        help_text="Offseason or IFA auction: visible price, rebids, proxy bidding and extensions.",
    )
    opens = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When bidding opens. Blank means it is open now.",
    )
    original_closes = models.DateTimeField(blank=True, null=True)
    opening_bid = models.DecimalField(
        max_digits=12,
        decimal_places=1,
        blank=True,
        null=True,
        help_text="Open bidding: the minimum bid, in points (tenths allowed) or whole dollars.",
    )
    increment = models.DecimalField(
        max_digits=12,
        decimal_places=1,
        blank=True,
        null=True,
        help_text="Open bidding: a fixed raise. Blank uses the points table (0.1, 1, 5 or 10 by price).",
    )
    QUALIFYING_OFFER = "qo"
    PLAYER_OPTION = "player_option"
    OPT_OUT = "opt_out"
    HOLDING_CHOICES = (
        (QUALIFYING_OFFER, "Qualifying offer"),
        (PLAYER_OPTION, "Player option"),
        (OPT_OUT, "Opt-out"),
    )
    holding_status = models.CharField(max_length=16, choices=HOLDING_CHOICES, blank=True, default="")
    holding_team = models.ForeignKey(
        "Team",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="held_auctions",
        help_text="QO, player option or opt-out: the club he stays with if nobody bids (Rule 5.7.2).",
    )
    result_note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ['-closes']

    def time_left(self):
        now = datetime.datetime.now(pytz.timezone('US/Eastern'))
        if self.closes >= now:
            return self.closes - now
        return None

    def __unicode__(self):
        return f"{self.player.name} @ {self.closes}"

    def is_expired(self):
        """Check if auction has expired"""
        if self.closes is None:
            return False
        now = datetime.datetime.now(pytz.timezone('US/Eastern'))
        return self.closes < now

    def _bids(self):
        """Bids high to low, loaded once per auction instance.

        Pages that prefetch mlbauctionbid_set pay nothing extra here.
        """
        cached = getattr(self, "_bid_cache", None)
        if cached is not None:
            return cached
        prefetched = getattr(self, "_prefetched_objects_cache", None) or {}
        if "mlbauctionbid_set" in prefetched:
            bids = list(self.mlbauctionbid_set.all())
            bids.sort(key=lambda bid: bid.max_bid or 0, reverse=True)
        else:
            bids = list(
                MLBAuctionBid.objects.filter(auction=self)
                .select_related("team")
                .order_by("-max_bid")
            )
        self._bid_cache = bids
        return bids

    def has_bids(self):
        """Check if auction has any valid bids"""
        return bool(self._bids())

    def max_bid(self):
        """Get the highest bid - for internal use only (blind auction)"""
        bids = self._bids()
        if bids:
            return {"team_id": bids[0].team.pk, "bid": bids[0].max_bid}
        return {"team_id": None, "bid": 0}

    def winning_bid(self):
        """Calculate the winning bid amount (second highest + $1, or max if only one bid)"""
        bids = self._bids()
        if len(bids) == 0:
            return {"team_id": None, "bid": 0, "winning_amount": 0}
        elif len(bids) == 1:
            # Only one bid - they win at their bid amount
            return {
                "team_id": bids[0].team.pk,
                "bid": bids[0].max_bid,
                "winning_amount": bids[0].max_bid
            }
        else:
            # Multiple bids - winner pays second highest + $1
            return {
                "team_id": bids[0].team.pk,
                "bid": bids[0].max_bid,
                "winning_amount": bids[1].max_bid + 1
            }

    def leading_bid(self):
        """
        For display purposes during live auction.
        In blind auctions, this should return minimal info.
        """
        if self.is_expired():
            # After expiration, show winning bid
            return self.winning_bid()
        else:
            # During live auction, only show if there are bids (blind auction)
            if self.has_bids():
                return {"team_id": "Hidden", "bid": "Hidden", "winning_amount": "Hidden"}
            else:
                return {"team_id": None, "bid": self.min_bid, "winning_amount": self.min_bid}

    def bid_count(self):
        """Get total number of bids on this auction"""
        return len(self._bids())

    def winning_team(self):
        """Get the winning team object if auction is expired and has bids"""
        if not self.is_expired():
            return None
        winning_info = self.winning_bid()
        team_id = winning_info.get("team_id")
        if not team_id:
            return None
        for bid in self._bids():
            if bid.team_id == team_id:
                return bid.team
        return None

    def current_min_bid(self):
        """Get the current minimum bid (either base min_bid or second highest + 1)"""
        if not self.has_bids():
            return self.min_bid
        
        # During live auction, min bid remains the same
        # After expiration, show what the winning amount would be
        if self.is_expired():
            return self.winning_bid()['winning_amount']
        return self.min_bid

    def status_display(self):
        """Get display status for the auction"""
        if self.is_expired():
            if self.has_bids():
                winning_team = self.winning_team()
                return winning_team.short_name if winning_team else "Unknown"
            else:
                return "Unsigned"
        else:
            return "-"  # Active auction

    def time_remaining_display(self):
        """Get formatted time remaining with negative values for expired auctions"""
        now = datetime.datetime.now(pytz.timezone('US/Eastern'))
        
        if self.closes:
            delta = self.closes - now
            total_seconds = int(delta.total_seconds())
            
            # Calculate hours, minutes, seconds
            hours = abs(total_seconds) // 3600
            minutes = (abs(total_seconds) % 3600) // 60
            seconds = abs(total_seconds) % 60
            
            time_str = f"{hours}:{minutes:02d}:{seconds:02d}"
            
            if total_seconds < 0:
                return f"-{time_str}"
            else:
                return time_str
        return "Unknown"

    def _team_for_user(self, user):
        if not user.is_authenticated:
            return None
        return Team.objects.filter(owners__user=user).only("id").first()

    def user_has_bid(self, user):
        """Check if user has already placed a bid on this auction"""
        team = self._team_for_user(user)
        if team is None:
            return False
        return any(bid.team_id == team.id for bid in self._bids())

    def user_bid_amount(self, user):
        """Get the bid amount for a specific user's team"""
        team = self._team_for_user(user)
        if team is None:
            return None
        for bid in self._bids():
            if bid.team_id == team.id:
                return bid.max_bid
        return None

    def minimum_label(self):
        if self.open_bidding:
            from npl import open_auctions

            return open_auctions.format_amount(self, open_auctions.opening(self))
        return f"${self.min_bid or 0:,}"

    def is_open_now(self):
        now = datetime.datetime.now(pytz.timezone('US/Eastern'))
        return (self.opens is None or self.opens <= now) and not self.is_expired()

    def user_can_bid(self, user):
        """Check if user can place a bid on this auction"""
        if not user.is_authenticated or self.is_expired():
            return False
        if self.open_bidding:
            return self.is_open_now()
        
        # Can't bid if already have a bid
        return not self.user_has_bid(user)


class PlayerNomination(BaseModel):
    """
    Track player nominations for auctions.
    Links to the nomination auction and stores who nominated and why.
    """
    auction = models.OneToOneField(Auction, on_delete=models.CASCADE, related_name='nomination_details')
    nominating_team = models.ForeignKey(Team, on_delete=models.CASCADE)
    reason = models.TextField(blank=True, null=True, help_text="Reason for nomination (optional)")
    
    class Meta:
        ordering = ['-created']
    
    def __unicode__(self):
        return f"{self.nominating_team.short_name} nominated {self.auction.player.name}"


class MLBAuctionBid(BaseModel):
    team = models.ForeignKey(Team, on_delete=models.CASCADE)
    auction = models.ForeignKey(Auction, on_delete=models.CASCADE)
    max_bid = models.IntegerField(help_text="Bid amount in dollars or whole points")
    max_bid_decimal = models.DecimalField(
        max_digits=6,
        decimal_places=1,
        blank=True,
        null=True,
        help_text="Minor-league contract bids, in tenths of a point (maximum 9.9).",
    )
    # Open bidding keeps one row per club holding its current maximum.
    # max_reached_at breaks ties: the club that got there first leads.
    max_reached_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        unique_together = ['team', 'auction']

    def value(self):
        """The bid as a Decimal: points with tenths, or whole dollars."""
        from decimal import Decimal

        if self.max_bid_decimal is not None:
            return Decimal(self.max_bid_decimal)
        return Decimal(self.max_bid or 0)

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.auction and self.auction.open_bidding:
            # npl.open_auctions.place_bid checks open-bidding rules.
            return
        # Validate bid amount is positive and meets minimum
        if self.auction and self.auction.auction_kind == Auction.MLC:
            if self.max_bid_decimal is None or self.max_bid_decimal <= 0:
                raise ValidationError("Minor-league bids are tenths of a point, up to 9.9")
            if self.max_bid_decimal > 9.9:
                raise ValidationError("Minor-league contract bids cannot exceed 9.9 points")
        elif self.max_bid <= 0:
            raise ValidationError("Bid must be a positive dollar amount")
        elif self.auction and self.max_bid < self.auction.min_bid:
            raise ValidationError(f"Bid must be at least ${self.auction.min_bid}")
        
        # Validate auction is still active
        if self.auction and self.auction.is_expired():
            raise ValidationError("Cannot bid on expired auction")
        
        # Validate this is not a nomination-only auction
        if self.auction and self.auction.is_nomination:
            raise ValidationError("This is a nomination only - no bidding allowed")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __unicode__(self):
        return f"{self.auction} > {self.team.nickname} (${self.max_bid})"

class AuctionBidLog(BaseModel):
    """Every bid a club makes in an open auction, accepted or not."""

    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="bid_log")
    team = models.ForeignKey(Team, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=12, decimal_places=1)
    accepted = models.BooleanField(default=False)
    message = models.CharField(max_length=255, blank=True, default="")
    price_after = models.DecimalField(max_digits=12, decimal_places=1, blank=True, null=True)
    closes_after = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created"]

    def __unicode__(self):
        return f"{self.team} bid {self.amount} on {self.auction_id}"


class AuctionMinimum(BaseModel):
    """The minimum bid from a date on (Rule 7.2.4.3 and the offseason calendar).

    An auction takes the minimum in effect on the day it posts. A points
    minimum under 11 opens minor-league contract bids (0.1 to 9.9).
    """

    OFFSEASON = "offseason"
    IFA = "ifa"
    KIND_CHOICES = ((OFFSEASON, "Offseason free agency (points)"), (IFA, "IFA (dollars)"))
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, default=OFFSEASON)
    starts = models.DateField()
    minimum = models.DecimalField(max_digits=12, decimal_places=1)
    increment = models.DecimalField(
        max_digits=12,
        decimal_places=1,
        blank=True,
        null=True,
        help_text="IFA: the fixed raise for auctions posted in this period. Points use the table.",
    )
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["kind", "starts"]

    def __unicode__(self):
        return f"{self.get_kind_display()} from {self.starts}: {self.minimum}"

    @classmethod
    def in_effect(cls, kind, day):
        return cls.objects.filter(kind=kind, starts__lte=day).order_by("-starts", "-id").first()


class DraftPick(BaseModel):
    AA_TYPE = "aa"
    OPEN_TYPE = "open"
    BALANCE_TYPE = "balance"
    RULE4_TYPE = "rule4"
    DRAFT_TYPE_CHOICES = (
        (AA_TYPE, "aa"),
        (OPEN_TYPE, "open"),
        (BALANCE_TYPE, "balance"),
        (RULE4_TYPE, "Rule 4"),
    )
    draft_type = models.CharField(max_length=255, choices=DRAFT_TYPE_CHOICES, null=True)
    draft_round = models.IntegerField(null=True)
    year = models.CharField(max_length=4)
    pick_number = models.IntegerField(null=True, blank=True)
    overall_pick_number = models.IntegerField(null=True, blank=True)
    OFFSEASON = "offseason"
    MIDSEASON = "midseason"
    SEASON_CHOICES = (
        (OFFSEASON, "offseason"),
        (MIDSEASON, "midseason"),
    )
    season = models.CharField(max_length=255, choices=SEASON_CHOICES)
    slug = models.CharField(max_length=255, null=True, blank=True)
    team = models.ForeignKey(
        Team, on_delete=models.SET_NULL, blank=True, null=True, related_name="draftpick_team"
    )
    team_name = models.CharField(max_length=255, blank=True, null=True)
    player = models.ForeignKey(Player, on_delete=models.SET_NULL, blank=True, null=True)
    player_name = models.CharField(max_length=255, blank=True, null=True)
    pick_notes = models.TextField(blank=True, null=True)
    original_team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="original_team",
    )
    skipped = models.BooleanField(default=False)
    # Rule 4 picks come from the league's draft sheet. sheet_pick_id is its
    # DPID column (year.original club.round, e.g. 2027.15.1), the key the
    # loader matches on. round_label keeps the sheet's round, which is 1.1
    # for PPI and 1.2 / 2.1 for the compensation rounds.
    sheet_pick_id = models.CharField(max_length=32, blank=True, null=True, db_index=True)
    round_label = models.CharField(max_length=16, blank=True, null=True)
    slot_value = models.IntegerField(blank=True, null=True)

    class Meta:
        ordering = ["-year", "-season", "draft_type", "draft_round", "pick_number"]

    ROUND_NAMES = {"1.1": "PPI", "1.2": "Comp A", "2.1": "Comp B"}

    @property
    def round_name(self):
        label = self.round_label or (str(self.draft_round) if self.draft_round else "")
        if label in self.ROUND_NAMES:
            return self.ROUND_NAMES[label]
        return f"Round {label}" if label else "Round ?"

    @property
    def is_used(self):
        return bool(self.player_id or self.player_name or self.skipped)

    @property
    def label(self):
        """How the pick reads in a trade, e.g. '2027 Rule 4, Round 1, #14 (Tobacconists)'."""
        if self.draft_type != self.RULE4_TYPE:
            return self.slug or f"{self.year} pick"
        parts = [f"{self.year} Rule 4", self.round_name]
        if self.overall_pick_number:
            parts.append(f"#{self.overall_pick_number}")
        text = ", ".join(parts)
        if self.original_team_id:
            text += f" ({self.original_team.short_name})"
        return text

    def __unicode__(self):
        return "%s %s %s (%s)" % (self.year, self.season, self.slug, self.team)

    def to_api_obj(self):
        payload = {}
        payload['draft_type'] = self.draft_type
        payload['draft_round'] = self.draft_round
        payload['year'] = self.year
        payload['pick_number'] = self.pick_number
        payload['overall_pick_number'] = self.overall_pick_number
        payload['season'] = self.season
        payload['slug'] = self.slug
        payload['team_name'] = self.team_name
        payload['player_name'] = self.player_name
        payload['skipped'] = self.skipped
        payload['original_team'] = None
        payload['team'] = None
        payload['player'] = None

        if self.original_team:
            payload['original_team'] = self.original_team.to_api_obj()

        if self.team:
            payload['team'] = self.team.to_api_obj()

        if self.player:
            payload['player'] = self.player.to_api_obj()

        return payload

    def slugify(self):
        if self.draft_type == self.RULE4_TYPE:
            self.slug = self.label
            return

        if self.draft_type == "aa":
            dt = "AA"

        if self.draft_type == "open":
            dt = "OP"

        if self.draft_type == "balance":
            dt = "CB"

        self.slug = f"{self.original_team} {dt}{self.draft_round}"
        if self.player:
            self.slug = (
                f"{self.original_team} {dt}{self.draft_round} ({self.player.name})"
            )

    def set_overall_pick_number(self):
        if self.draft_type == self.RULE4_TYPE:
            # The draft sheet numbers Rule 4 picks itself.
            return
        if self.pick_number:
            rnd = self.draft_round - 1
            self.overall_pick_number = self.pick_number + (rnd * 16)

    def set_original_team(self):
        if not self.original_team and self.team:
            self.original_team = self.team

    def set_player_name(self):
        if self.player:
            self.player_name = self.player.name

    def save(self, *args, **kwargs):
        ## Need to comment this part out if saving archived draft picks
        ## that have a player name only but not a player object
        ## so that players are not swapped to a different team.
        if self.player and self.team:
            if not self.player.team:
                self.player.team = self.team
                self.player.save()

            if self.player.team and self.player.team != self.team:
                self.player.team = self.team
                self.player.save()

        self.set_original_team()
        self.set_overall_pick_number()
        self.slugify()
        self.set_player_name()

        super().save(*args, **kwargs)


class Trade(BaseModel):
    """
    On the frontend, there will just be two slots for teams
    and then slots for players and picks that can be selected from.
    On save, the view will create the Trade object and then two
    related TradeReceipt objects containing the players and picks.

    ``public_id`` is the id the site shows. It is a UUID so backfilled
    deals and newly posted deals share one kind of id. Ledger lines keep
    the numeric primary key as their foreign key.
    """

    public_id = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
        help_text="Stable id for this trade. Shown on the transaction log.",
    )
    date = models.DateField()
    season = models.IntegerField(blank=True, null=True)
    trade_summary = models.TextField(blank=True, null=True)
    trade_cache = models.JSONField(blank=True, null=True)
    teams = models.ManyToManyField(Team, blank=True)

    def __unicode__(self):
        names = [team.short_name for team in self.teams.all() if team.short_name]
        if len(names) == 2:
            clubs = f"{names[0]} and {names[1]}"
        elif len(names) > 2:
            clubs = ", ".join(names[:-1]) + f", and {names[-1]}"
        elif names:
            clubs = names[0]
        else:
            clubs = ""
        when = self.date.isoformat() if self.date else ""
        return f"Trade {self.public_id} {when} {clubs}".strip()

    def set_season(self):
        if self.date:
            self.season = self.date.year

    def set_teams(self):
        if self.reciepts():
            for r in self.reciepts():
                self.teams.add(r.team)

    def set_trade_summary(self):
        if self.reciepts():
            cache = {}

            t1 = self.reciepts()[0]
            t2 = self.reciepts()[1]

            cache[t1.team.abbreviation.lower()] = t1
            cache[t2.team.abbreviation.lower()] = t2

            self.trade_cache = self.summary_dict()

    def save(self, *args, **kwargs):
        self.set_season()
        super().save(*args, **kwargs)

    def reciepts(self):
        return TradeReceipt.objects.filter(trade=self)

    def summary_html(self):
        t1 = self.reciepts()[0]
        t2 = self.reciepts()[1]

        return "<td>%s</td><td style='text-align: left;'>%s</td><td>%s</td><td style='text-align: left;'>%s</td><td>%s</td>" % (
            self.date,
            "<a href='/teams/%s/'>%s</a>"
            % (t1.team.abbreviation.lower(), t1.team.abbreviation),
            ", ".join(
                [
                    "%s <a href='/players/%s/'>%s</a>" % (p.position, p.id, p.name)
                    for p in t2.players.all()
                ]
                + [f"{p.year} {p.season } {p.slug}" for p in t2.picks.all()]
            ),
            "<a href='/teams/%s/'>%s</a>"
            % (t2.team.abbreviation.lower(), t2.team.abbreviation),
            ", ".join(
                [
                    "%s <a href='/players/%s/'>%s</a>" % (p.position, p.id, p.name)
                    for p in t1.players.all()
                ]
                + [f"{p.year} {p.season } {p.slug}" for p in t1.picks.all()]
            ),
        )

    def summary_dict(self):
        t1 = self.reciepts()[0]
        t2 = self.reciepts()[1]

        return {
            "date": f"{self.date.year}-{self.date.month}-{self.date.day}",
            "t1_abbr": t1.team.abbreviation,
            "t1_players": [
                {"pos": p.position, "name": p.name, "id": p.id}
                for p in t2.players.all()
            ],
            "t1_picks": [f"{p.slug}" for p in t2.picks.all()],
            "t2_abbr": t2.team.abbreviation,
            "t2_players": [
                {"pos": p.position, "name": p.name, "id": p.id}
                for p in t1.players.all()
            ],
            "t2_picks": [f"{p.slug}" for p in t1.picks.all()],
        }

    def summary(self):
        t1 = self.reciepts()[0]
        t2 = self.reciepts()[1]

        return "%s: %s sends %s to %s for %s" % (
            self.date,
            t1.team.abbreviation,
            ", ".join(
                ["%s %s" % (p.position, p.name) for p in t2.players.all()]
                + [f"{p.slug}" for p in t2.picks.all()]
            ),
            t2.team.abbreviation,
            ", ".join(
                ["%s %s" % (p.position, p.name) for p in t1.players.all()]
                + [f"{p.year} {p.season } {p.slug}" for p in t1.picks.all()]
            ),
        )


class TradeReceipt(BaseModel):
    trade = models.ForeignKey(Trade, on_delete=models.SET_NULL, null=True)
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, null=True, related_name="tradereceipt_team")
    players = models.ManyToManyField(Player, related_name="players", blank=True)
    picks = models.ManyToManyField(DraftPick, related_name="picks", blank=True)

    def __unicode__(self):
        if self.trade:
            return "Trade %s: %s" % (self.trade.public_id, self.team)
        return self.team.abbreviation

    def summary(self):
        return ", ".join(
            ["%s %s" % (p.position, p.name) for p in self.players.all()]
            + [f"{p.slug}" for p in self.picks.all()]
        )

    def summary_html(self):
        return ", ".join(
            [
                "<a class='has-text-weight-semibold' href='/players/%s/'>%s %s</a>"
                % (p.id, p.position, p.name)
                for p in self.players.all()
            ]
            + [f"{p.slug}" for p in self.picks.all()]
        )

    @staticmethod
    def set_team(sender, instance, action, reverse, model, pk_set, **kwargs):
        team = instance.team
        trade = instance.trade
        trade.teams.add(team)
        trade.save()

    @staticmethod
    def trade_pick(sender, instance, action, reverse, model, pk_set, **kwargs):

        # when loading fixtures, do not try to update the team reference for a pick
        if not os.environ.get("ULMG_FIXTURES", None):
            if action == "post_add":
                team = instance.team
                for p in pk_set:
                    obj = DraftPick.objects.get(id=p)
                    obj.team = instance.team
                    obj.save()

    @staticmethod
    def trade_player(sender, instance, action, reverse, model, pk_set, **kwargs):

        # when loading fixtures, do not try to update the team reference for a player
        if not os.environ.get("ULMG_FIXTURES", None):
            if action == "post_add":
                team = instance.team
                for p in pk_set:
                    obj = Player.objects.get(id=p)
                    obj.is_reserve = False
                    obj.is_1h_c = False
                    obj.is_1h_p = False
                    obj.is_1h_pos = False
                    obj.is_2h_c = False
                    obj.is_2h_p = False
                    obj.is_2h_pos = False
                    obj.is_35man_roster = False
                    obj.is_mlb = False
                    obj.is_aaa_roster = False
                    obj.is_protected = False
                    obj.is_owned = True
                    obj.team = instance.team
                    obj.save()


m2m_changed.connect(
    receiver=TradeReceipt.trade_player, sender=TradeReceipt.players.through
)
m2m_changed.connect(receiver=TradeReceipt.trade_pick, sender=TradeReceipt.picks.through)


class TradeSummary(BaseModel):
    season = models.CharField(max_length=255, blank=True, null=True)
    summary = models.TextField(blank=True, null=True)
    PLAYERS = "players only"
    PICKS = "players and picks"
    TRADE_TYPE_CHOICES = (
        (PLAYERS, "players only"),
        (PICKS, "players and picks"),
    )
    trade_type = models.CharField(max_length=255, choices=TRADE_TYPE_CHOICES)

    def __unicode__(self):
        return "%s: %s (%s)" % (self.season, self.trade_type, self.pk)

    class Meta:
        ordering = ["-season", "trade_type"]


class Wishlist(BaseModel):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="wishlist_team")

    def __unicode__(self):
        return f"{self.team}"


class WishlistPlayer(BaseModel):
    """
    Denormalized player record for wishlists
    """
    COL_LVL = "COL"
    HS_LVL = "HS"
    MLB_LVL = "MLB"
    MINOR_LVL = "MINORS"
    NPB_LVL = "NPB"
    KBO_LVL = "KBO"
    INTAM_LVL = "INT-AM"
    PLAYER_LEVEL_CHOICES = (
        (COL_LVL, "col"),
        (HS_LVL, "hs"),
        (MLB_LVL, "mlb"),
        (MINOR_LVL, "minors"),
        (NPB_LVL, "npb"),
        (KBO_LVL, "kbo"),
        (INTAM_LVL, "int-am"),
    )

    PRO_TYPE = "PRO"
    AM_TYPE = "AM"
    INT_TYPE = "INT"
    PLAYER_TYPE_CHOICES = (
        (PRO_TYPE, "pro"),
        (AM_TYPE, "am"),
        (INT_TYPE, "int"),
    )

    player = models.ForeignKey(Player, on_delete=models.CASCADE)
    wishlist = models.ForeignKey(Wishlist, on_delete=models.CASCADE)
    rank = models.IntegerField(blank=True, null=True)
    tier = models.IntegerField(blank=True, null=True)
    note = models.TextField(blank=True, null=True)
    tags = ArrayField(models.CharField(max_length=255), blank=True, null=True)
    player_type = models.CharField(max_length=255, choices=PLAYER_TYPE_CHOICES, blank=True, null=True)
    player_school = models.CharField(max_length=255, blank=True, null=True)
    player_level = models.CharField(max_length=255, choices=PLAYER_LEVEL_CHOICES, blank=True, null=True)
    player_year = models.IntegerField(blank=True, null=True)
    player_fv = models.IntegerField(blank=True, null=True)
    player_risk = models.IntegerField(blank=True, null=True)
    interesting = models.BooleanField(default=False)

    stats = models.JSONField(null=True, blank=True)

    def __unicode__(self):
        return f"{self.player} [{self.rank}]"

    @property
    def owner_name(self):
        return self.wishlist.owner.name

    def save(self, *args, **kwargs):
        self.stats = self.player.stats

        super().save(*args, **kwargs)

    class Meta:
        ordering = ['wishlist', 'rank', 'player']


class TransactionSubmission(BaseModel):
    """User-submitted transactions for review and approval"""
    user = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='submitted_transactions')
    team = models.ForeignKey(Team, on_delete=models.CASCADE)
    transaction_type = models.CharField(max_length=50)
    
    # Flexible JSON field to store all form data
    form_data = models.JSONField()
    
    # Status tracking
    STATUS_CHOICES = [
        ('pending', 'Pending Review'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('processed', 'Processed'),
    ]
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    
    # Admin notes
    admin_notes = models.TextField(blank=True, null=True)
    reviewed_by = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_transactions')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    
    # Processing deadline (Mondays at 1 PM EST)
    processing_week = models.DateField(help_text="Week this transaction will be processed")
    
    class Meta:
        ordering = ['-created']
    
    def __str__(self):
        return f"{self.team.short_name} - {self.transaction_type} - {self.status}"
    
    @property
    def transaction_display(self):
        """Human readable transaction type"""
        type_map = {
            'offseason': 'Offseason Transactions',
            'injured_list': 'Injured List',
            'option_minors': 'Option to Minor Leagues',
            'purchase_contract': 'Purchase a Contract',
            'recall_option': 'Recall an Option',
            'release_player': 'Release Player',
            'non_tender': 'Non-Tender',
            'waiver_request': 'Waiver Request',
            'waiver_claim': 'Waiver Claim',
            'limbo_assignment': 'In Limbo Assignment',
            'restricted_list': 'Restricted List',
            'foreign_retirement': 'Foreign/Retirement/Death',
        }
        return type_map.get(self.transaction_type, self.transaction_type.title())


RUN_RUNNING = "running"
RUN_SUCCESS = "success"
RUN_FAILED = "failed"
RUN_STATUS_CHOICES = [
    (RUN_RUNNING, "Running"),
    (RUN_SUCCESS, "Succeeded"),
    (RUN_FAILED, "Failed"),
]


class ScheduledJob(BaseModel):
    """
    A management command run from the admin.
    Recurring jobs follow a cron rule. A one-off runs at `run_at` and then turns off.
    """

    RECURRING = "recurring"
    ONCE = "once"
    MODE_CHOICES = [
        (RECURRING, "Recurring"),
        (ONCE, "One-off"),
    ]

    name = models.CharField(max_length=200)
    command = models.CharField(
        max_length=128,
        help_text="Management command to run. The list is every command Django can see, except this scheduler.",
    )
    args = models.TextField(
        blank=True,
        default="",
        help_text="Flags and arguments, written as on the command line. Example: --season 2025 --dry-run",
    )
    mode = models.CharField(
        max_length=16,
        choices=MODE_CHOICES,
        default=RECURRING,
        help_text="Recurring jobs repeat on the cron rule. A one-off runs once, then turns itself off.",
    )
    cron = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Five-field cron rule, in the site timezone. Example: 0 * * * * runs at the start of every hour.",
    )
    run_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When a one-off job should run.",
    )
    enabled = models.BooleanField(
        default=True,
        help_text="While this is off, the scheduler skips the job.",
    )
    is_running = models.BooleanField(default=False)
    max_runtime_minutes = models.PositiveIntegerField(
        default=180,
        validators=[MinValueValidator(1)],
        help_text="If a run is still marked running after this many minutes, the next tick treats it as failed.",
    )
    next_run = models.DateTimeField(blank=True, null=True)
    last_started = models.DateTimeField(blank=True, null=True)
    last_finished = models.DateTimeField(blank=True, null=True)
    last_status = models.CharField(max_length=16, blank=True, default="", choices=RUN_STATUS_CHOICES)
    last_error = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["name"]
        verbose_name = "scheduled job"
        verbose_name_plural = "scheduled jobs"
        indexes = [
            models.Index(fields=["enabled", "is_running", "next_run"]),
        ]

    def __unicode__(self):
        return self.name

    def clean(self):
        super().clean()
        from npl.scheduler import available_commands, following_run, split_args

        errors = {}
        if self.command not in set(available_commands()):
            errors["command"] = "Pick a management command the scheduler can run."
        if self.args:
            try:
                split_args(self.args)
            except ValueError as exc:
                errors["args"] = f"Could not read these flags: {exc}"
        if self.mode == self.ONCE:
            if not self.run_at:
                errors["run_at"] = "A one-off job needs a time to run."
        elif self.mode == self.RECURRING:
            if not (self.cron or "").strip():
                errors["cron"] = "A recurring job needs a cron rule."
            else:
                try:
                    following_run(self.cron)
                except ValueError as exc:
                    errors["cron"] = str(exc)
        else:
            errors["mode"] = "Choose recurring or one-off."
        if errors:
            raise ValidationError(errors)


class JobRun(BaseModel):
    """One execution of a scheduled job, with the output kept for less than a week."""

    RUNNING = RUN_RUNNING
    SUCCESS = RUN_SUCCESS
    FAILED = RUN_FAILED

    job = models.ForeignKey(ScheduledJob, on_delete=models.CASCADE, related_name="runs")
    status = models.CharField(max_length=16, choices=RUN_STATUS_CHOICES, default=RUNNING)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(blank=True, null=True)
    stdout = models.TextField(blank=True, default="")
    stderr = models.TextField(blank=True, default="")
    error = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-started_at"]
        verbose_name = "job log"
        verbose_name_plural = "job logs"
        indexes = [
            models.Index(fields=["started_at"]),
            models.Index(fields=["job", "started_at"]),
        ]

    def __unicode__(self):
        return f"{self.job.name} ({self.get_status_display()})"


from npl.transaction_models import (  # noqa: E402,F401
    ApiToken,
    DraftSession,
    FreeAgentListing,
    InLimboAssignment,
    InjuredListStint,
    MinorLeagueOptOut,
    RestrictedListStint,
    RosterCorrection,
    Rule4Slot,
    Rule5Selection,
    TransactionAsset,
    TransactionParty,
    TransactionProposal,
    TransactionEdit,
    Waiver,
    WaiverClaim,
)
from npl.game_models import (  # noqa: E402,F401
    BullpenSlot,
    DefenseSub,
    LeaguePlatoonLine,
    LineupSlot,
    PinchHitRule,
    PinchRunRule,
    PlayerWeekCard,
    RotationSlot,
    ScheduleWeek,
    WeekGame,
    WeekSeries,
    WeeklyPlan,
    SimTeamSeason,
)

# Recalculate club books when contracts, the ledger, rosters, or the cap change.
from npl import payroll_signals  # noqa: E402,F401
