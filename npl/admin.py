import json

from django.contrib import admin, messages
from django import forms
from django.contrib.postgres.fields import JSONField
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html
from django.utils import timezone
from reversion.admin import VersionAdmin

from npl import models as _models
from npl.scheduler import available_commands, command_help, following_run
from npl.transactions.service import TransactionError, execute_proposal

from npl.models import (
    Team,
    Trade,
    Owner,
    Player,
    PlayerStatSeason,
    Contract,
    ContractYear,
    Transaction,
    TransactionType,
    Page,
    Collection,
    Event,
    Auction,
    MLBAuctionBid,
    PlayerNomination,
    TeamSeason,
    Season,
    LeagueSettings,
    QualifyingOfferAmount,
    SalaryCap,
    ClubLedgerEntry,
    League,
    Division,
    Wishlist,
    WishlistPlayer,
    ApiToken,
    TransactionProposal,
    TransactionParty,
    TransactionAsset,
    TransactionEdit,
    Waiver,
    WaiverClaim,
    DraftSession,
    FreeAgentListing,
    InLimboAssignment,
    RosterCorrection,
    InjuredListStint,
    RestrictedListStint,
    MinorLeagueOptOut,
    Rule4Slot,
    Rule5Selection,
    ScheduleWeek,
    WeekSeries,
    WeekGame,
    WeeklyPlan,
    PlayerWeekCard,
    SimTeamSeason,
    ScheduledJob,
    JobRun,
)

admin.site.site_title = "The NPL"
admin.site.site_header = "The NPL: Admin"
admin.site.index_title = "Administer The NPL Website"


class MLBAuctionBidInline(admin.TabularInline):
    model = MLBAuctionBid
    exclude = ("active",)
    extra = 0
    autocomplete_fields = ['team']
    readonly_fields = ('last_modified',)


@admin.register(Auction)
class AuctionAdmin(admin.ModelAdmin):
    model = Auction
    search_fields = ['player__name']
    list_display = ['player', 'auction_kind', 'open_bidding', 'opens', 'closes', 'is_nomination', 'min_bid', 'total_bids', 'has_bids', 'nominated_by', 'result_note', 'active']
    list_filter = ['active', 'open_bidding', 'auction_kind', 'is_nomination', 'closes']
    inlines = [MLBAuctionBidInline]
    autocomplete_fields = ['player']
    list_editable = ['active', 'is_nomination', 'min_bid']
    readonly_fields = ['total_bids', 'has_bids', 'winning_bid_info', 'nominated_by']
    
    def total_bids(self, obj):
        return MLBAuctionBid.objects.filter(auction=obj).count()
    total_bids.short_description = 'Total Bids'
    
    def has_bids(self, obj):
        return obj.has_bids()
    has_bids.boolean = True
    has_bids.short_description = 'Has Bids'
    
    def nominated_by(self, obj):
        try:
            nomination = PlayerNomination.objects.get(auction=obj)
            return f"{nomination.nominating_team.short_name}"
        except PlayerNomination.DoesNotExist:
            return "-"
    nominated_by.short_description = 'Nominated By'
    
    def winning_bid_info(self, obj):
        if obj.is_expired():
            winning_info = obj.winning_bid()
            if winning_info['team_id']:
                from npl.models import Team
                try:
                    team = Team.objects.get(pk=winning_info['team_id'])
                    return f"{team.full_name} - Max: ${winning_info['bid']:,}, Winning: ${winning_info['winning_amount']:,}"
                except Team.DoesNotExist:
                    return f"Team {winning_info['team_id']} - Max: ${winning_info['bid']:,}, Winning: ${winning_info['winning_amount']:,}"
            else:
                return "No bids"
        else:
            return "Auction still active"
    winning_bid_info.short_description = 'Winning Bid Info'
    
    actions = ['process_expired_auctions', 'approve_nominations', 'reject_nominations']
    
    def process_expired_auctions(self, request, queryset):
        """Action to process selected expired auctions"""
        processed_count = 0
        for auction in queryset:
            if auction.is_expired() and auction.active and not auction.is_nomination:
                winning_bid_info = auction.winning_bid()
                if winning_bid_info['team_id']:
                    from npl.management.commands.process_expired_auctions import close_auction

                    close_auction(
                        auction,
                        Team.objects.get(pk=winning_bid_info['team_id']),
                        winning_bid_info['winning_amount'],
                        winning_bid_info['bid'],
                    )
                    processed_count += 1
        
        if processed_count:
            self.message_user(request, f'Processed {processed_count} expired auctions.')
        else:
            self.message_user(request, 'No eligible auctions to process.')
    
    def approve_nominations(self, request, queryset):
        """Action to approve selected nominations (make them active auctions)"""
        approved_count = 0
        for auction in queryset:
            if auction.is_nomination and not auction.active:
                auction.active = True
                auction.is_nomination = False  # Convert to real auction
                auction.save()
                approved_count += 1
        
        if approved_count:
            self.message_user(request, f'Approved {approved_count} nominations as active auctions.')
        else:
            self.message_user(request, 'No eligible nominations to approve.')
    
    def reject_nominations(self, request, queryset):
        """Action to reject selected nominations"""
        rejected_count = 0
        for auction in queryset:
            if auction.is_nomination and not auction.active:
                auction.delete()
                rejected_count += 1
        
        if rejected_count:
            self.message_user(request, f'Rejected and deleted {rejected_count} nominations.')
        else:
            self.message_user(request, 'No eligible nominations to reject.')
    
    process_expired_auctions.short_description = "Process selected expired auctions"
    approve_nominations.short_description = "Approve selected nominations as auctions"
    reject_nominations.short_description = "Reject and delete selected nominations"


