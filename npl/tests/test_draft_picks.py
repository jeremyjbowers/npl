"""Rule 4 picks load from the draft sheet, show on team pages, and trade."""

import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl import draft_picks
from npl.forms import TradeProposalForm
from npl.mcp_app import services as mcp_services
from npl.models import DraftPick, Owner, Season, Team, TransactionProposal
from npl.transactions.service import (
    TransactionError,
    agree,
    create_proposal,
    execute_proposal,
    submit_from_form,
)

User = get_user_model()
YEAR = settings.LEAGUE_YEAR

HEADER = [
    ["", "2027", "", "", "", "", "", "", "NPL First Year Player Draft - 2027"],
    ["", "RD", "RDP", "RawI", "TID", "DPID", "X", "DTID", "RD", "RDP", "P#", "Slot", "Team", "Original Team"],
    ["1", "-", "-", "-", "-", "-", "", "-", "Round 1"],
]


def pick_row(rd, rdp, overall, tid, dtid, slot, holder, original, dpid=None):
    dpid = dpid or f"2027.{tid}.{rd}"
    return ["", rd, rdp, overall, str(tid), dpid, "", str(dtid), rd, rdp, overall, slot, holder, original]


def sheet():
    return HEADER + [
        # Durham's first went to the DockHounds.
        pick_row("1", "14", "14", 15, 5, "$5,444,900", "Milwaukee DockHounds", "Durham Tobacconists"),
        pick_row("1", "15", "15", 3, 3, "$5,241,000", "Central City Speedsters", "Central City Speedsters"),
        ["1.1", "-", "-", "-", "-", "-", "", "-", "PPI"],
        # A PPI pick nobody has earned yet.
        ["", "1.1", "1", "-", "4", "2027.4.1.1", "-", "-", "1.1", "1", "-", "-", "-", "Dallas Perwar"],
        ["2", "-", "-", "-", "-", "-", "", "-", "ROUND 2"],
        pick_row("2", "14", "38", 15, 15, "$2,633,100", "Durham Tobacconists", "Durham Tobacconists"),
        pick_row("4", "6", "78", 13, 15, "$1,069,600", "Durham Tobacconists", "Nuremberg GmbH"),
        pick_row("6", "14", "134", 15, 15, "$300,000", "Durham Tobacconists", "Durham Tobacconists"),
        ["11", "-", "-", "-", "-", "-", "", "-", "CLOSEOUT"],
    ]


