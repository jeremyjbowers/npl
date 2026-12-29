"""Staff audit: the checks behind the Staff audit tab, the league page and the MCP tool."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl import models, staff_audit
from npl.api_tokens import generate_token
from npl.mcp_app import staff, staff_records
from npl.mcp_app.context import reset_current_token, set_current_token
from npl.mcp_app.tools import build_mcp
from npl.payroll import club_books

User = get_user_model()
YEAR = settings.LEAGUE_YEAR


class StaffAuditTests(TestCase):
    def setUp(self):
        models.Season.objects.create(year=YEAR, is_current=True)
        self.dur = models.Team.objects.create(full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR")
        self.val = models.Team.objects.create(full_name="New York Valkyries", short_name="Valkyries", abbreviation="NYV")
        self.gmb = models.Team.objects.create(full_name="Nuremberg GmbH", short_name="GmbH", abbreviation="GMB")
        self.director = User.objects.create_user(email="director@example.com", password="x", is_staff=True)
        self.owner = User.objects.create_user(email="owner@example.com", password="x")

    def deal(self, mlb_id, name, team, amount, holder=None, **flags):
        flags.setdefault("roster_40man", True)
        first, last = name.split(" ", 1)
        player = models.Player.objects.create(
            mlb_id=mlb_id, name=name, first_name=first, last_name=last, team=team, **flags
        )
        contract = models.Contract.objects.create(player=player, team=holder or team, total_years=1, total_amount=amount)
        models.ContractYear.objects.create(contract=contract, year=YEAR, amount=amount)
        return player

    def line(self, team, label, detail, amount, book="payroll"):
        return models.ClubLedgerEntry.objects.create(
            team=team, year=YEAR, book=book, label=label, detail=detail, amount=amount
        )

    def warnings(self, team):
        return [
            " ".join([w["text"], *(item["label"] for item in w["items"])])
            for w in staff_audit.audit_club(team, YEAR)["warnings"]
        ]

    def test_cap_math_adds_up_to_the_books(self):
        self.deal("1", "Tommy Edman", self.val, 10_000_000)
        self.line(self.val, "Release, Joe", "Released player", 1_000_000)
        result = staff_audit.audit_club(self.val, YEAR)
        math = result["cap_math"]
        self.assertEqual(math["contract_salary"], 10_000_000)
        self.assertEqual(math["payroll"], 11_000_000)
        self.assertEqual(math["cap_space"], club_books(self.val, YEAR)["cap_space"])
        self.assertEqual(len(math["payroll_lines"]), 1)

    def test_carried_salary_matches_the_other_club(self):
        self.deal("1", "Tommy Edman", self.val, 10_000_000)
        charge = self.line(self.dur, "Edman, Tommy", "Carried salary by Tobacconists", 5_325_000)
        self.line(self.val, "Edman, Tommy", "Carried salary by Tobacconists", -5_325_000)
        rows = staff_audit.audit_club(self.dur, YEAR)["carried"]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["ok"], rows[0]["problems"])
        self.assertEqual(rows[0]["other_side"][0]["club"], "Valkyries")
        self.assertEqual(rows[0]["id"], charge.pk)
        self.assertEqual(self.warnings(self.val), [])

    def test_a_second_credit_is_flagged_on_both_sides(self):
        # Today's Edman case: one charge, two credits, and only one club holds him.
        self.deal("1", "Tommy Edman", self.val, 10_000_000)
        self.line(self.dur, "Edman, Tommy", "Carried salary by Tobacconists", 5_325_000)
        self.line(self.val, "Edman, Tommy", "Carried salary by Tobacconists", -5_325_000)
        self.line(self.gmb, "Edman, Tommy", "Carried salary by Tobacconists", -5_325_000)
        self.assertTrue(any("more than one club" in text and "GmbH, Valkyries" in text for text in self.warnings(self.dur)))
        gmbh = self.warnings(self.gmb)
        # Lukas: credits travel with the player. Edman is on the Valkyries.
        self.assertTrue(any("now Valkyries" in text and "travel with the player" in text for text in gmbh), gmbh)
        self.assertFalse(any("travel with the player" in text for text in self.warnings(self.val)))

    def test_site_trade_lines_paid_by_count_as_carried_and_match(self):
        self.deal("1", "Tommy Edman", self.val, 10_000_000)
        self.line(self.dur, "Edman, Tommy", "Carried salary by Tobacconists (proposal #188)", 2_000_000)
        self.line(self.val, "Edman, Tommy", "Paid by Tobacconists (proposal #188)", -2_000_000)
        self.assertEqual(club_books(self.val, YEAR)["carried_salary"], -2_000_000)
        rows = staff_audit.audit_club(self.dur, YEAR)["carried"]
        self.assertTrue(rows[0]["ok"], rows[0]["problems"])
        self.assertEqual(self.warnings(self.val), [])

    def test_an_unmatched_line_and_a_former_club_name(self):
        self.line(self.dur, "Nobody, Some", "Carried salary by Nonexistent Club", 1_000_000)
        texts = self.warnings(self.dur)
        self.assertTrue(any("no matching line" in text for text in texts))
        self.assertTrue(any("no longer exists" in text for text in texts))

    def test_contracts_say_why_they_are_not_counted(self):
        self.deal("1", "Tejay Antone", None, 1_950_000, holder=self.val)
        self.deal("2", "Dietrich Enns", self.val, 1_380_000, roster_40man=False, roster_nonroster=True)
        self.deal("3", "Counted Guy", self.val, 2_000_000)
        rows = {row["player"]: row for row in staff_audit.audit_club(self.val, YEAR)["contracts"]}
        self.assertTrue(rows["Counted Guy"]["counted"])
        self.assertFalse(rows["Tejay Antone"]["counted"])
        self.assertIn("no longer on a club", rows["Tejay Antone"]["reason"])
        self.assertIn("Non-roster", rows["Dietrich Enns"]["reason"])
        # A free agent's leftover contract is listed, not warned about.
        self.assertFalse(any("Tejay Antone" in text for text in self.warnings(self.val)))

    def test_repeated_problems_share_one_line(self):
        self.deal("1", "Left One", self.gmb, 1_000_000, holder=self.val)
        self.deal("2", "Left Two", self.dur, 2_000_000, holder=self.val)
        rows = [w for w in staff_audit.audit_club(self.val, YEAR)["warnings"] if w["section"] == "contracts"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]["items"]), 2)
        self.assertIn("Left One (GmbH, $1,000,000)", [item["label"] for item in rows[0]["items"]])

    def test_player_whose_contract_another_club_holds(self):
        self.deal("1", "Moved Guy", self.dur, 3_000_000, holder=self.gmb)
        self.assertTrue(any("counted nowhere" in text for text in self.warnings(self.dur)))

    def test_forty_man_player_with_no_salary(self):
        models.Player.objects.create(mlb_id="9", name="No Deal", team=self.dur, roster_40man=True)
        result = staff_audit.audit_club(self.dur, YEAR)
        self.assertEqual([row["player"] for row in result["missing_contracts"]], ["No Deal"])

    def test_stale_stored_figure_is_flagged(self):
        self.deal("1", "Some One", self.dur, 1_000_000)
        models.Team.objects.filter(pk=self.dur.pk).update(cap_space=1)
        self.assertTrue(any("Stored cap space" in text for text in self.warnings(self.dur)))

    def test_cash_shown_against_ledger(self):
        models.Team.objects.filter(pk=self.dur.pk).update(cash=3_000_000)
        self.dur.refresh_from_db()
        self.line(self.dur, "Carried reserves", "", 2_000_000, book="cash")
        cash = staff_audit.audit_club(self.dur, YEAR)["cash"]
        self.assertEqual(cash["ledger_total"], 2_000_000)
        self.assertEqual(cash["not_in_ledger"], 1_000_000)

    def test_league_audit_lists_every_club(self):
        self.line(self.dur, "Nobody, Some", "Carried salary by Tobacconists", 1_000_000)
        result = staff_audit.audit_league(YEAR)
        self.assertEqual(len(result["clubs"]), 3)
        self.assertEqual(result["clubs"][0]["team"], "Tobacconists")

    # Pages

    def test_tab_is_staff_only(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get("/teams/tobacconists/audit/").status_code, 404)
        self.assertNotContains(self.client.get("/teams/tobacconists/"), "Staff audit")
        self.assertEqual(self.client.get("/staff/audit/").status_code, 404)
        self.client.logout()
        self.assertNotEqual(self.client.get("/teams/tobacconists/audit/").status_code, 200)

    def test_staff_see_the_tab_and_league_page(self):
        self.deal("1", "Tommy Edman", self.val, 10_000_000)
        self.line(self.dur, "Edman, Tommy", "Carried salary by Tobacconists", 5_325_000)
        self.client.force_login(self.director)
        self.assertContains(self.client.get("/teams/tobacconists/"), "Staff audit")
        page = self.client.get("/teams/tobacconists/audit/")
        self.assertContains(page, "Cap math")
        self.assertContains(page, "no matching line")
        self.assertContains(page, "/admin/npl/clubledgerentry/")
        league = self.client.get("/staff/audit/")
        self.assertContains(league, "Club books audit")
        self.assertContains(league, "/teams/tobacconists/audit/")

    # MCP

    def call(self, token, fn, *args, **kwargs):
        reset = set_current_token(token)
        try:
            return fn(*args, **kwargs)
        finally:
            reset_current_token(reset)

    def test_mcp_tool_is_staff_only(self):
        names = {tool.name for tool in build_mcp()._tool_manager.list_tools()}
        self.assertIn("staff_audit_club", names)
        owner_key, _ = generate_token(self.owner, "owner", "read")
        self.assertIn("error", self.call(owner_key, staff.audit_club, team="DUR"))
        staff_key, _ = generate_token(self.director, "staff", "read")
        club = self.call(staff_key, staff.audit_club, team="DUR")
        self.assertEqual(club["team"], "Tobacconists")
        league = self.call(staff_key, staff.audit_club)
        self.assertEqual(len(league["clubs"]), 3)

    def test_record_edit_preview_shows_cap_space_change(self):
        self.deal("1", "Tommy Edman", self.val, 10_000_000)
        credit = self.line(self.gmb, "Edman, Tommy", "Carried salary by Tobacconists", -5_325_000)
        key, _ = generate_token(self.director, "staff", "read_write")
        before = club_books(self.gmb, YEAR)["cap_space"]
        result = self.call(key, staff_records.delete_object, "clubledgerentry", credit.pk)
        self.assertTrue(result["dry_run"])
        change = {row["team"]: row for row in result["cap_space_changes"]}["GMB"]
        self.assertEqual(change["cap_space_before"], before)
        self.assertEqual(change["change"], -5_325_000)
        self.assertTrue(models.ClubLedgerEntry.objects.filter(pk=credit.pk).exists())
