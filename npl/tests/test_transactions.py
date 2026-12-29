"""Transaction catalog, proposal service, and JSON API."""

import json

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from npl.models import (
    Contract,
    ContractYear,
    DraftPick,
    DraftSession,
    Owner,
    Player,
    Season,
    Team,
    Transaction,
    TransactionAsset,
    TransactionProposal,
    Waiver,
    WaiverClaim,
)
from npl.transactions.catalog import normalize_sheet_type, rl_rules, sheet_asset_qualifier
from npl.transactions.service import TransactionError, create_proposal, execute_proposal

User = get_user_model()

SHEET_ALIASES = {
    "Trade": "trade",
    "Option to AAA": "option_minors",
    "Release": "release",
    "IL: 7 Day": "il_7",
    "Recall Option": "recall_option",
    "IL: Activate": "il_activate",
    "Contract: Purchased": "purchase_contract",
    "MLB Signing": "mlb_signing",
    "Non-Tender": "non_tender",
    "Cleared: OR Waivers": "waiver_cleared_outright",
    "In Season FA": "in_season_fa",
    "IFA Signing": "ifa_signing",
    "Waiver Request: Outright": "waiver_request_outright",
    "IL: 56 Day": "il_56",
    "Minor League Signing": "minor_signing",
    "Outright Waivers": "waiver_request_outright",
    "IL: EOS": "il_eos",
    "Claimed: OR Waivers": "waiver_claimed",
    "Extension": "extension",
    "Activate": "il_activate",
    "56 Day IL": "il_56",
    "Qualifying Offer": "qualifying_offer",
    "Decline Option": "decline_option",
    "Decline an Option": "decline_option",
    "Restricted List": "restricted_place",
    "Foreign List": "foreign_place",
    "Exercise Option": "exercise_option",
    "IN Season FA": "in_season_fa",
    "Contract Amnesty": "contract_amnesty",
    "EOS IL": "il_eos",
    "RL: Activate": "restricted_activate",
    "Rule 5 Waiver Request": "waiver_request_rule5",
    "Reinstate: Foreign List": "foreign_reinstate",
    "Retirement": "retirement",
    "Minors Signing": "minor_signing",
    "Restricted List - Activate": "restricted_activate",
    "Returned: Rule 5 Waivers": "waiver_returned_rule5",
    "Option to Minors": "option_minors",
    "Contract Purchased": "purchase_contract",
    "Contract: MLB Signing": "mlb_signing",
    "Free Agent Signing": "mlb_signing",
    "Nontender": "non_tender",
    "Waivers: Cleared": "waiver_cleared_outright",
    "Waiver Claim": "waiver_claimed",
    "Waivers: Claimed": "waiver_claimed",
    "Waivers Claim": "waiver_claimed",
    "Waiver Request: Claim": "waiver_claimed",
    "Contract: Extension": "extension",
    "Contract: Exercise Option": "exercise_option",
    "Contract: Exercise Vesting Option": "exercise_vesting_option",
    "Contract: Decline Option": "decline_option",
    "Option Declined": "decline_option",
    "Contract: Qualifying Offer": "qualifying_offer",
    "release": "release",
    "Rule 5 Draft": "rule5_draft",
    "Waiver Request: Rule 5": "waiver_request_rule5",
    "Waivers: Rule 5": "waiver_request_rule5",
    "R5 Waiver Request: Cleared": "waiver_returned_rule5",
    "R5 Waiver Request: Returned": "waiver_returned_rule5",
    "IL: End of Season": "il_eos",
    "Restricted List: Place": "restricted_place",
    "Restricted List: Activate": "restricted_activate",
}


class CatalogAliasTests(TestCase):
    def test_sheet_labels_map_to_codes(self):
        for label, code in SHEET_ALIASES.items():
            self.assertEqual(normalize_sheet_type(label), code, label)

    def test_junk_ss_row_is_ignored(self):
        self.assertIsNone(normalize_sheet_type("SS"))
        self.assertIsNone(normalize_sheet_type("  "))


class ProposalServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="alpha@example.com", password="secret")
        self.other = User.objects.create_user(email="beta@example.com", password="secret")
        self.owner = Owner.objects.create(name="Alpha", user=self.user)
        self.other_owner = Owner.objects.create(name="Beta", user=self.other)
        self.team = Team.objects.create(full_name="Alpha Club", short_name="Alpha", abbreviation="ALP")
        self.other_team = Team.objects.create(full_name="Beta Club", short_name="Beta", abbreviation="BET")
        self.team.owners.add(self.owner)
        self.other_team.owners.add(self.other_owner)
        self.player = Player.objects.create(
            mlb_id="607208",
            name="Trea Turner",
            first_name="Trea",
            last_name="Turner",
            team=self.team,
        )
        self.client.force_login(self.user)

    def test_trade_requires_agreement(self):
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="trade",
                assets=[{"asset_type": "player", "player": self.player}],
            )

        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="trade",
            counterparty_team=self.other_team,
            assets=[{"asset_type": "cash", "amount": 750000, "raw_label": "Cash Reserves"}],
        )
        self.assertEqual(proposal.status, TransactionProposal.AWAITING)
        party = proposal.parties.get(role="counterparty")
        self.assertEqual(party.team_id, self.other_team.id)
        self.assertEqual(party.agreement_status, "pending")

    def test_signing_stores_contract_terms(self):
        from npl.models import LeagueSettings, Season

        Season.objects.create(year=2026, phase=Season.OFFSEASON, is_current=True)
        league = LeagueSettings.load()
        league.mlb_signings_open = True
        league.save(update_fields=["mlb_signings_open"])
        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="mlb_signing",
            assets=[
                {
                    "asset_type": "player",
                    "raw_label": "Turner, Trea",
                    "contract_terms": {"years": 4, "total": 99588300},
                }
            ],
        )
        asset = TransactionAsset.objects.get(proposal=proposal)
        self.assertEqual(asset.contract_terms["years"], 4)
        self.assertEqual(asset.contract_terms["total"], 99588300)
        self.assertEqual(asset.raw_label, "Turner, Trea")

    def test_waiver_claim_records_priority_by_creation(self):
        self.player.roster_40man = True
        self.player.save(update_fields=["roster_40man"])
        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="waiver_request_outright",
            assets=[{"asset_type": "player", "player": self.player}],
            waiver_type="outright",
        )
        waiver = Waiver.objects.get(proposal=proposal)
        self.assertEqual(waiver.status, Waiver.OPEN)
        self.assertEqual(waiver.player_id, self.player.mlb_id)

        from npl.transactions.service import claim_waiver

        claim = claim_waiver(self.other, waiver)
        self.assertEqual(claim.team_id, self.other_team.id)
        self.assertEqual(list(WaiverClaim.objects.filter(waiver=waiver)), [claim])

    def test_a_release_posts_and_takes_the_player_off_the_club(self):
        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="release",
            assets=[{"asset_type": "player", "player": self.player, "raw_label": self.player.name}],
        )
        proposal.refresh_from_db()
        self.player.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertEqual(Transaction.objects.filter(proposal=proposal).count(), 1)
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)

    def test_draft_pick_sets_player_and_advances(self):
        first = DraftPick.objects.create(
            year="2027",
            season="offseason",
            draft_type="open",
            draft_round=1,
            pick_number=1,
            team=self.team,
            original_team=self.team,
        )
        second = DraftPick.objects.create(
            year="2027",
            season="offseason",
            draft_type="open",
            draft_round=1,
            pick_number=2,
            team=self.other_team,
            original_team=self.other_team,
        )
        prospect = Player.objects.create(
            mlb_id="800001",
            name="Prospect",
            first_name="Pro",
            last_name="Spect",
        )
        session = DraftSession.objects.create(
            year="2027",
            half="offseason",
            draft_type="open",
            status=DraftSession.OPEN_STATUS,
            current_pick=first,
        )
        from npl.transactions.service import submit_draft_pick

        submit_draft_pick(self.user, session, prospect)
        first.refresh_from_db()
        session.refresh_from_db()
        prospect.refresh_from_db()
        self.assertEqual(first.player_id, prospect.mlb_id)
        self.assertEqual(session.current_pick_id, second.id)
        self.assertIsNone(prospect.team_id)

    def test_limbo_restricted_list_and_rule5_picks_stay_distinct(self):
        import datetime

        self.assertEqual(sheet_asset_qualifier("R5 Draft Pick"), "rule5")
        self.assertFalse(rl_rules("PED")["accrues_salary"])
        self.assertTrue(rl_rules("Pat")["counts_against_40"])

        limbo = create_proposal(
            user=self.user,
            team=self.team,
            code="in_limbo",
            limbo_reason="pending_trade",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        self.assertEqual((limbo.limbo.deadline - limbo.limbo.placed_on), datetime.timedelta(days=7))

        other_player = Player.objects.create(
            mlb_id="607209",
            name="Second Player",
            first_name="Second",
            last_name="Player",
            team=self.team,
        )
        restricted = create_proposal(
            user=self.user,
            team=self.team,
            code="restricted_place",
            rl_type="PED",
            assets=[{"asset_type": "player", "player": other_player}],
        )
        stint = restricted.restricted_stints.get()
        self.assertEqual(stint.rl_type, "PED")
        self.assertFalse(stint.counts_against_40)

        trade = create_proposal(
            user=self.user,
            team=self.team,
            code="trade",
            counterparty_team=self.other_team,
            assets=[{"raw_label": "R5 Draft Pick"}],
        )
        self.assertEqual(trade.assets.get().qualifier, "rule5")
        self.assertEqual(trade.assets.get().asset_type, "draft_pick")

    def test_trade_is_a_pool_of_pieces_across_any_number_of_clubs(self):
        from npl.forms import TradeProposalForm
        from npl.transactions.service import agree, submit_from_form

        third_user = User.objects.create_user(email="gamma@example.com", password="secret")
        third_owner = Owner.objects.create(name="Gamma", user=third_user)
        third = Team.objects.create(
            full_name="Gamma Club",
            short_name="Gamma",
            abbreviation="GAM",
            cash=1_000_000,
        )
        third.owners.add(third_owner)
        fourth_user = User.objects.create_user(email="delta@example.com", password="secret")
        fourth_owner = Owner.objects.create(name="Delta", user=fourth_user)
        fourth = Team.objects.create(
            full_name="Delta Club",
            short_name="Delta",
            abbreviation="DEL",
            cash=2_000_000,
        )
        fourth.owners.add(fourth_owner)
        other_player = Player.objects.create(
            mlb_id="607300",
            name="Other Player",
            first_name="Other",
            last_name="Player",
            team=self.other_team,
        )
        third_player = Player.objects.create(
            mlb_id="607301",
            name="Third Player",
            first_name="Third",
            last_name="Player",
            team=third,
            roster_tripleA=True,
        )
        with self.assertRaises(TransactionError) as idle:
            create_proposal(
                user=self.user,
                team=self.team,
                code="trade",
                counterparty_teams=[self.other_team, third],
                assets=[{"asset_type": "player", "player": self.player, "to_team": self.other_team}],
            )
        self.assertIn("named", str(idle.exception).lower())
        with self.assertRaises(TransactionError) as short:
            create_proposal(
                user=self.user,
                team=self.team,
                code="trade",
                counterparty_teams=[self.other_team, third],
                assets=[
                    {"asset_type": "player", "player": self.player, "to_team": self.other_team},
                    {"asset_type": "cash", "amount": 5_000_000, "from_team": third, "to_team": self.team},
                ],
            )
        self.assertIn("short", str(short.exception).lower())

        form = TradeProposalForm(
            user=self.user,
            data={
                "team": str(self.team.id),
                "notes": "Four clubs, mixed pieces",
                "deal": json.dumps({
                    "clubs": [self.team.id, self.other_team.id, third.id, fourth.id],
                    "pieces": [
                        {"kind": "player", "from": self.team.id, "to": self.other_team.id, "player": self.player.pk, "coverage": []},
                        {"kind": "player", "from": self.other_team.id, "to": third.id, "player": other_player.pk, "coverage": []},
                        {"kind": "player", "from": third.id, "to": fourth.id, "player": third_player.pk, "coverage": []},
                        {"kind": "cash", "from": fourth.id, "to": self.team.id, "amount": 500000},
                        {"kind": "future_considerations", "from": self.other_team.id, "to": self.team.id, "label": "PTBNL"},
                    ],
                }),
            },
        )
        self.assertTrue(form.is_valid(), form.errors)
        proposal = submit_from_form(self.user, "trade", form.cleaned_data)
        kinds = set(proposal.assets.values_list("asset_type", flat=True))
        self.assertEqual(kinds, {"player", "cash", "future_considerations"})
        self.assertEqual(proposal.status, TransactionProposal.AWAITING)
        self.assertEqual(proposal.parties.filter(role="counterparty").count(), 3)

        agree(self.other, proposal)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.AWAITING)
        agree(third_user, proposal)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.AWAITING)
        agree(fourth_user, proposal)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.AGREED)

        page = self.client.get("/teams/gamma/")
        self.assertContains(page, "(tr)")
        self.assertContains(page, 'title="Pending trade"')
        self.assertContains(page, third_player.name)


class TransactionApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="api@example.com", password="secret")
        self.owner = Owner.objects.create(name="API", user=self.user)
        self.team = Team.objects.create(full_name="API Club", short_name="API", abbreviation="API")
        self.team.owners.add(self.owner)
        self.client = Client()
        self.client.force_login(self.user)

    def test_kind_list_and_proposal_create(self):
        kinds = self.client.get("/api/v1/transactions/kinds/")
        self.assertEqual(kinds.status_code, 200)
        codes = {item["code"] for item in kinds.json()["kinds"]}
        self.assertIn("trade", codes)
        self.assertIn("mlb_signing", codes)
        self.assertIn("auction_result", codes)

        from npl.models import LeagueSettings, Season

        Season.objects.create(year=2026, phase=Season.OFFSEASON, is_current=True)
        league = LeagueSettings.load()
        league.mlb_signings_open = True
        league.save(update_fields=["mlb_signings_open"])
        created = self.client.post(
            "/api/v1/transactions/proposals/",
            data=json.dumps(
                {
                    "team": self.team.id,
                    "code": "mlb_signing",
                    "assets": [
                        {
                            "asset_type": "player",
                            "raw_label": "Glasnow, Tyler",
                            "contract_terms": {"years": 3, "total": 43374100},
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        payload = created.json()
        self.assertEqual(payload["kind"], "mlb_signing")
        self.assertEqual(payload["status"], "proposed")
        self.assertEqual(payload["assets"][0]["contract_terms"]["years"], 3)

        tools = self.client.get("/api/v1/mcp/tools/")
        self.assertEqual(tools.status_code, 200)
        names = {tool["name"] for tool in tools.json()["tools"]}
        self.assertIn("create_transaction_proposal", names)
        self.assertIn("claim_waiver", names)
        self.assertIn("list_open_waivers", names)
        self.assertNotIn("submit_draft_pick", names)
        self.assertNotIn("list_drafts", names)
        create = next(tool for tool in tools.json()["tools"] if tool["name"] == "create_transaction_proposal")
        codes = set(create["input_schema"]["properties"]["code"]["enum"])
        self.assertIn("non_tender", codes)
        self.assertIn("trade", codes)
        self.assertIn("option_minors", codes)
        self.assertIn("recall_option", codes)
        self.assertNotIn("rule4_draft", codes)
        self.assertNotIn("auction_result", codes)
        self.assertEqual(tools.json()["auth"]["type"], "bearer")


class ApiTokenTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="token@example.com", password="secret")
        self.other = User.objects.create_user(email="other-token@example.com", password="secret")
        self.owner = Owner.objects.create(name="Token", user=self.user)
        Owner.objects.create(name="Other Token", user=self.other)
        self.team = Team.objects.create(full_name="Token Club", short_name="Tok", abbreviation="TOK")
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="100001",
            name="Token Player",
            first_name="Token",
            last_name="Player",
            team=self.team,
        )
        self.client = Client()

    def _proposal_body(self):
        return json.dumps(
            {
                "team": self.team.id,
                "code": "release",
                "assets": [{"asset_type": "player", "player": self.player.mlb_id}],
            }
        )

    def test_owner_can_mint_and_revoke_a_token(self):
        self.client.force_login(self.user)
        created = self.client.post(
            "/account/tokens/",
            {"action": "create", "name": "Trade agent", "scope": "read_write"},
        )
        self.assertEqual(created.status_code, 302)
        token = self.user.api_tokens.get()
        secret = token.token_secret
        self.assertTrue(secret.startswith("npl_"))
        shown = self.client.get("/account/tokens/")
        self.assertEqual(shown.status_code, 200)
        self.assertContains(shown, secret)
        again = self.client.get("/my/api-keys/")
        self.assertContains(again, secret)
        revoked = self.client.post("/account/tokens/", {"action": "revoke", "token_id": token.id})
        self.assertEqual(revoked.status_code, 302)
        token.refresh_from_db()
        self.assertIsNotNone(token.revoked_at)

        denied = self.client.get(
            "/api/v1/transactions/kinds/",
            HTTP_AUTHORIZATION=f"Bearer {secret}",
        )
        self.assertEqual(denied.status_code, 401)

    def test_read_token_cannot_write_and_write_token_can(self):
        from npl.api_tokens import generate_token

        read_token, read_secret = generate_token(self.user, "reader", "read")
        write_token, write_secret = generate_token(self.user, "writer", "read_write")

        anonymous = self.client.get("/api/v1/transactions/kinds/")
        self.assertEqual(anonymous.status_code, 401)

        listed = self.client.get(
            "/api/v1/transactions/kinds/",
            HTTP_AUTHORIZATION=f"Bearer {read_secret}",
        )
        self.assertEqual(listed.status_code, 200)
        read_token.refresh_from_db()
        self.assertIsNotNone(read_token.last_used_at)

        blocked = self.client.post(
            "/api/v1/transactions/proposals/",
            data=self._proposal_body(),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {read_secret}",
        )
        self.assertEqual(blocked.status_code, 403)

        created = self.client.post(
            "/api/v1/transactions/proposals/",
            data=self._proposal_body(),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {write_secret}",
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(created.json()["team_id"], self.team.id)

        stolen = self.client.get(
            "/api/v1/transactions/proposals/",
            HTTP_AUTHORIZATION="Bearer npl_not-a-real-token",
        )
        self.assertEqual(stolen.status_code, 401)

        other_client = Client()
        other_client.force_login(self.other)
        cannot_revoke = other_client.post(
            "/account/tokens/",
            {"action": "revoke", "token_id": write_token.id},
        )
        self.assertEqual(cannot_revoke.status_code, 404)
        write_token.refresh_from_db()
        self.assertIsNone(write_token.revoked_at)


class ProposalFlagTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="flag@example.com", password="secret")
        self.director = User.objects.create_superuser(email="director@example.com", password="secret")
        self.owner = Owner.objects.create(name="Flag", user=self.user)
        self.team = Team.objects.create(full_name="Flag Club", short_name="Flg", abbreviation="FLG")
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="100002",
            name="Flag Player",
            first_name="Flag",
            last_name="Player",
            team=self.team,
        )

    def test_flag_requires_a_note_and_reaches_the_club(self):
        from django.core.exceptions import ValidationError
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory

        from npl.admin import TransactionProposalAdmin

        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="release",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        proposal.flagged = True
        proposal.flag_note = ""
        with self.assertRaises(ValidationError):
            proposal.full_clean()

        proposal.flag_note = "Name the player being released."
        proposal.full_clean()
        request = RequestFactory().post("/admin/npl/transactionproposal/")
        request.user = self.director

        class Changed:
            changed_data = ["flagged", "flag_note"]

        TransactionProposalAdmin(TransactionProposal, AdminSite()).save_model(
            request, proposal, Changed(), change=True
        )
        proposal.refresh_from_db()
        self.assertTrue(proposal.flagged)
        self.assertEqual(proposal.flagged_by, self.director)
        self.assertIsNotNone(proposal.flagged_at)

        self.client.force_login(self.user)
        page = self.client.get("/transactions/list/")
        self.assertContains(page, "Name the player being released.")

        detail = self.client.get(f"/api/v1/transactions/proposals/{proposal.id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.json()["flagged"])
        self.assertEqual(detail.json()["flag_note"], "Name the player being released.")


class ProposalRulesAndHintsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="rules@example.com", password="secret")
        self.other = User.objects.create_user(email="rules-b@example.com", password="secret")
        self.owner = Owner.objects.create(name="Rules", user=self.user)
        self.other_owner = Owner.objects.create(name="Rules B", user=self.other)
        self.team = Team.objects.create(
            full_name="Rules Club",
            short_name="Rules",
            abbreviation="RUL",
            cash=1_000_000,
            cap_space=5_000_000,
            ifa=400_000,
        )
        self.other_team = Team.objects.create(full_name="Other Club", short_name="Other", abbreviation="OTH")
        self.team.owners.add(self.owner)
        self.other_team.owners.add(self.other_owner)
        self.player = Player.objects.create(
            mlb_id="200001",
            name="Roster Player",
            first_name="Roster",
            last_name="Player",
            team=self.team,
            roster_40man=True,
            options=1,
        )
        self.client.force_login(self.user)

    def test_a_non_tender_may_be_filed_while_over_the_forty_man_limit(self):
        from npl.sheetload import ARBITRATION

        Season.objects.create(year=2027, phase=Season.OFFSEASON, is_current=True)
        Player.objects.bulk_create(
            [
                Player(
                    mlb_id=str(310000 + i),
                    name=f"Over {i}",
                    first_name="Over",
                    last_name=str(i),
                    team=self.team,
                    roster_40man=True,
                )
                for i in range(44)
            ]
        )
        releasee = Player.objects.filter(team=self.team, roster_40man=True).first()
        deal = Contract.objects.create(
            player=releasee, team=self.team, total_years=1, total_amount=760_000
        )
        ContractYear.objects.create(
            contract=deal, year=2027, amount=760_000, salary_class=ARBITRATION
        )
        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": releasee}],
        )
        self.assertEqual(proposal.kind, "non_tender")

    def test_a_restricted_list_non_tender_may_be_filed_while_over_the_forty_man_limit(self):
        from npl.sheetload import ARBITRATION

        Season.objects.create(year=2027, phase=Season.OFFSEASON, is_current=True)
        Player.objects.bulk_create(
            [
                Player(
                    mlb_id=str(320000 + i),
                    name=f"Hitmen {i}",
                    first_name="Hitmen",
                    last_name=str(i),
                    team=self.team,
                    roster_40man=True,
                )
                for i in range(43)
            ]
        )
        clase = Player.objects.create(
            mlb_id="661403",
            name="Emmanuel Clase",
            first_name="Emmanuel",
            last_name="Clase",
            team=self.team,
            roster_40man=True,
            roster_restricted=True,
        )
        deal = Contract.objects.create(
            player=clase, team=self.team, total_years=1, total_amount=8_000_000
        )
        ContractYear.objects.create(
            contract=deal, year=2027, amount=8_000_000, salary_class=ARBITRATION
        )
        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": clase}],
        )
        self.assertEqual(proposal.kind, "non_tender")

    def test_nontender_follows_the_rule_guide(self):
        from npl.forms import NonTenderForm
        from npl.sheetload import ARBITRATION, GUARANTEED, PRE_ARB_0
        from npl.transactions.pending import money_moves

        Season.objects.create(year=2026, phase=Season.OFFSEASON, is_current=True)
        menu = self.client.get("/transactions/form/")
        self.assertContains(menu, 'href="/transactions/form/step2/?type=non_tender"')
        self.assertContains(menu, "Non-Tender")
        page = self.client.get("/transactions/form/step2/?type=non_tender")
        self.assertContains(page, "Offseason only")
        self.assertContains(page, "no salary-cap or cash cost")

        def contract(player, year, salary_class, amount=760_000):
            deal = Contract.objects.create(player=player, team=self.team, total_years=1, total_amount=amount)
            ContractYear.objects.create(contract=deal, year=year, amount=amount, salary_class=salary_class)

        contract(self.player, 2027, ARBITRATION, 2_400_000)
        proposal = create_proposal(
            user=self.user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        self.assertEqual(proposal.kind, "non_tender")
        moves = money_moves(
            "non_tender",
            self.team,
            [{"asset_type": "player", "player": self.player}],
        )
        self.assertIn((self.team.id, "cap", 2_400_000), moves)
        self.assertFalse(any(field == "cash" for _team, field, _delta in moves))

        guaranteed = Player.objects.create(
            mlb_id="200010",
            name="Extended Player",
            first_name="Extended",
            last_name="Player",
            team=self.team,
            roster_40man=True,
        )
        contract(guaranteed, 2027, ARBITRATION, 900_000)
        contract(guaranteed, 2028, GUARANTEED, 8_000_000)
        with self.assertRaises(TransactionError) as extended:
            create_proposal(
                user=self.user,
                team=self.team,
                code="non_tender",
                assets=[{"asset_type": "player", "player": guaranteed}],
            )
        self.assertIn("guaranteed", str(extended.exception))
        self.assertIn("8.4.2", str(extended.exception))

        # A one-year guarantee for the season that just ended is not an
        # extension. In-season free agency is one year (rule 7.1). He can
        # be nontendered while he still has under six years of service.
        from decimal import Decimal

        finished = Player.objects.create(
            mlb_id="200013",
            name="Casey Legumina",
            first_name="Casey",
            last_name="Legumina",
            team=self.team,
            roster_40man=True,
            service_time=Decimal("0.014"),
        )
        contract(finished, 2027, GUARANTEED, 1_000_000)
        kept_finished = create_proposal(
            user=self.user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": finished}],
        )
        self.assertEqual(kept_finished.kind, "non_tender")

        whole_year = Player.objects.create(
            mlb_id="200014",
            name="Whole Year",
            first_name="Whole",
            last_name="Year",
            team=self.team,
            roster_40man=True,
            mls_time="2",
        )
        contract(whole_year, 2027, GUARANTEED, 760_000)
        kept_whole = create_proposal(
            user=self.user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": whole_year}],
        )
        self.assertEqual(kept_whole.kind, "non_tender")

        veteran = Player.objects.create(
            mlb_id="200015",
            name="Free Agent",
            first_name="Free",
            last_name="Agent",
            team=self.team,
            roster_40man=True,
            service_time=Decimal("6.124"),
        )
        contract(veteran, 2027, GUARANTEED, 4_000_000)
        with self.assertRaises(TransactionError) as free_agent:
            create_proposal(
                user=self.user,
                team=self.team,
                code="non_tender",
                assets=[{"asset_type": "player", "player": veteran}],
            )
        self.assertIn("guaranteed", str(free_agent.exception))

        still_extended = Player.objects.create(
            mlb_id="200016",
            name="Still Extended",
            first_name="Still",
            last_name="Extended",
            team=self.team,
            roster_40man=True,
            service_time=Decimal("0.014"),
        )
        contract(still_extended, 2027, GUARANTEED, 1_000_000)
        contract(still_extended, 2028, GUARANTEED, 2_000_000)
        with self.assertRaises(TransactionError) as later:
            create_proposal(
                user=self.user,
                team=self.team,
                code="non_tender",
                assets=[{"asset_type": "player", "player": still_extended}],
            )
        self.assertIn("extension", str(later.exception).lower())

        minor = Player.objects.create(
            mlb_id="200011",
            name="Farm Player",
            first_name="Farm",
            last_name="Player",
            team=self.team,
            roster_doubleA=True,
        )
        with self.assertRaises(TransactionError) as farm:
            create_proposal(
                user=self.user,
                team=self.team,
                code="non_tender",
                assets=[{"asset_type": "player", "player": minor}],
            )
        self.assertIn("8.4.2", str(farm.exception))

        outright = Player.objects.create(
            mlb_id="200012",
            name="Outright Player",
            first_name="Outright",
            last_name="Player",
            team=self.team,
            roster_outrighted=True,
        )
        contract(outright, 2027, PRE_ARB_0, 760_000)

        self.player.team = self.team
        self.player.roster_40man = True
        self.player.save()
        form = NonTenderForm(user=self.user)
        ids = set(form.fields["player"].queryset.values_list("mlb_id", flat=True))
        self.assertIn(self.player.mlb_id, ids)
        self.assertIn(outright.mlb_id, ids)
        self.assertNotIn(minor.mlb_id, ids)

        posted = self.client.post(
            "/transactions/form/step2/?type=non_tender",
            {"team": str(self.team.id), "player": outright.mlb_id, "notes": ""},
        )
        self.assertEqual(posted.status_code, 302, posted.content[:800])
        kept = TransactionProposal.objects.get(assets__player=outright)
        self.assertEqual(kept.kind, "non_tender")
        refused = self.client.post(
            "/transactions/form/step2/?type=non_tender",
            {"team": str(self.team.id), "player": guaranteed.mlb_id, "notes": ""},
        )
        self.assertEqual(refused.status_code, 200)
        self.assertContains(refused, "guaranteed contract")

    def test_form_offers_decline_an_option_and_accepts_an_option_year(self):
        from django.conf import settings

        from npl.forms import DeclineOptionForm
        from npl.models import Contract, ContractYear, Season
        from npl.sheetload import CLUB_OPTION, PLAYER_OPTION, VESTING_OPTION

        Season.objects.create(year=settings.LEAGUE_YEAR, phase=Season.OFFSEASON, is_current=True)
        menu = self.client.get("/transactions/form/")
        self.assertContains(menu, 'href="/transactions/form/step2/?type=decline_option"')
        self.assertContains(menu, "Decline an Option")

        def option_year(player, salary_class, amount=4_000_000):
            deal = Contract.objects.create(
                player=player, team=self.team, total_years=1, total_amount=amount
            )
            return ContractYear.objects.create(
                contract=deal,
                year=settings.LEAGUE_YEAR,
                amount=amount,
                salary_class=salary_class,
            )

        year = option_year(self.player, CLUB_OPTION, 8_000_000)
        page = self.client.get("/transactions/form/step2/?type=decline_option")
        self.assertContains(page, "Decline an Option")
        self.assertContains(page, "The option year is marked declined.")
        self.assertContains(page, "This posts when you file it.")
        self.assertContains(page, "He comes off the roster unless a later guaranteed year still binds him.")
        self.assertContains(page, "The buyout is debited from cash.")
        form = DeclineOptionForm(user=self.user)
        ids = set(form.fields["player"].queryset.values_list("mlb_id", flat=True))
        self.assertIn(self.player.mlb_id, ids)

        guaranteed = Player.objects.create(
            mlb_id="200020",
            name="Guaranteed Player",
            first_name="Guaranteed",
            last_name="Player",
            team=self.team,
            roster_40man=True,
        )
        option_year(guaranteed, "guaranteed", 3_000_000)
        self.assertNotIn(
            guaranteed.mlb_id,
            set(DeclineOptionForm(user=self.user).fields["player"].queryset.values_list("mlb_id", flat=True)),
        )
        with self.assertRaises(TransactionError) as blocked:
            create_proposal(
                user=self.user,
                team=self.team,
                code="decline_option",
                assets=[{"asset_type": "player", "player": guaranteed}],
            )
        self.assertIn("does not have a club option to decline", str(blocked.exception))

        posted = self.client.post(
            "/transactions/form/step2/?type=decline_option",
            {"team": str(self.team.id), "player": self.player.mlb_id, "notes": ""},
            follow=True,
        )
        self.assertEqual(posted.status_code, 200, posted.content[:800])
        self.assertContains(posted, "is posted")
        self.assertContains(posted, "The option year is marked declined.")
        self.assertNotContains(posted, "proposed for the Monday processing window")
        kept = TransactionProposal.objects.get(assets__player=self.player)
        self.assertEqual(kept.kind, "decline_option")
        self.assertEqual(kept.status, TransactionProposal.EXECUTED)
        year.refresh_from_db()
        self.player.refresh_from_db()
        self.assertTrue(year.declined)
        self.assertEqual(year.amount, 8_000_000)
        self.assertEqual(year.salary_class, CLUB_OPTION)
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_40man)
        with self.assertRaises(TransactionError):
            execute_proposal(self.user, kept)

        for mlb_id, name, salary_class, message in (
            ("200021", "Vesting Player", VESTING_OPTION, "vesting terms are not marked"),
            ("200022", "Player Option", PLAYER_OPTION, "does not decline it"),
        ):
            first, last = name.split()
            player = Player.objects.create(
                mlb_id=mlb_id,
                name=name,
                first_name=first,
                last_name=last,
                team=self.team,
                roster_40man=True,
            )
            filed_year = option_year(player, salary_class)
            with self.assertRaises(TransactionError) as rejected:
                create_proposal(
                    user=self.user,
                    team=self.team,
                    code="decline_option",
                    assets=[{"asset_type": "player", "player": player}],
                )
            self.assertIn(message, str(rejected.exception))
            filed_year.refresh_from_db()
            player.refresh_from_db()
            self.assertFalse(filed_year.declined)
            self.assertEqual(filed_year.salary_class, salary_class)
            self.assertEqual(player.team_id, self.team.id)

    def test_a_foreign_list_club_option_can_be_declined(self):
        """The foreign list leaves the sheet's first cell blank, so the option year has to load from that row."""
        from decimal import Decimal

        from django.conf import settings

        from npl.forms import DeclineOptionForm
        from npl.models import Contract, ContractYear, Season
        from npl.sheetload import CLUB_OPTION

        Season.objects.create(year=settings.LEAGUE_YEAR, phase=Season.OFFSEASON, is_current=True)
        paddack = Player.objects.create(
            mlb_id="663978",
            name="Chris Paddack",
            first_name="Chris",
            last_name="Paddack",
            team=self.team,
            roster_40man=False,
            roster_foreign=True,
            roster_status="FOREIGN",
            options=99,
            service_time=Decimal("6.124"),
        )
        deal = Contract.objects.create(
            player=paddack, team=self.team, total_years=2, total_amount=2_162_900, can_buyout=True, buyout_amount=180_200
        )
        ContractYear.objects.create(
            contract=deal, year=settings.LEAGUE_YEAR - 1, amount=961_300, salary_class="guaranteed"
        )
        option = ContractYear.objects.create(
            contract=deal, year=settings.LEAGUE_YEAR, amount=1_201_600, salary_class=CLUB_OPTION
        )
        guaranteed = Player.objects.create(
            mlb_id="641541",
            name="Jon Duplantier",
            first_name="Jon",
            last_name="Duplantier",
            team=self.team,
            roster_foreign=True,
            roster_status="FOREIGN",
        )
        renewal = Contract.objects.create(player=guaranteed, team=self.team, total_years=1, total_amount=798_000)
        ContractYear.objects.create(
            contract=renewal, year=settings.LEAGUE_YEAR, amount=798_000, salary_class="pre_arb_0"
        )

        form = DeclineOptionForm(user=self.user)
        ids = set(form.fields["player"].queryset.values_list("mlb_id", flat=True))
        self.assertIn(paddack.mlb_id, ids)
        self.assertNotIn(guaranteed.mlb_id, ids)

        posted = self.client.post(
            "/transactions/form/step2/?type=decline_option",
            {"team": str(self.team.id), "player": paddack.mlb_id, "notes": ""},
            follow=True,
        )
        self.assertEqual(posted.status_code, 200, posted.content[:800])
        self.assertContains(posted, "is posted")
        self.assertContains(posted, "The option year is marked declined.")
        kept = TransactionProposal.objects.get(assets__player=paddack)
        self.assertEqual(kept.kind, "decline_option")
        self.assertEqual(kept.status, TransactionProposal.EXECUTED)
        option.refresh_from_db()
        paddack.refresh_from_db()
        self.assertTrue(option.declined)
        self.assertEqual(option.amount, 1_201_600)
        self.assertEqual(option.salary_class, CLUB_OPTION)
        self.assertIsNone(paddack.team_id)
        self.assertFalse(paddack.roster_foreign)
        self.assertFalse(paddack.roster_40man)

    def test_illegal_filings_are_rejected(self):
        stranger = Player.objects.create(
            mlb_id="200002",
            name="Their Player",
            first_name="Their",
            last_name="Player",
            team=self.other_team,
        )
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="trade",
                counterparty_team=self.other_team,
                assets=[{"asset_type": "player", "player": stranger}],
            )
        self.player.roster_40man = False
        self.player.save(update_fields=["roster_40man"])
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="option_minors",
                assets=[{"asset_type": "player", "player": self.player}],
            )
        self.player.roster_40man = True
        self.player.options = 99
        self.player.save(update_fields=["roster_40man", "options"])
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="option_minors",
                assets=[{"asset_type": "player", "player": self.player}],
            )
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="trade",
                counterparty_team=self.other_team,
                assets=[{"asset_type": "cash", "amount": 5_000_000}],
            )

        create_proposal(
            user=self.user,
            team=self.team,
            code="release",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="release",
                assets=[{"asset_type": "player", "player": self.player}],
            )

    def test_forty_man_limit_counts_open_proposals(self):
        from npl.models import LeagueSettings, Season

        Season.objects.create(year=2026, phase=Season.OFFSEASON, is_current=True)
        league = LeagueSettings.load()
        league.mlb_signings_open = True
        league.save(update_fields=["mlb_signings_open"])
        Player.objects.bulk_create(
            [
                Player(
                    mlb_id=str(300000 + i),
                    name=f"Man {i}",
                    first_name="Man",
                    last_name=str(i),
                    team=self.team,
                    roster_40man=True,
                )
                for i in range(39)
            ]
        )
        self.assertEqual(Player.objects.filter(team=self.team, roster_40man=True).count(), 40)
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="mlb_signing",
                contract_terms={"years": 1, "total": 1_000_000},
                assets=[{"asset_type": "player", "raw_label": "Free Agent"}],
            )

    def test_club_page_greys_a_pending_departure_and_shows_cash(self):
        create_proposal(
            user=self.user,
            team=self.team,
            code="trade",
            counterparty_team=self.other_team,
            assets=[
                {"asset_type": "player", "player": self.player},
                {"asset_type": "cash", "amount": 250_000},
            ],
        )
        # A signed-in owner of another club can read the board without the
        # "File a transaction" link that only the club's managers see.
        self.client.force_login(self.other)
        page = self.client.get("/teams/rules/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "(tr)")
        self.assertContains(page, 'title="Pending trade"')
        self.assertNotContains(page, "Pending trade</a>")
        self.assertNotContains(page, "They stay on the club until Monday.")
        self.assertNotContains(page, "File a transaction")
        money = self.client.get("/teams/rules/financials/")
        self.assertContains(money, "if pending clear")
        self.assertContains(money, "$750,000")
        self.assertTrue(money.context["summary"]["years"][0]["has_pending"])

        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, 'href="/transactions/trades/"')
        self.assertContains(home, 'href="/transactions/other/"')
        self.assertNotContains(home, "pending $750,000")
        # The league table shows each club's counts, not its pending filings.
        self.assertContains(home, "85-man")
        self.assertContains(home, "40-man")
        self.assertNotContains(home, "· IF")

    def test_manager_can_see_the_moves_a_club_can_file(self):
        self.owner.email = "rules-owner@example.com"
        self.owner.save(update_fields=["email"])
        self.client.force_login(self.user)

        home = self.client.get("/")
        self.assertContains(home, "Rules")
        self.assertNotContains(home, "rules-owner@example.com")
        self.assertNotContains(home, "File a transaction")
        self.assertContains(home, "Submit a transaction")

        club = self.client.get("/teams/rules/")
        self.assertContains(club, "rules-owner@example.com")
        self.assertContains(club, "File a transaction")
        other = self.client.get("/teams/other/")
        self.assertNotContains(other, "File a transaction")

        form = self.client.get("/transactions/form/")
        self.assertContains(form, 'href="/transactions/form/step2/?type=trade"')
        self.assertContains(form, "Trade Proposal")
        self.assertNotContains(form, "salary coverage can be included.")
        self.assertContains(form, 'href="/transactions/form/step2/?type=waiver_claim"')
        self.assertContains(form, "Waiver Claim")
        self.assertNotContains(form, 'type="radio"')

        log = self.client.get("/transactions/")
        self.assertContains(log, "lists every move a club can file")

    def test_published_rules_are_cited(self):
        import datetime

        from npl.models import Season

        self.player.roster_40man = True
        self.player.options = 2
        self.player.save(update_fields=["roster_40man", "options"])
        season = Season.objects.create(year=2026, phase=Season.REGULAR, is_current=True)

        def filing(**kwargs):
            payload = {
                "user": self.user,
                "team": self.team,
                "assets": [{"asset_type": "player", "player": self.player}],
            }
            payload.update(kwargs)
            return create_proposal(**payload)

        with self.assertRaises(TransactionError) as nontender:
            filing(code="non_tender")
        self.assertIn("8.4.2", str(nontender.exception))

        season.phase = Season.OFFSEASON
        season.save(update_fields=["phase"])
        with self.assertRaises(TransactionError) as option:
            filing(code="option_minors")
        self.assertIn("8.3.2.1", str(option.exception))

        tendered = filing(code="non_tender")
        self.assertEqual(tendered.kind, "non_tender")
        self.player.team = self.team
        self.player.roster_40man = True
        self.player.save()

        season.phase = Season.REGULAR
        season.save(update_fields=["phase"])
        with self.assertRaises(TransactionError) as long_il:
            filing(code="il_56")
        self.assertIn("8.2.1", str(long_il.exception))

        season.phase = Season.POSTSEASON
        season.save(update_fields=["phase"])
        with self.assertRaises(TransactionError) as closed:
            filing(code="trade", counterparty_team=self.other_team)
        self.assertIn("8.7.2", str(closed.exception))

        cap_trade = filing(
            code="trade",
            counterparty_team=self.other_team,
            effective_date=datetime.date(2026, 6, 1),
            assets=[
                {
                    "asset_type": "cap_space",
                    "amount": 1_000_000,
                    "from_team": self.team,
                    "to_team": self.other_team,
                }
            ],
        )
        self.assertEqual(cap_trade.assets.get().asset_type, "cap_space")

        with self.assertRaises(TransactionError) as future_pick:
            filing(
                code="trade",
                counterparty_team=self.other_team,
                effective_date=datetime.date(2026, 6, 1),
                assets=[
                    {
                        "asset_type": "draft_pick",
                        "raw_label": "2029 Rule 4, round 1",
                        "from_team": self.team,
                        "to_team": self.other_team,
                    }
                ],
            )
        self.assertIn("8.7.1", str(future_pick.exception))

        minor = Player.objects.create(
            mlb_id="200099",
            name="Minor Player",
            first_name="Minor",
            last_name="Player",
            team=self.team,
            roster_doubleA=True,
        )
        allowed = filing(
            code="trade",
            counterparty_team=self.other_team,
            assets=[{"asset_type": "player", "player": minor, "from_team": self.team, "to_team": self.other_team}],
        )
        self.assertEqual(allowed.kind, "trade")

        season.advance()
        season.refresh_from_db()
        self.assertEqual(season.phase, Season.OFFSEASON)
        season.advance()
        season.refresh_from_db()
        self.assertEqual(season.phase, Season.REGULAR)
        other = Season.objects.create(year=2025, phase=Season.POSTSEASON, is_current=True)
        season.refresh_from_db()
        self.assertFalse(season.is_current)
        self.assertEqual(Season.league_phase(), Season.POSTSEASON)
        other.advance()
        self.assertEqual(Season.league_phase(), Season.OFFSEASON)