@admin.register(Event)
class EventAdmin(VersionAdmin):
    model = Event
    search_fields = ['title', 'body']
    list_display = ['date', 'title', 'collection', 'active']
    list_editable = ['active']
    list_filter = ['collection']
    autocomplete_fields = ['collection']
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "date",
                    "title",
                    "collection",
                    "body",
                    "active"
                ),
            },
        ),
    )

@admin.register(Collection)
class CollectionAdmin(admin.ModelAdmin):
    model = Collection
    search_fields = ["name"]
    list_display = ["name"]
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                ),
            },
        ),
    )

@admin.register(Page)
class PageAdmin(VersionAdmin):
    model = Page
    search_fields = ['title', 'body', 'collection']
    list_display = ['title', 'created', 'last_modified', 'collection']
    list_filter = ['collection']
    autocomplete_fields = ['collection']
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "title",
                    "summary",
                    "collection",
                    "body",
                    "active"
                ),
            },
        ),
    )

@admin.register(TransactionType)
class TransactionTypeAdmin(admin.ModelAdmin):
    model = TransactionType
    list_display = ['transaction_type', 'code', 'category', 'requires_agreement', 'requires_contract']
    search_fields = ['transaction_type', 'code']
    list_filter = ['category', 'requires_agreement', 'requires_contract']

AUDIT_FIELDS = (
    "date",
    "player_id",
    "team_id",
    "acquiring_team_id",
    "transaction_type_id",
    "notes",
    "cash_considerations",
    "mlb_id",
    "raw_player",
    "raw_team",
    "raw_acquiring_team",
    "raw_transaction_type",
    "impact_summary",
)


def _audit_value(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


class TransactionAdminForm(forms.ModelForm):
    director_note = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        label="Director note",
        help_text="Required when you change a posted transaction. The note is kept with the edit trail.",
    )

    class Meta:
        model = Transaction
        fields = (
            "date",
            "player",
            "team",
            "transaction_type",
            "acquiring_team",
            "notes",
            "cash_considerations",
            "mlb_id",
            "raw_player",
            "raw_team",
            "raw_acquiring_team",
            "raw_transaction_type",
        )

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk:
            changed = [name for name in self.changed_data if name != "director_note"]
            if changed and not (cleaned.get("director_note") or "").strip():
                self.add_error(
                    "director_note",
                    "Add a note explaining this change. It stays on the edit trail.",
                )
        return cleaned