class DraftPickTests(TestCase):
    def setUp(self):
        self.director = User.objects.create_user(email="director@example.com", password="x", is_staff=True)
        self.durham_user = User.objects.create_user(email="durham@example.com", password="x")
        self.speed_user = User.objects.create_user(email="speed@example.com", password="x")
        Season.objects.create(year=YEAR, phase=Season.OFFSEASON, is_current=True)
        self.durham = self._team("Durham Tobacconists", "Tobacconists", "DUR", self.durham_user)
        self.speed = self._team("Central City Speedsters", "Speedsters", "CCS", self.speed_user)
        self.dock = self._team("Milwaukee DockHounds", "DockHounds", "MIL")
        self.gmbh = self._team("Nuremberg GmbH", "GmbH", "NUR")
        self.perwar = self._team("Dallas Perwar", "Perwar", "DAL")

    def _team(self, full, short, abbr, user=None):
        team = Team.objects.create(full_name=full, short_name=short, abbreviation=abbr, cash=5_000_000, ifa=0)
        if user:
            team.owners.add(Owner.objects.create(name=short, user=user))
        return team

    def _load(self, values=None, **kwargs):
        rows = draft_picks.parse_rule4_rows(values or sheet(), 2027)
        return draft_picks.load_rule4_picks(rows, 2027, **kwargs)

    def test_parse_reads_pick_rows_and_skips_headers(self):
        rows = draft_picks.parse_rule4_rows(sheet(), 2027)
        self.assertEqual(len(rows), 6)
        first = rows[0]
        self.assertEqual(first["sheet_pick_id"], "2027.15.1")
        self.assertEqual((first["holder"], first["original"]), (5, 15))
        self.assertEqual(first["slot_value"], 5_444_900)
        self.assertEqual(first["overall_pick_number"], 14)
        ppi = rows[2]
        self.assertEqual(ppi["round_label"], "1.1")
        self.assertFalse(ppi["assigned"])

    def test_load_assigns_picks_with_slot_values(self):
        report = self._load()
        self.assertEqual(len(report["created"]), 5)
        self.assertEqual(report["placeholders"], ["2027.4.1.1"])
        pick = DraftPick.objects.get(sheet_pick_id="2027.15.1")
        self.assertEqual(pick.team, self.dock)
        self.assertEqual(pick.original_team, self.durham)
        self.assertEqual(pick.slot_value, 5_444_900)
        self.assertEqual(pick.draft_type, DraftPick.RULE4_TYPE)
        self.assertEqual(pick.overall_pick_number, 14)
        self.assertEqual(pick.label, "2027 Rule 4, Round 1, #14 (Tobacconists)")
        self.assertEqual(DraftPick.objects.get(sheet_pick_id="2027.13.4").team, self.durham)

    def test_load_is_idempotent_and_picks_up_sheet_changes(self):
        self._load()
        again = self._load()
        self.assertEqual(again["created"], [])
        self.assertEqual(again["updated"], [])
        self.assertEqual(len(again["unchanged"]), 5)
        self.assertEqual(DraftPick.objects.count(), 5)

        changed = sheet()
        changed[3] = pick_row("1", "14", "14", 15, 3, "$5,500,000", "Central City Speedsters", "Durham Tobacconists")
        report = self._load(changed)
        self.assertEqual(len(report["updated"]), 1)
        pick = DraftPick.objects.get(sheet_pick_id="2027.15.1")
        self.assertEqual((pick.team, pick.slot_value), (self.speed, 5_500_000))

    def test_dry_run_writes_nothing(self):
        report = self._load(dry_run=True)
        self.assertEqual(len(report["created"]), 5)
        self.assertEqual(DraftPick.objects.count(), 0)

    def test_slot_pool_counts_rounds_one_through_five(self):
        self._load()
        summary = draft_picks.team_pick_summary(self.durham)
        self.assertEqual([p.sheet_pick_id for p in summary["picks"]], ["2027.15.2", "2027.13.4", "2027.15.6"])
        self.assertEqual(summary["slot_pool"], 2_633_100 + 1_069_600)

    def test_team_page_lists_picks(self):
        self._load()
        self.client.force_login(self.durham_user)
        page = self.client.get("/teams/tobacconists/financials/")
        self.assertContains(page, "Draft picks (3)")
        self.assertContains(page, "Slot pool $3,702,700")
        self.assertContains(page, "$1,069,600")
        self.assertContains(page, "GmbH")

    def test_trade_roster_includes_picks(self):
        self._load()
        self.client.force_login(self.durham_user)
        payload = self.client.get(f"/transactions/form/trade-roster/?teams={self.durham.id}").json()
        picks = payload["teams"][0]["picks"]
        self.assertEqual(len(picks), 3)
        self.assertEqual(picks[0]["slot_value"], 2_633_100)

    def _form(self, pick, sender):
        return TradeProposalForm(
            user=self.durham_user,
            data={
                "team": str(self.durham.id),
                "deal": json.dumps(
                    {
                        "clubs": [self.durham.id, self.speed.id],
                        "pieces": [
                            {"kind": "draft_pick", "from": sender.id, "to": (self.speed if sender == self.durham else self.durham).id, "draft_pick": pick.pk},
                            {"kind": "cash", "from": self.speed.id, "to": self.durham.id, "amount": 100_000},
                        ],
                    }
                ),
            },
        )

    def test_a_traded_pick_moves_with_its_slot_when_the_trade_posts(self):
        self._load()
        pick = DraftPick.objects.get(sheet_pick_id="2027.15.2")
        form = self._form(pick, self.durham)
        self.assertTrue(form.is_valid(), form.errors)
        proposal = submit_from_form(self.durham_user, "trade", form.cleaned_data)
        asset = proposal.assets.get(asset_type="draft_pick")
        self.assertEqual(asset.draft_pick, pick)
        self.assertEqual(asset.raw_label, "2027 Rule 4, Round 2, #38 (Tobacconists)")
        agree(self.speed_user, proposal)
        proposal.refresh_from_db()
        execute_proposal(self.director, proposal)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        pick.refresh_from_db()
        self.assertEqual(pick.team, self.speed)
        self.assertEqual(draft_picks.team_pick_summary(self.speed)["slot_pool"], 5_241_000 + 2_633_100)

        # The sheet has not caught up yet. The site trade wins and is reported.
        report = self._load()
        pick.refresh_from_db()
        self.assertEqual(pick.team, self.speed)
        self.assertEqual(len(report["kept"]), 1)

    def test_a_club_cannot_trade_a_pick_it_does_not_hold(self):
        self._load()
        pick = DraftPick.objects.get(sheet_pick_id="2027.15.1")  # DockHounds hold it.
        form = self._form(pick, self.durham)
        self.assertFalse(form.is_valid())
        self.assertIn("belongs to DockHounds", str(form.errors))
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.durham_user,
                team=self.durham,
                code="trade",
                counterparty_team=self.speed,
                assets=[{"asset_type": "draft_pick", "draft_pick": pick.pk, "from_team": self.durham, "to_team": self.speed}],
            )

    def test_mcp_inventory_shows_slot_pool_and_ids(self):
        self._load()
        payload = mcp_services.list_pick_inventory(team="DUR")
        club = payload["clubs"][0]
        self.assertEqual(club["slot_pool"], 3_702_700)
        self.assertTrue(all(pick["id"] and pick["label"] for pick in club["picks"]))
        roster = mcp_services.get_team_roster(abbreviation="DUR")
        self.assertEqual(roster["draft_picks"]["slot_pool"], 3_702_700)