class TradeCoverageTests(TestCase):
    def setUp(self):
        from npl.models import Contract, ContractYear

        self.user = User.objects.create_user(email="cover@example.com", password="secret")
        self.owner = Owner.objects.create(name="Cover", user=self.user)
        self.team = Team.objects.create(
            full_name="Cover Club", short_name="Cover", abbreviation="COV", cap_space=20_000_000, cash=5_000_000
        )
        self.other_team = Team.objects.create(
            full_name="Other Cover", short_name="Other", abbreviation="OTH", cap_space=20_000_000, cash=5_000_000
        )
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="607400",
            name="Covered Player",
            first_name="Covered",
            last_name="Player",
            team=self.team,
        )
        self.contract = Contract.objects.create(player=self.player, team=self.team, total_years=2, total_amount=3_000_000)
        ContractYear.objects.create(contract=self.contract, year=2027, amount=1_000_000)
        ContractYear.objects.create(contract=self.contract, year=2028, amount=2_000_000)
        self.client = Client()
        self.client.force_login(self.user)

    def _trade(self, coverage):
        return create_proposal(
            user=self.user,
            team=self.team,
            code="trade",
            counterparty_team=self.other_team,
            assets=[
                {
                    "asset_type": "player",
                    "player": self.player,
                    "from_team": self.team,
                    "to_team": self.other_team,
                    "contract_terms": {"coverage": coverage},
                }
            ],
        )

    def test_defaults_follow_the_phase(self):
        from npl.transactions.coverage import default_coverage

        years = [{"year": 2027, "amount": 1_000_000}, {"year": 2028, "amount": 2_000_000}]
        offseason = default_coverage(years, self.team.id, self.other_team.id, "offseason")
        self.assertEqual(offseason[0]["payers"][0]["team"], self.other_team.id)
        self.assertEqual(offseason[1]["payers"][0]["team"], self.other_team.id)
        regular = default_coverage(years, self.team.id, self.other_team.id, "regular")
        self.assertEqual(regular[0]["payers"][0]["team"], self.team.id)
        self.assertEqual(regular[0]["payers"][0]["amount"], 1_000_000)
        self.assertEqual(regular[1]["payers"][0]["team"], self.other_team.id)

    def test_every_contract_year_has_to_be_covered_and_not_past_the_salary(self):
        with self.assertRaises(TransactionError) as missing:
            self._trade([])
        self.assertIn("2027", str(missing.exception))
        self.assertIn("2028", str(missing.exception))

        with self.assertRaises(TransactionError) as over:
            self._trade([
                {"year": 2027, "payers": [{"team": self.team.id, "amount": 1_500_000}]},
                {"year": 2028, "payers": [{"team": self.other_team.id, "amount": 2_000_000}]},
            ])
        self.assertIn("1,000,000", str(over.exception))

        proposal = self._trade([
            {"year": 2027, "payers": [{"team": self.team.id, "percent": 100, "amount": 1_000_000}]},
            {"year": 2028, "payers": [{"team": self.other_team.id, "percent": 100, "amount": 2_000_000}]},
        ])
        self.assertEqual(proposal.assets.get().player_id, self.player.pk)

    def test_coverage_of_a_player_who_stays_cannot_exceed_his_salary(self):
        stayer = Player.objects.create(
            mlb_id="607401", name="Staying Player", first_name="Staying", last_name="Player", team=self.other_team
        )
        from npl.models import Contract, ContractYear

        contract = Contract.objects.create(player=stayer, team=self.other_team, total_years=1, total_amount=500_000)
        ContractYear.objects.create(contract=contract, year=2027, amount=500_000)
        with self.assertRaises(TransactionError) as over:
            create_proposal(
                user=self.user,
                team=self.team,
                code="trade",
                counterparty_team=self.other_team,
                assets=[
                    {
                        "asset_type": "coverage",
                        "player": stayer,
                        "from_team": self.team,
                        "to_team": self.other_team,
                        "amount": 600_000,
                        "contract_terms": {"year": 2027, "percent": 100},
                    }
                ],
            )
        self.assertIn("500,000", str(over.exception))
        kept = create_proposal(
            user=self.user,
            team=self.team,
            code="trade",
            counterparty_team=self.other_team,
            assets=[
                {
                    "asset_type": "coverage",
                    "player": stayer,
                    "from_team": self.team,
                    "to_team": self.other_team,
                    "amount": 200_000,
                    "contract_terms": {"year": 2027, "percent": 40},
                }
            ],
        )
        self.assertEqual(kept.assets.get().amount, 200_000)

    def test_proposal_page_shows_salary_another_club_carries(self):
        proposal = self._trade([
            {"year": 2027, "salary": 1_000_000, "payers": [
                {"team": self.team.id, "amount": 400_000},
                {"team": self.other_team.id, "amount": 600_000},
            ]},
            {"year": 2028, "salary": 2_000_000, "payers": [{"team": self.other_team.id, "amount": 2_000_000}]},
        ])
        proposal.notes = "Cover keeps $400K of 2027."
        proposal.save(update_fields=["notes"])
        page = self.client.get(f"/transactions/proposals/{proposal.id}/")
        self.assertContains(page, "proposal %d: COV-OTH 1-player trade with carried salary</h1>" % proposal.id)
        self.assertContains(page, "Carried salary")
        self.assertContains(page, '<a class="underline" href="/teams/cover/">Cover</a> pays $400,000 of $1,000,000')
        self.assertNotContains(page, "2028: ")
        self.assertContains(page, "Cover keeps $400K of 2027.")

    def test_trade_form_lists_the_clubs_and_their_contracts(self):
        page = self.client.get("/transactions/form/step2/?type=trade")
        self.assertContains(page, "Clubs in the deal")
        self.assertContains(page, 'id="trade-clubs"')
        self.assertContains(page, "multiple")
        self.assertContains(page, "Cap, cash, and IFA")
        roster = self.client.get(f"/transactions/form/trade-roster/?teams={self.team.id}")
        self.assertEqual(roster.status_code, 200)
        player = roster.json()["teams"][0]["players"][0]
        self.assertEqual(player["name"], "Covered Player")
        self.assertEqual([row["year"] for row in player["years"]], [2027, 2028])

        posted = self.client.post(
            "/transactions/form/step2/?type=trade",
            {
                "team": str(self.team.id),
                "notes": "",
                "deal": json.dumps({
                    "clubs": [self.team.id, self.other_team.id],
                    "pieces": [
                        {
                            "kind": "player",
                            "from": self.team.id,
                            "to": self.other_team.id,
                            "player": self.player.pk,
                            "coverage": [
                                {"year": 2027, "salary": 1_000_000, "payers": [{"team": self.other_team.id, "percent": 100, "amount": 1_000_000, "name": "Other"}]},
                                {"year": 2028, "salary": 2_000_000, "payers": [{"team": self.other_team.id, "percent": 100, "amount": 2_000_000, "name": "Other"}]},
                            ],
                        },
                        {"kind": "cap_space", "from": self.team.id, "to": self.other_team.id, "amount": 250000},
                        {"kind": "ifa_pool", "from": self.other_team.id, "to": self.team.id, "amount": 100000},
                    ],
                }),
            },
        )
        self.assertEqual(posted.status_code, 302, posted.content[:500] if posted.status_code != 302 else "")