class TransactionEditInline(admin.TabularInline):
    model = TransactionEdit
    extra = 0
    can_delete = False
    readonly_fields = ("editor", "note", "changes", "created")
    fields = ("created", "editor", "note", "changes")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Transaction)
class TransactionAdmin(VersionAdmin):
    form = TransactionAdminForm
    model = Transaction
    list_display = ['date', 'transaction_type', 'calculated_player', 'calculated_team']
    list_filter = ['date', 'team__short_name', 'transaction_type__transaction_type']
    autocomplete_fields = ['team', 'acquiring_team', 'player', 'transaction_type']
    readonly_fields = ["impact_summary"]
    inlines = [TransactionEditInline]
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "date",
                    "player",
                    "team",
                    "transaction_type",
                    "acquiring_team",
                    "cash_considerations",
                    "notes",
                    "impact_summary",
                    "director_note",
                ),
            },
        ),
    )

    def save_model(self, request, obj, form, change):
        note = (form.cleaned_data.get("director_note") or "").strip()
        before = {}
        if change and obj.pk:
            previous = Transaction.objects.get(pk=obj.pk)
            before = {field: _audit_value(getattr(previous, field)) for field in AUDIT_FIELDS}
        super().save_model(request, obj, form, change)
        if not change:
            return
        after = {field: _audit_value(getattr(obj, field)) for field in AUDIT_FIELDS}
        diff = {
            field: [before.get(field), after.get(field)]
            for field in AUDIT_FIELDS
            if before.get(field) != after.get(field)
        }
        if diff and note:
            TransactionEdit.objects.create(
                transaction=obj,
                editor=request.user,
                note=note,
                changes=diff,
            )
            request.director_note = note

    def log_change(self, request, obj, message):
        note = getattr(request, "director_note", "")
        if note:
            message = note
        return super().log_change(request, obj, message)


class LedgerReceiptInline(admin.TabularInline):
    model = Transaction
    fk_name = "trade"
    extra = 0
    can_delete = False
    fields = ("date", "team", "raw_player", "player", "acquiring_team", "notes")
    readonly_fields = ("date", "team", "raw_player", "player", "acquiring_team", "notes")
    show_change_link = True

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Trade)
class TradeAdmin(admin.ModelAdmin):
    list_display = ["public_id", "date", "season"]
    list_filter = ["date"]
    readonly_fields = ["public_id"]
    filter_horizontal = ["teams"]
    inlines = [LedgerReceiptInline]
    date_hierarchy = "date"


class ContractYearInline(admin.TabularInline):
    model = ContractYear
    exclude = ("active",)
    extra = 0

@admin.register(Contract)
class ContractAdmin(admin.ModelAdmin):
    model = Contract
    list_display = ["player", "total_years", "total_amount", "team"]
    list_filter = ["team", "total_years"]
    autocomplete_fields = ['team', 'player']
    inlines = [ContractYearInline]

@admin.register(Player)
class PlayerAdmin(admin.ModelAdmin):
    model = Player
    list_display = ['last_name', 'first_name', 'position', 'team', 'mlb_org', 'mlb_id']
    list_filter = ['team', 'mlb_org', 'position', 'five_plus_service']
    search_fields = ['name', 'team__full_name', 'mlb_org', 'scoresheet_id']
    exclude = ['scoresheet_id']


@admin.register(RosterCorrection)
class RosterCorrectionAdmin(admin.ModelAdmin):
    list_display = ["player", "team", "status", "made_by", "created"]
    list_filter = ["status", "team"]
    search_fields = ["player__name", "player__mlb_id", "note"]
    raw_id_fields = ["player"]
    readonly_fields = ["flags_before", "flags_after", "created"]


