"""Staff roster-status fixes over MCP (issue #149)."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl import models
from npl.api_tokens import generate_token
from npl.mcp_app import roster_status
from npl.mcp_app.context import reset_current_token, set_current_token
from npl.mcp_app.tools import build_mcp
from npl.transactions.moves import manifest_executed_moves

User = get_user_model()


class RosterStatusToolTests(TestCase):
    def setUp(self):
        models.Season.objects.create(year=2027, phase=models.Season.OFFSEASON, is_current=True)
        self.team = models.Team.objects.create(full_name="Durham Test", short_name="Test", abbreviation="TST")
        self.other = models.Team.objects.create(full_name="Other Club", short_name="Other", abbreviation="OTH")
        self.staff = User.objects.create_user(email="staff@example.com", password="x", is_staff=True)
        self.owner_user = User.objects.create_user(email="owner@example.com", password="x")
        self.staff_write, _ = generate_token(self.staff, "staff", "read_write")
        self.staff_read, _ = generate_token(self.staff, "staff-read", "read")
        self.owner_write, _ = generate_token(self.owner_user, "owner", "read_write")
        self.optioned = models.Player.objects.create(
            mlb_id="1001", name="On Option", team=self.team,
            roster_40man=True, roster_tripleA_option=True, options=2,
        )
        self.eos = models.Player.objects.create(
            mlb_id="1002", name="Eos Player", team=self.team, roster_40man=True, roster_eosIL=True,
        )
        self.il56 = models.Player.objects.create(
            mlb_id="1007", name="Il Player", team=self.team, roster_40man=True, roster_56dayIL=True,
        )
        self.clean = models.Player.objects.create(
            mlb_id="1003", name="Clean Player", team=self.team, roster_40man=True,
        )
        self.outright = models.Player.objects.create(
            mlb_id="1004", name="Outright Player", team=self.other, roster_outrighted=True,
        )
        self.loose = models.Player.objects.create(
            mlb_id="1005", name="Loose Player", team=self.other, roster_tripleA=True,
        )
        self.foreign = models.Player.objects.create(
            mlb_id="1006", name="Foreign Player", team=self.other, roster_foreign=True,
        )

    def _call(self, token, fn, *args, **kwargs):
        reset = set_current_token(token)
        try:
            return fn(*args, **kwargs)
        finally:
            reset_current_token(reset)

    def test_tools_are_registered(self):
        names = {tool.name for tool in build_mcp()._tool_manager.list_tools()}
        self.assertIn("staff_list_roster_status_problems", names)
        self.assertIn("staff_set_roster_status", names)
        self.assertIn("staff_list_roster_corrections", names)

    def test_non_staff_key_is_refused(self):
        found = self._call(self.owner_write, roster_status.list_roster_status_problems)
        self.assertIn("staff", found["error"])
        fixed = self._call(self.owner_write, roster_status.set_roster_status, ["1001"], "mlb", dry_run=False)
        self.assertIn("staff", fixed["error"])
        self.optioned.refresh_from_db()
        self.assertTrue(self.optioned.roster_tripleA_option)

    def test_read_key_can_preview_but_not_apply(self):
        preview = self._call(self.staff_read, roster_status.set_roster_status, ["1001"], "mlb")
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["applied"], 0)
        refused = self._call(self.staff_read, roster_status.set_roster_status, ["1001"], "mlb", dry_run=False)
        self.assertIn("read-only", refused["error"])

    def test_offseason_problems_list_the_players_in_between(self):
        found = self._call(self.staff_read, roster_status.list_roster_status_problems)
        self.assertEqual(found["phase"], models.Season.OFFSEASON)
        rows = {row["mlb_id"]: row for row in found["players"]}
        self.assertEqual(set(rows), {"1001", "1002", "1005", "1007"})
        self.assertEqual(rows["1001"]["suggested_status"], "mlb")
        self.assertEqual(rows["1007"]["suggested_status"], "mlb")
        self.assertEqual(rows["1002"]["suggested_status"], "mlb")
        self.assertIsNone(rows["1005"]["suggested_status"])
        one_club = self._call(self.staff_read, roster_status.list_roster_status_problems, team="OTH")
        self.assertEqual([row["mlb_id"] for row in one_club["players"]], ["1005"])

    def test_an_option_is_not_a_problem_in_season(self):
        models.Season.objects.update(phase=models.Season.REGULAR)
        found = self._call(self.staff_read, roster_status.list_roster_status_problems)
        self.assertNotIn("1001", {row["mlb_id"] for row in found["players"]})
        self.assertNotIn("1007", {row["mlb_id"] for row in found["players"]})

    def test_preview_changes_nothing(self):
        preview = self._call(self.staff_write, roster_status.set_roster_status, ["1002"], "mlb")
        row = preview["results"][0]
        self.assertEqual(row["changed_flags"], {"roster_eosIL": False})
        self.assertEqual(row["club_counts_before"]["forty_man"], 3)
        self.assertEqual(row["club_counts_after"]["forty_man"], 4)
        self.eos.refresh_from_db()
        self.assertTrue(self.eos.roster_eosIL)
        self.assertFalse(models.RosterCorrection.objects.exists())

    def test_apply_moves_onto_the_forty_and_keeps_options(self):
        result = self._call(
            self.staff_write, roster_status.set_roster_status, ["1001", "1002"], "mlb",
            note="Options end with the season.", dry_run=False,
        )
        self.assertEqual(result["applied"], 2, result)
        self.optioned.refresh_from_db()
        self.assertTrue(self.optioned.roster_40man)
        self.assertFalse(self.optioned.roster_tripleA_option)
        self.assertFalse(self.optioned.roster_tripleA)
        self.assertEqual(self.optioned.options, 2)
        self.assertEqual(self.optioned.player_level, "MLB")
        correction = models.RosterCorrection.objects.get(player=self.optioned)
        self.assertEqual(correction.made_by, self.staff)
        self.assertTrue(correction.flags_before["roster_tripleA_option"])
        self.assertFalse(models.Transaction.objects.exists())
        self.assertFalse(models.TransactionProposal.objects.exists())

    def test_outright_takes_him_off_the_forty(self):
        result = self._call(self.staff_write, roster_status.set_roster_status, ["1003"], "outrighted", dry_run=False)
        self.assertEqual(result["applied"], 1, result)
        self.clean.refresh_from_db()
        self.assertFalse(self.clean.roster_40man)
        self.assertTrue(self.clean.roster_outrighted)
        self.assertEqual(self.clean.player_level, "AAA")

    def test_refusals(self):
        bad = self._call(self.staff_write, roster_status.set_roster_status, ["1003"], "waived")
        self.assertIn("Unknown status", bad["results"][0]["error"])
        foreign = self._call(self.staff_write, roster_status.set_roster_status, ["1006"], "mlb", dry_run=False)
        self.assertIn("foreign", foreign["results"][0]["error"])
        missing = self._call(self.staff_write, roster_status.set_roster_status, ["9999"], "mlb")
        self.assertIn("No player", missing["results"][0]["error"])
        same = self._call(self.staff_write, roster_status.set_roster_status, ["1003"], "mlb", dry_run=False)
        self.assertEqual(same["applied"], 0)
        self.assertFalse(models.RosterCorrection.objects.exists())

    def test_a_sheet_reload_does_not_undo_a_fix(self):
        self._call(self.staff_write, roster_status.set_roster_status, ["1001"], "mlb", dry_run=False)
        # What a sheet reload does: the workbook puts him back on option.
        models.Player.objects.filter(pk=self.optioned.pk).update(roster_tripleA_option=True)
        applied = manifest_executed_moves()
        self.assertIn(("roster_correction", self.optioned), [(kind, player) for kind, player, _ in applied])
        self.optioned.refresh_from_db()
        self.assertFalse(self.optioned.roster_tripleA_option)
        # A second replay finds nothing to change.
        self.assertEqual(manifest_executed_moves(), [])

    def test_replay_skips_a_player_who_changed_clubs(self):
        self._call(self.staff_write, roster_status.set_roster_status, ["1001"], "mlb", dry_run=False)
        models.Player.objects.filter(pk=self.optioned.pk).update(team=self.other, roster_tripleA_option=True)
        manifest_executed_moves()
        self.optioned.refresh_from_db()
        self.assertTrue(self.optioned.roster_tripleA_option)

    def test_corrections_are_listed(self):
        self._call(self.staff_write, roster_status.set_roster_status, ["1001"], "mlb", note="fix", dry_run=False)
        listed = self._call(self.staff_read, roster_status.list_roster_corrections, team="TST")
        self.assertEqual(len(listed["corrections"]), 1)
        self.assertEqual(listed["corrections"][0]["note"], "fix")
        self.assertEqual(listed["corrections"][0]["made_by"], "staff@example.com")