class FilingIlAndOptionsTests(TestCase):
    def setUp(self):
        from npl.models import Season

        self.user = User.objects.create_user(email="filing@example.com", password="secret")
        self.owner = Owner.objects.create(name="Filing", user=self.user)
        self.team = Team.objects.create(full_name="Filing Club", short_name="Filing", abbreviation="FIL")
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="400001",
            name="Hurt Player",
            first_name="Hurt",
            last_name="Player",
            team=self.team,
            roster_40man=True,
            options=2,
        )
        Season.objects.create(year=2026, phase=Season.REGULAR, is_current=True)
        self.client.force_login(self.user)

    def test_injured_list_web_submission_is_effective_on_processing_monday(self):
        import datetime

        from npl.forms import InjuredListForm
        from npl.models import TransactionProposal, TransactionSubmission
        from npl.transactions.service import next_processing_week, submit_from_form

        self.assertNotIn("retroactive_date", InjuredListForm(user=self.user).fields)
        page = self.client.get("/transactions/form/step2/?type=injured_list")
        self.assertContains(page, "The placement is effective the Monday the transaction is processed.")
        self.assertNotContains(page, "retroactive")
        self.assertNotContains(page, "Retroactive")

        retro = datetime.date(2020, 1, 6)
        posted = self.client.post(
            "/transactions/form/step2/?type=injured_list",
            {
                "team": str(self.team.id),
                "player": self.player.mlb_id,
                "il_type": "7-day",
                "injury_description": "Hamstring",
                "retroactive_date": retro.isoformat(),
                "effective_date": retro.isoformat(),
            },
        )
        self.assertEqual(posted.status_code, 302, posted.content[:800])
        proposal = TransactionProposal.objects.get()
        monday = next_processing_week()
        self.assertEqual(proposal.effective_date, monday)
        self.assertEqual(proposal.processing_week, monday)
        self.assertNotEqual(proposal.effective_date, retro)
        stored = TransactionSubmission.objects.get().form_data
        self.assertNotIn("retroactive_date", stored)

        other = Player.objects.create(
            mlb_id="400002",
            name="Other Hurt Player",
            first_name="Other",
            last_name="Hurt",
            team=self.team,
            roster_40man=True,
        )
        direct = submit_from_form(
            self.user,
            "injured_list",
            {
                "team": self.team,
                "player": other,
                "il_type": "7-day",
                "injury_description": "Oblique",
                "retroactive_date": retro,
                "effective_date": retro,
            },
            source="web",
        )
        self.assertEqual(direct.effective_date, next_processing_week())
        self.assertEqual(direct.processing_week, direct.effective_date)
        self.assertNotEqual(direct.effective_date, retro)

    def test_option_form_data_is_triple_a_without_a_destination_field(self):
        from npl.forms import OptionToMinorsForm
        from npl.models import TransactionSubmission

        form = OptionToMinorsForm(
            user=self.user,
            data={"team": str(self.team.id), "player": self.player.mlb_id, "notes": ""},
        )
        self.assertNotIn("destination_level", form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["destination_level"], "AAA")

        posted = self.client.post(
            "/transactions/form/step2/?type=option_minors",
            {"team": str(self.team.id), "player": self.player.mlb_id, "notes": ""},
        )
        self.assertEqual(posted.status_code, 302, posted.content[:800])
        submission = TransactionSubmission.objects.get()
        self.assertEqual(submission.form_data["destination_level"], "AAA")
        listing = self.client.get("/transactions/list/")
        self.assertContains(listing, "to AAA")
        step = self.client.get("/transactions/form/step2/?type=option_minors")
        self.assertContains(step, "Every option goes to Triple-A.")
        self.assertNotContains(step, "Destination Level")
        self.assertNotContains(step, 'name="destination_level"')

    def test_recall_queryset_is_only_optioned_triple_a_players(self):
        from npl.forms import RecallOptionForm

        optioned = Player.objects.create(
            mlb_id="400010",
            name="Optioned Player",
            first_name="Optioned",
            last_name="Player",
            team=self.team,
            roster_tripleA_option=True,
        )
        aa = Player.objects.create(
            mlb_id="400011",
            name="Double A Player",
            first_name="Double",
            last_name="Player",
            team=self.team,
            roster_doubleA=True,
        )
        inactive = Player.objects.create(
            mlb_id="400012",
            name="Inactive Option",
            first_name="Inactive",
            last_name="Option",
            team=self.team,
            roster_tripleA_option=True,
            active=False,
        )
        form = RecallOptionForm(user=self.user)
        self.assertNotIn("from_level", form.fields)
        self.assertEqual(
            form.fields["player"].help_text,
            "Bring back a player on optional assignment at Triple-A.",
        )
        ids = set(form.fields["player"].queryset.values_list("mlb_id", flat=True))
        self.assertIn(optioned.mlb_id, ids)
        self.assertNotIn(aa.mlb_id, ids)
        self.assertNotIn(inactive.mlb_id, ids)
        self.assertNotIn(self.player.mlb_id, ids)

    def test_menu_sends_aa_and_a_callups_through_a_purchase(self):
        menu = self.client.get("/transactions/form/")
        self.assertContains(menu, 'href="/transactions/form/step2/?type=option_minors"')
        self.assertContains(menu, "Option to Minor Leagues")
        self.assertContains(menu, 'href="/transactions/form/step2/?type=recall_option"')
        self.assertContains(menu, "Recall an Option")
        self.assertContains(menu, 'href="/transactions/form/step2/?type=purchase_contract"')
        self.assertNotContains(menu, "The player is sent to Triple-A and needs an option year left.")
        purchase_hint = (
            "A player at Double-A or Single-A is brought onto the 40-man by purchasing his contract, "
            "not by recalling an option."
        )
        self.assertNotContains(menu, purchase_hint)
        purchase = self.client.get("/transactions/form/step2/?type=purchase_contract")
        self.assertContains(purchase, purchase_hint)