@admin.register(PlayerStatSeason)
class PlayerStatSeasonAdmin(admin.ModelAdmin):
    list_display = ["player", "season", "classification", "level", "roster_status", "mlb_org"]
    list_filter = ["season", "classification", "level", "roster_status"]
    search_fields = ["player__name", "player__mlb_id", "mlb_org"]
    raw_id_fields = ["player"]

@admin.register(Owner)
class OwnerAdmin(admin.ModelAdmin):
    model = Owner
    list_display = ['name']
    search_fields = ['name']


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    model = Team
    autocomplete_fields = ['owners']
    list_display = [
        'full_name',
        'short_name',
        'tab_id',
        'abbreviation',
        'triple_a_name',
        'double_a_name',
        'single_a_name',
    ]
    list_editable = ['tab_id', 'abbreviation']
    search_fields = ['full_name', 'short_name', 'triple_a_name', 'double_a_name', 'single_a_name']
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "active",
                    "full_name",
                    "short_name",
                    "abbreviation",
                    "owners",
                    "league",
                    "division",
                    "tab_id",
                    "initial_season",
                    "final_season",
                    "can_transact",
                ),
            },
        ),
        (
            "Farm clubs",
            {
                "fields": ("triple_a_name", "double_a_name", "single_a_name"),
            },
        ),
        (
            "Books",
            {
                "fields": (
                    "mlb_payroll",
                    "contract_salary",
                    "carried_salary",
                    "cash_borrowing",
                    "cap_space",
                    "luxury_cap_space",
                    "cash",
                    "ifa",
                ),
            },
        ),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        labels = {
            "triple_a_name": "Triple-A",
            "double_a_name": "Double-A",
            "single_a_name": "Single-A",
        }
        if db_field.name in labels:
            kwargs["label"] = labels[db_field.name]
        return super().formfield_for_dbfield(db_field, request, **kwargs)

@admin.register(Season)
class SeasonAdmin(admin.ModelAdmin):
    list_display = ["year", "phase", "is_current", "opening_day", "salary_cap"]
    list_editable = ["phase", "is_current"]
    list_filter = ["phase", "is_current"]
    ordering = ["-year"]
    actions = ["advance_phase"]
    fieldsets = (
        (
            "Where the league is",
            {
                "description": "The rules use three phases: offseason, regular season, and postseason. Check Current on the season directors are running, then advance in that order and back to the offseason. Spring training, roster freezes, Winter Meetings, and the October quiet period are dates inside those phases, not separate settings. Set postseason when the July 31 trade deadline passes; major-league contracts cannot be traded until you move back to the offseason. MLB signings, contract purchases, qualifying offers, and the holiday bidding pause are League settings. The offseason phase does not open them.",
                "fields": ("year", "phase", "is_current"),
            },
        ),
        (
            "Dates and money",
            {
                "fields": (
                    "year_start",
                    "year_end",
                    "opening_day",
                    "end_of_season",
                    "ifa_deadline",
                    "nontender_deadline",
                    "term_pay_1",
                    "term_pay_2",
                    "league_min",
                    "salary_cap",
                ),
            },
        ),
    )

    @admin.action(description="Advance to the next phase")
    def advance_phase(self, request, queryset):
        advanced = 0
        for season in queryset:
            season.advance()
            advanced += 1
        self.message_user(request, f"Advanced {advanced} season{'s' if advanced != 1 else ''}.")


@admin.register(LeagueSettings)
class LeagueSettingsAdmin(admin.ModelAdmin):
    """The year and the windows a director opens on a date. There is one row."""

    fieldsets = (
        (
            "Season",
            {
                "description": "The contract year used to live in the settings file. The season phase is still on Season.",
                "fields": ("league_year",),
            },
        ),
        (
            "Windows",
            {
                "description": "A date does not flip these. The calendar says when to change them. Contract signings stay off the transaction form until you open them. The offseason does not.",
                "fields": (
                    "mlb_signings_open",
                    "contract_purchases_open",
                    "option_decisions_open",
                    "bidding_paused",
                ),
            },
        ),
        ("Record", {"fields": ("last_modified",)}),
    )
    readonly_fields = ("last_modified",)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        return redirect("admin:npl_leaguesettings_change", LeagueSettings.load().pk)


@admin.register(SalaryCap)
class SalaryCapAdmin(admin.ModelAdmin):
    list_display = ["season", "amount"]
    ordering = ["-season"]


@admin.register(QualifyingOfferAmount)
class QualifyingOfferAmountAdmin(admin.ModelAdmin):
    """One row per season. Clubs cannot file a qualifying offer for a season without one."""

    list_display = ["season", "amount"]
    ordering = ["-season"]


@admin.register(TeamSeason)
class TeamSeasonAdmin(admin.ModelAdmin):
    model = TeamSeason
    list_display = ["team", "season", "mlb_payroll", "cap_space", "cash", "ifa"]

@admin.register(ClubLedgerEntry)
class ClubLedgerEntryAdmin(admin.ModelAdmin):
    list_display = ["team", "year", "book", "label", "detail", "amount"]
    list_filter = ["book", "year", "team"]
    search_fields = ["label", "detail"]

@admin.register(League)
class LeagueAdmin(admin.ModelAdmin):
    model = League

@admin.register(Division)
class DivisionAdmin(admin.ModelAdmin):
    model = Division

@admin.register(Wishlist)
class WishlistAdmin(admin.ModelAdmin):
    model = Wishlist
    autocomplete_fields = ['team']

@admin.register(WishlistPlayer)
class WishlistPlayerAdmin(admin.ModelAdmin):
    model = WishlistPlayer
    autocomplete_fields = ['player']
    list_display = ['player','rank','interesting', 'player_fv', 'player_risk']
    list_filter = ['wishlist', 'interesting', 'player_fv', 'player_risk', 'player__is_owned']
    search_fields = ['player__name', 'wishlist__team__full_name']

class TransactionAssetInline(admin.TabularInline):
    model = TransactionAsset
    extra = 0
    # A select on player, draft pick, or the posted ledger row loads the whole
    # table. The ledger row's label also loads a player, so that one select
    # walks every player who has ever been in a transaction.
    raw_id_fields = ["player", "draft_pick", "executed_transaction"]
    autocomplete_fields = ["from_team", "to_team"]


class TransactionPartyInline(admin.TabularInline):
    model = TransactionParty
    extra = 0
    autocomplete_fields = ['team']


@admin.register(TransactionProposal)
class TransactionProposalAdmin(admin.ModelAdmin):
    list_display = ['review_link', 'kind', 'status', 'originating_team', 'submitted_by', 'is_flagged', 'fix_note', 'source', 'created']
    list_display_links = None
    list_filter = ['flagged', 'status', 'kind', 'source']
    search_fields = ['kind', 'notes', 'flag_note', 'deny_note', 'originating_team__short_name', 'submitted_by__email']
    autocomplete_fields = ['originating_team', 'transaction_type']
    readonly_fields = ['submitted_by', 'flagged_by', 'flagged_at', 'executed_at', 'created']
    inlines = [TransactionPartyInline, TransactionAssetInline]
    save_on_top = True
    actions = ["post_to_ledger"]
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "kind",
                    "status",
                    "originating_team",
                    "submitted_by",
                    "source",
                    "effective_date",
                    "processing_week",
                    "notes",
                    "contract_terms",
                    "executed_at",
                    "created",
                ),
            },
        ),
        (
            "Director review",
            {
                "description": "Flag a proposal that is improper and say what the club needs to change. The note shows on their submissions page and in the API. A denial note is optional and does not send the filing back.",
                "fields": ("flagged", "flag_note", "deny_note", "flagged_by", "flagged_at"),
            },
        ),
    )

    @admin.display(description="Proposal")
    def review_link(self, obj):
        url = reverse("proposal_detail", args=[obj.pk])
        return format_html('<a href="{}" target="_blank" rel="noopener">#{}</a>', url, obj.pk)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        return redirect("proposal_detail", proposal_id=object_id)

    @admin.action(description="Post selected proposals to the ledger")
    def post_to_ledger(self, request, queryset):
        posted = 0
        skipped = []
        for proposal in queryset:
            try:
                execute_proposal(request.user, proposal)
            except TransactionError as exc:
                skipped.append(f"#{proposal.pk}: {exc}")
            else:
                posted += 1
        if posted:
            self.message_user(
                request,
                f"Posted {posted} proposal{'s' if posted != 1 else ''} to the transaction log. "
                "An approved purchase puts the player on the roster and takes his salary off the cap. "
                "An approved non-tender takes him off the club and returns his salary to cap space. "
                "Other roster moves are still yours to apply.",
            )
        for line in skipped:
            self.message_user(request, line, level=messages.WARNING)
        if not posted and not skipped:
            self.message_user(request, "No proposals were selected.")

    @admin.display(boolean=True, description="Flagged")
    def is_flagged(self, obj):
        return obj.flagged

    @admin.display(description="What to fix")
    def fix_note(self, obj):
        if not obj.flagged:
            return ""
        note = obj.flag_note or ""
        return note if len(note) <= 80 else note[:77] + "..."

    def save_model(self, request, obj, form, change):
        if obj.flagged and ("flagged" in form.changed_data or "flag_note" in form.changed_data):
            obj.flagged_by = request.user
            obj.flagged_at = timezone.now()
        super().save_model(request, obj, form, change)