class MlbSigningWindowTests(TestCase):
    """MLB signings stay closed until a director opens the window.

    The offseason phase is not the switch. A nontender still follows that phase.
    """

    def setUp(self):
        from npl.models import Season

        self.user = User.objects.create_user(email="sign@example.com", password="secret")
        self.owner = Owner.objects.create(name="Signer", user=self.user)
        self.team = Team.objects.create(full_name="Chicago Orphans", short_name="Orphans", abbreviation="ORP")
        self.team.owners.add(self.owner)
        self.rostered = Player.objects.create(
            mlb_id="645261",
            name="Rostered Player",
            first_name="Rostered",
            last_name="Player",
            team=self.team,
            roster_40man=True,
        )
        self.released = Player.objects.create(
            mlb_id="645262",
            name="Released Player",
            first_name="Released",
            last_name="Player",
            team=self.team,
        )
        self.free_agent = Player.objects.create(
            mlb_id="645277",
            name="Ozzie Albies",
            first_name="Ozzie",
            last_name="Albies",
            is_owned=False,
        )
        self.season = Season.objects.create(year=2026, phase=Season.OFFSEASON, is_current=True)
        self.client = Client()
        self.client.force_login(self.user)

    def _signing_post(self, kind, **extra):
        data = {
            "team": str(self.team.id),
            "signing_kind": kind,
            "player": self.free_agent.mlb_id,
            "player_name": "Ozzie Albies",
            "years": "1",
            "total_amount": "1000000",
            "points": "11",
        }
        data.update(extra)
        return self.client.post("/transactions/form/step2/?type=signing", data)

    def test_an_mlb_signing_cannot_be_filed_now_and_other_open_kinds_can(self):
        from npl.models import Season

        from npl.models import LeagueSettings

        self.assertEqual(Season.league_phase(), Season.OFFSEASON)
        self.assertFalse(LeagueSettings.signings_are_open())
        closed = "Contract signings are closed."

        menu = self.client.get("/transactions/form/")
        self.assertNotContains(menu, "Free Agent or Contract Signing")
        self.assertNotContains(menu, "IFA Signing")
        self.assertNotContains(menu, "Offseason Transactions")
        self.assertNotContains(menu, "type=signing")
        self.assertNotContains(menu, "type=ifa_signing")
        self.assertNotContains(menu, "type=offseason")
        self.assertContains(menu, "Non-Tender")
        self.assertContains(menu, 'href="/transactions/form/step2/?type=non_tender"')

        page = self.client.get("/transactions/form/step2/?type=signing", follow=True)
        self.assertContains(page, closed)
        self.assertNotContains(page, "once the league is in the offseason")
        self.assertNotContains(page, "Offseason MLB signing")
        self.assertNotContains(page, "Free Agent or Contract Signing")

        form_post = self.client.post(
            "/transactions/form/step2/?type=signing",
            {
                "team": str(self.team.id),
                "signing_kind": "mlb_signing",
                "player": self.free_agent.mlb_id,
                "player_name": "Ozzie Albies",
                "years": "1",
                "total_amount": "1000000",
                "points": "11",
            },
            follow=True,
        )
        self.assertContains(form_post, closed)
        self.assertFalse(TransactionProposal.objects.filter(kind="mlb_signing").exists())

        api = self.client.post(
            "/api/v1/transactions/proposals/",
            data=json.dumps(
                {
                    "team": self.team.id,
                    "code": "mlb_signing",
                    "notes": "Ozzie Albies",
                    "assets": [
                        {
                            "asset_type": "player",
                            "raw_label": "Ozzie Albies",
                            "contract_terms": {"years": 1, "points": "11"},
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(api.status_code, 400, api.content)
        self.assertIn(closed, api.json()["error"])
        self.assertFalse(TransactionProposal.objects.filter(kind="mlb_signing").exists())

        with self.assertRaises(TransactionError) as direct:
            create_proposal(
                user=self.user,
                team=self.team,
                code="mlb_signing",
                contract_terms={"years": 1, "points": "11"},
                assets=[{"asset_type": "player", "raw_label": "Ozzie Albies"}],
            )
        self.assertIn(closed, str(direct.exception))

        for blocked in ("ifa_signing", "minor_signing", "in_season_fa", "extension"):
            with self.assertRaises(TransactionError) as refused_kind:
                create_proposal(
                    user=self.user,
                    team=self.team,
                    code=blocked,
                    contract_terms={"years": 1, "total": 1_000_000},
                    assets=[{"asset_type": "player", "raw_label": "Ozzie Albies"}],
                )
            self.assertIn(closed, str(refused_kind.exception))

        sneaky = self.client.post(
            "/transactions/form/step2/?type=offseason",
            {
                "team": str(self.team.id),
                "player": self.free_agent.mlb_id,
                "transaction_type": "signing",
                "transaction_details": "Ozzie Albies, 11 points",
            },
            follow=True,
        )
        self.assertContains(sneaky, closed)
        ifa_page = self.client.get("/transactions/form/step2/?type=ifa_signing", follow=True)
        self.assertContains(ifa_page, closed)
        self.assertFalse(TransactionProposal.objects.filter(kind="mlb_signing").exists())
        self.assertFalse(TransactionProposal.objects.filter(kind="ifa_signing").exists())

        nontender = create_proposal(
            user=self.user,
            team=self.team,
            code="non_tender",
            assets=[{"asset_type": "player", "player": self.rostered}],
        )
        spare = Player.objects.create(
            mlb_id="645263",
            name="Spare Player",
            first_name="Spare",
            last_name="Player",
            team=self.team,
        )
        released = create_proposal(
            user=self.user,
            team=self.team,
            code="release",
            assets=[{"asset_type": "player", "player": spare}],
        )
        filed = set(TransactionProposal.objects.values_list("kind", flat=True))
        self.assertIn("non_tender", filed)
        self.assertIn("release", filed)
        self.assertNotIn("mlb_signing", filed)
        self.assertNotIn("ifa_signing", filed)
        self.assertNotIn("minor_signing", filed)
        self.assertNotIn("extension", filed)
        self.assertEqual(nontender.status, TransactionProposal.EXECUTED)
        self.assertEqual(released.status, TransactionProposal.EXECUTED)
        self.rostered.refresh_from_db()
        self.free_agent.refresh_from_db()
        self.assertIsNone(self.rostered.team_id)
        self.assertIsNone(self.free_agent.team_id)

        self.season.phase = Season.REGULAR
        self.season.save(update_fields=["phase"])
        with self.assertRaises(TransactionError) as regular:
            create_proposal(
                user=self.user,
                team=self.team,
                code="mlb_signing",
                contract_terms={"years": 1, "points": "11"},
                assets=[{"asset_type": "player", "raw_label": "Ozzie Albies"}],
            )
        self.assertIn(closed, str(regular.exception))
        self.assertNotIn("once the league is in the offseason", str(regular.exception))

        self.season.phase = Season.OFFSEASON
        self.season.save(update_fields=["phase"])
        with self.assertRaises(TransactionError) as still_closed:
            create_proposal(
                user=self.user,
                team=self.team,
                code="mlb_signing",
                contract_terms={"years": 1, "points": "11"},
                assets=[{"asset_type": "player", "raw_label": "Ozzie Albies"}],
            )
        self.assertIn(closed, str(still_closed.exception))

        league = LeagueSettings.load()
        league.mlb_signings_open = True
        league.save(update_fields=["mlb_signings_open"])
        self.assertEqual(Season.league_phase(), Season.OFFSEASON)
        opened_menu = self.client.get("/transactions/form/")
        self.assertContains(opened_menu, "Free Agent or Contract Signing")
        self.assertContains(opened_menu, "IFA Signing")
        self.assertContains(opened_menu, "Offseason Transactions")
        self.assertNotContains(opened_menu, closed)
        opened = self.client.get("/transactions/form/step2/?type=signing")
        self.assertContains(opened, "Offseason MLB signing")
        self.assertNotContains(opened, closed)
        minor = self._signing_post("minor_signing", points="1.5", total_amount="")
        self.assertEqual(minor.status_code, 302, minor.content[:800])
        ifa = self.client.post(
            "/transactions/form/step2/?type=ifa_signing",
            {
                "team": str(self.team.id),
                "signing_kind": "ifa_signing",
                "player_name": "International Kid",
                "years": "1",
                "total_amount": "500000",
            },
        )
        self.assertEqual(ifa.status_code, 302, ifa.content[:800])
        kept = create_proposal(
            user=self.user,
            team=self.team,
            code="mlb_signing",
            notes="Already proposed",
            contract_terms={"years": 1, "points": "11"},
            assets=[{"asset_type": "player", "player": self.free_agent}],
        )
        self.assertEqual(kept.status, TransactionProposal.PROPOSED)

        league.mlb_signings_open = False
        league.save(update_fields=["mlb_signings_open"])
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="mlb_signing",
                contract_terms={"years": 1, "points": "11"},
                assets=[{"asset_type": "player", "raw_label": "Another Free Agent"}],
            )
        kept.refresh_from_db()
        self.assertEqual(kept.status, TransactionProposal.PROPOSED)
        self.assertEqual(kept.kind, "mlb_signing")
        self.assertFalse(Transaction.objects.filter(proposal=kept).exists())

    def test_a_director_closes_the_other_calendar_windows(self):
        from datetime import timedelta

        from django.utils import timezone

        from npl.models import Auction, LeagueSettings

        league = LeagueSettings.load()
        league.league_year = 2031
        league.contract_purchases_open = False
        league.option_decisions_open = False
        league.bidding_paused = True
        league.site_auctions_public = True
        league.save()
        self.assertEqual(LeagueSettings.year(), 2031)

        with self.assertRaises(TransactionError) as purchase:
            create_proposal(
                user=self.user,
                team=self.team,
                code="purchase_contract",
                assets=[{"asset_type": "player", "player": self.rostered}],
            )
        self.assertIn("Contract purchases are closed", str(purchase.exception))

        with self.assertRaises(TransactionError) as offer:
            create_proposal(
                user=self.user,
                team=self.team,
                code="qualifying_offer",
                contract_terms={"years": 1, "total": 1_000_000},
                assets=[{"asset_type": "player", "player": self.rostered}],
            )
        self.assertIn("Qualifying offers and option decisions are closed", str(offer.exception))

        auction = Auction.objects.create(
            player=self.free_agent,
            closes=timezone.now() + timedelta(days=2),
            min_bid=1,
            active=True,
        )
        bid = self.client.get(f"/api/v1/auctions/bid/{auction.id}/?bid=5")
        self.assertEqual(bid.status_code, 200)
        self.assertIn("Bidding is paused", bid.json()["message"])
        self.assertFalse(bid.json()["success"])