@admin.register(ApiToken)
class ApiTokenAdmin(admin.ModelAdmin):
    list_display = ['name', 'user', 'scope', 'token_prefix', 'created', 'last_used_at', 'revoked_at']
    list_filter = ['scope']
    search_fields = ['name', 'user__email', 'token_prefix']
    # token_secret and token_hash stay off this form. The owner reads the secret on /my/api-keys/.
    fields = ['user', 'name', 'scope', 'token_prefix', 'created', 'last_used_at', 'revoked_at']
    readonly_fields = ['user', 'name', 'scope', 'token_prefix', 'created', 'last_used_at', 'revoked_at']
    actions = ['revoke_tokens']

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Revoke selected tokens")
    def revoke_tokens(self, request, queryset):
        updated = queryset.filter(revoked_at__isnull=True).update(
            revoked_at=timezone.now(),
            active=False,
        )
        self.message_user(request, f"Revoked {updated} token{'s' if updated != 1 else ''}.")


@admin.register(Waiver)
class WaiverAdmin(admin.ModelAdmin):
    list_display = ['player', 'placing_team', 'waiver_type', 'status', 'placed_on', 'clears_on']
    list_filter = ['waiver_type', 'status']
    search_fields = ['player__name', 'placing_team__full_name']
    autocomplete_fields = ['player', 'placing_team', 'claiming_team']


@admin.register(WaiverClaim)
class WaiverClaimAdmin(admin.ModelAdmin):
    list_display = ['waiver', 'team', 'created']
    autocomplete_fields = ['waiver', 'team']


@admin.register(DraftSession)
class DraftSessionAdmin(admin.ModelAdmin):
    list_display = ['year', 'draft_type', 'half', 'status', 'current_pick']
    list_filter = ['draft_type', 'status', 'year']


@admin.register(InjuredListStint)
class InjuredListStintAdmin(admin.ModelAdmin):
    list_display = ['player', 'team', 'length', 'placed_on', 'active_stint']
    list_filter = ['length', 'active_stint']
    autocomplete_fields = ['player', 'team']


@admin.register(RestrictedListStint)
class RestrictedListStintAdmin(admin.ModelAdmin):
    list_display = ['player', 'team', 'rl_type', 'placed_on', 'active_stint']
    autocomplete_fields = ['player', 'team']


@admin.register(MinorLeagueOptOut)
class MinorLeagueOptOutAdmin(admin.ModelAdmin):
    list_display = ['player', 'team', 'salary']
    autocomplete_fields = ['player', 'team']


@admin.register(Rule4Slot)
class Rule4SlotAdmin(admin.ModelAdmin):
    list_display = ['year', 'round', 'pick', 'slot_value']
    list_filter = ['year', 'round']


@admin.register(InLimboAssignment)
class InLimboAssignmentAdmin(admin.ModelAdmin):
    list_display = ['player', 'team', 'placed_on', 'deadline', 'active_assignment']
    autocomplete_fields = ['player', 'team']


@admin.register(FreeAgentListing)
class FreeAgentListingAdmin(admin.ModelAdmin):
    list_display = ['player', 'pool', 'season_year', 'former_team', 'entered_via_auction', 'sta']
    list_filter = ['pool', 'season_year', 'entered_via_auction']
    autocomplete_fields = ['player', 'former_team']


@admin.register(Rule5Selection)
class Rule5SelectionAdmin(admin.ModelAdmin):
    list_display = ['session', 'round_number', 'pick_number', 'outcome', 'original_team', 'holding_team']
    list_filter = ['outcome']
    autocomplete_fields = ['original_team', 'holding_team', 'player', 'selected_from']


@admin.register(PlayerNomination)
class PlayerNominationAdmin(admin.ModelAdmin):
    model = PlayerNomination
    list_display = ['player_name', 'nominating_team', 'auction_status', 'created', 'reason_short']
    list_filter = ['nominating_team', 'created', 'auction__active']
    search_fields = ['auction__player__name', 'nominating_team__full_name', 'reason']
    readonly_fields = ['created', 'last_modified']
    autocomplete_fields = ['nominating_team', 'auction']
    
    def player_name(self, obj):
        return obj.auction.player.name
    player_name.short_description = 'Player'
    player_name.admin_order_field = 'auction__player__name'
    
    def auction_status(self, obj):
        if obj.auction.active:
            return "✓ Active Auction"
        else:
            return "⏳ Pending Review"
    auction_status.short_description = 'Status'
    auction_status.admin_order_field = 'auction__active'
    
    def reason_short(self, obj):
        if obj.reason:
            return obj.reason[:100] + '...' if len(obj.reason) > 100 else obj.reason
        return '-'
    reason_short.short_description = 'Reason'


@admin.register(ScheduleWeek)
class ScheduleWeekAdmin(admin.ModelAdmin):
    list_display = ["season", "number", "kind", "lineup_due", "simulated_on"]
    list_filter = ["season", "kind"]


@admin.register(WeekSeries)
class WeekSeriesAdmin(admin.ModelAdmin):
    list_display = ["week", "road_team", "home_team"]
    list_select_related = ["week", "road_team", "home_team"]


@admin.register(WeekGame)
class WeekGameAdmin(admin.ModelAdmin):
    list_display = ["series", "number", "road_score", "home_score"]
    raw_id_fields = ["series"]


@admin.register(WeeklyPlan)
class WeeklyPlanAdmin(admin.ModelAdmin):
    list_display = ["team", "series", "usage", "hook", "lineup_saved", "rotation_saved", "bullpen_saved", "bench_saved"]
    list_filter = ["usage", "hook"]
    raw_id_fields = ["team", "series"]


@admin.register(PlayerWeekCard)
class PlayerWeekCardAdmin(admin.ModelAdmin):
    list_display = ["player", "season", "week", "prior_weight"]
    list_filter = ["season", "week"]
    raw_id_fields = ["player"]


@admin.register(SimTeamSeason)
class SimTeamSeasonAdmin(admin.ModelAdmin):
    list_display = ["team", "season", "wins", "losses", "runs_scored", "runs_allowed", "division_place"]
    list_filter = ["season"]
    raw_id_fields = ["team"]


class CommandHelpSelect(forms.Select):
    """Dropdown of management commands, with the selected command's help under it."""

    template_name = "widgets/command_help_select.html"

    def __init__(self, attrs=None, choices=(), command_helps=None):
        self.command_helps = command_helps or {}
        super().__init__(attrs, choices)

    def get_context(self, name, value, attrs):
        attrs = {} if attrs is None else dict(attrs)
        attrs["data-command-helps"] = json.dumps(self.command_helps)
        context = super().get_context(name, value, attrs)
        selected = value[0] if isinstance(value, (list, tuple)) else value
        if not selected:
            selected = next((choice for choice, _label in self.choices if choice), "")
        context["command_help"] = self.command_helps.get(selected) or ""
        return context


class ScheduledJobForm(forms.ModelForm):
    command = forms.ChoiceField(choices=())

    class Meta:
        model = ScheduledJob
        fields = [
            "name",
            "command",
            "args",
            "mode",
            "cron",
            "run_at",
            "enabled",
            "max_runtime_minutes",
        ]
        widgets = {
            "args": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        names = available_commands()
        helps = {name: command_help(name) for name in names}
        self.fields["command"].widget = CommandHelpSelect(command_helps=helps)
        self.fields["command"].choices = [(name, name) for name in names]
        self.fields["command"].help_text = ScheduledJob._meta.get_field("command").help_text


@admin.register(ScheduledJob)
class ScheduledJobAdmin(admin.ModelAdmin):
    form = ScheduledJobForm
    list_display = [
        "name",
        "command",
        "mode",
        "cron",
        "enabled",
        "is_running",
        "last_status",
        "next_run",
        "last_finished",
    ]
    list_filter = ["mode", "enabled", "is_running", "last_status"]
    search_fields = ["name", "command", "args"]
    readonly_fields = [
        "is_running",
        "next_run",
        "last_started",
        "last_finished",
        "last_status",
        "last_error",
    ]
    fieldsets = (
        (None, {"fields": ("name", "command", "args", "enabled")}),
        ("Schedule", {"fields": ("mode", "cron", "run_at", "max_runtime_minutes", "next_run")}),
        ("Latest run", {"fields": ("is_running", "last_status", "last_error", "last_started", "last_finished")}),
    )
    actions = ["queue_for_next_tick"]

    def save_model(self, request, obj, form, change):
        if obj.mode == ScheduledJob.ONCE:
            obj.cron = ""
            obj.next_run = obj.run_at
        elif (not change) or ("cron" in form.changed_data) or (not obj.next_run):
            obj.next_run = following_run(obj.cron)
        super().save_model(request, obj, form, change)

    @admin.action(description="Run on the next tick")
    def queue_for_next_tick(self, request, queryset):
        running = queryset.filter(is_running=True).count()
        updated = queryset.filter(is_running=False).update(enabled=True, next_run=timezone.now())
        self.message_user(request, f"Queued {updated} job(s) for the next tick.")
        if running:
            self.message_user(request, f"Left {running} running job(s) alone.", level=messages.WARNING)


@admin.register(JobRun)
class JobRunAdmin(admin.ModelAdmin):
    list_display = ["job", "status", "started_at", "finished_at"]
    list_filter = ["status", "job"]
    search_fields = ["job__name", "error", "stdout", "stderr"]
    date_hierarchy = "started_at"
    readonly_fields = [
        "job",
        "status",
        "started_at",
        "finished_at",
        "stdout",
        "stderr",
        "error",
    ]
    fields = readonly_fields

    def has_add_permission(self, request):
        return False

@admin.register(_models.AuctionMinimum)
class AuctionMinimumAdmin(admin.ModelAdmin):
    list_display = ["kind", "starts", "minimum", "increment", "note"]
    list_filter = ["kind"]


@admin.register(_models.AuctionBidLog)
class AuctionBidLogAdmin(admin.ModelAdmin):
    list_display = ["created", "auction", "team", "amount", "accepted", "price_after", "closes_after", "message"]
    list_filter = ["accepted", "team"]
    search_fields = ["auction__player__name", "team__short_name"]
    readonly_fields = ["auction", "team", "amount", "accepted", "message", "price_after", "closes_after"]
