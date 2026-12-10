"""The one-time repair puts MLS and Opt back to the team tab."""

from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from npl.models import Contract, Player, Team
from npl.sheetload import parse_team_sheet


def _team_tab():
    return [
        ["", "", "", "", "", "", "MLS", "OPT", "STA", "2027", "BUYOUT"],
        ["1", "Carrigg, Cole", "1703", "694249", "OF", "COL", "0.104", "3", "", "$760,000", ""],
        ["1", "Wells, Tyler", "128", "669330", "P", "BAL", "5.135", "99", "", "$780,000", ""],
        ["1", "Suarez, Albert", "4026", "544150", "P", "BAL", "3.059", "0", "", "$760,000", ""],
        ["1", "Repurchase, Guy", "9", "111111", "OF", "COL", "", "", "", "$700,000", ""],
        ["-", "Nimmala, Arjun", "619", "805796", "SS", "TOR", "2028", "", "", ""],
        ["-", "Outright, Kid", "620", "805797", "SS", "TOR", "2029", "1", "OR", ""],
        ["1", "Released, Guy", "77", "333333", "OF", "COL", "1.000", "3", "", "$700,000", ""],
        ["1", "Nobody, New", "78", "444444", "OF", "COL", "2.000", "3", "", "$700,000", ""],
    ]


def _service_tab():
    header = [
        "NAME",
        "SS#",
        "MLB#",
        "MLS",
        "OPT",
        "MLB DAYS",
        "OPTION DAYS",
        "NR DAYS",
        "SOS SERVICE YEARS",
        "SOS SERVICE DAYS",
        "OPTION USED?",
    ]
    return [
        header,
        ["Kershaw, Clayton", "1703", "477132", "17.124", "99", "187", "0", "0", "16", "0.124", "FALSE"],
        ["Wells, Tyler", "128", "669330", "4.140", "1", "187", "0", "0", "3", "0.14", "FALSE"],
        ["Calhoun, Willie", "619", "641432", "4.067", "0", "0", "0", "187", "4", "0.067", "FALSE"],
    ]


def _sheets(sheet_id, sheet_range, value_cutoff=None):
    if "Speedsters #3" in sheet_range:
        return _team_tab()
    if "Old #99" in sheet_range:
        return [
            ["", "", "", "", "", "", "MLS", "OPT", "STA", "2027", "BUYOUT"],
            ["1", "Gone, Player", "1", "222222", "P", "BAL", "1.000", "3", "", "$700,000", ""],
        ]
    if sheet_range.startswith("Service Time"):
        return _service_tab()
    return []


class RestoreRosterServiceTests(TestCase):
    def test_a_prospect_without_a_salary_is_on_the_service_repair_only(self):
        skipped = [row["name"] for row in parse_team_sheet(_team_tab())["players"]]
        included = [
            row["name"]
            for row in parse_team_sheet(_team_tab(), include_without_contract=True)["players"]
        ]
        self.assertNotIn("Nimmala, Arjun", skipped)
        self.assertIn("Nimmala, Arjun", included)
        self.assertIn("Carrigg, Cole", skipped)

    def test_team_tab_mls_and_opt_replace_the_bad_load(self):
        team = Team.objects.create(
            full_name="Speedsters",
            short_name="Speedsters",
            abbreviation="SPD",
            tab_id="Speedsters #3",
        )
        Team.objects.create(
            full_name="Old Club",
            short_name="Old",
            abbreviation="OLD",
            tab_id="Old #99",
            active=False,
        )
        carrigg = Player.objects.create(
            mlb_id="694249",
            name="Cole Carrigg",
            first_name="Cole",
            last_name="Carrigg",
            scoresheet_id="1703",
            team=team,
            mls_time="17.124",
            service_time="17.124",
            options=99,
            five_plus_service=True,
        )
        wells = Player.objects.create(
            mlb_id="669330",
            name="Tyler Wells",
            first_name="Tyler",
            last_name="Wells",
            team=team,
            mls_time="4.140",
            service_time="4.140",
            options=1,
        )
        suarez = Player.objects.create(
            mlb_id="544150",
            name="Albert Suarez",
            first_name="Albert",
            last_name="Suarez",
            team=team,
            mls_time="2.106",
            service_time="2.106",
            options=3,
        )
        repurchase = Player.objects.create(
            mlb_id="111111",
            name="Guy Repurchase",
            first_name="Guy",
            last_name="Repurchase",
            team=team,
            mls_time="",
            service_time="1.000",
            options=2,
            five_plus_service=True,
        )
        gone = Player.objects.create(
            mlb_id="222222",
            name="Player Gone",
            first_name="Player",
            last_name="Gone",
            mls_time="17.124",
            service_time="17.124",
            options=99,
        )
        nimmala = Player.objects.create(
            mlb_id="805796",
            name="Arjun Nimmala",
            first_name="Arjun",
            last_name="Nimmala",
            team=team,
            scoresheet_id="619",
            mls_time="4.067",
            service_time="4.067",
            mls_year="",
            options=3,
            sta="OR",
            status="or",
            five_plus_service=True,
            mlb_days=0,
            option_days=0,
            nonroster_days=187,
            sos_service_years=4,
            sos_service_days=67,
        )
        outright = Player.objects.create(
            mlb_id="805797",
            name="Kid Outright",
            first_name="Kid",
            last_name="Outright",
            team=team,
            mls_time="1.000",
            service_time="1.000",
            options=3,
            status="qo",
            sta="QO",
        )
        released = Player.objects.create(
            mlb_id="333333",
            name="Released Guy",
            first_name="Released",
            last_name="Guy",
            team=None,
            mls_time="9.000",
            service_time="9.000",
            options=99,
        )
        stayer = Player.objects.create(
            mlb_id="555555",
            name="Stays Put",
            first_name="Stays",
            last_name="Put",
            team=team,
            mls_time="6.111",
            service_time="6.111",
            options=2,
        )
        before = Player.objects.count()
        contract = Contract.objects.create(player=carrigg, team=team, total_years=1, total_amount=760000)

        out = StringIO()
        with patch(
            "npl.management.commands.restore_roster_service.utils.get_sheet",
            side_effect=_sheets,
        ) as get_sheet:
            call_command("restore_roster_service", stdout=out)

        ranges = [call.args[1] for call in get_sheet.call_args_list]
        self.assertIn("Speedsters #3!A:V", ranges)
        self.assertTrue(any(item.startswith("Service Time") for item in ranges))
        self.assertNotIn("Old #99!A:V", ranges)

        carrigg.refresh_from_db()
        self.assertEqual(carrigg.mls_time, "0.104")
        self.assertEqual(carrigg.service_time, Decimal("0.104"))
        self.assertEqual(carrigg.options, 3)
        self.assertFalse(carrigg.five_plus_service)
        self.assertIsNone(carrigg.mlb_days)

        wells.refresh_from_db()
        self.assertEqual(wells.mls_time, "5.135")
        self.assertEqual(wells.service_time, Decimal("5.135"))
        self.assertEqual(wells.options, 99)
        self.assertTrue(wells.five_plus_service)
        self.assertEqual(wells.mlb_days, 187)
        self.assertEqual(wells.sos_service_years, 3)
        self.assertEqual(wells.sos_service_days, 140)

        suarez.refresh_from_db()
        self.assertEqual(suarez.mls_time, "3.059")
        self.assertEqual(suarez.options, 0)

        repurchase.refresh_from_db()
        self.assertEqual(repurchase.service_time, Decimal("1.000"))
        self.assertEqual(repurchase.options, 2)
        self.assertTrue(repurchase.five_plus_service)

        gone.refresh_from_db()
        self.assertEqual(gone.mls_time, "17.124")
        self.assertEqual(gone.options, 99)

        nimmala.refresh_from_db()
        self.assertEqual(nimmala.mls_year, "2028")
        self.assertIsNone(nimmala.mls_time)
        self.assertIsNone(nimmala.service_time)
        self.assertFalse(nimmala.five_plus_service)
        self.assertIsNone(nimmala.options)
        self.assertEqual(nimmala.sta, "")
        self.assertEqual(nimmala.status, "")
        self.assertIsNone(nimmala.mlb_days)
        self.assertIsNone(nimmala.option_days)
        self.assertIsNone(nimmala.nonroster_days)
        self.assertIsNone(nimmala.sos_service_years)
        self.assertIsNone(nimmala.sos_service_days)
        self.assertFalse(nimmala.option_used)

        outright.refresh_from_db()
        self.assertEqual(outright.mls_year, "2029")
        self.assertIsNone(outright.mls_time)
        self.assertIsNone(outright.service_time)
        self.assertEqual(outright.options, 1)
        self.assertEqual(outright.sta, "OR")
        self.assertEqual(outright.status, "or")

        released.refresh_from_db()
        self.assertIsNone(released.team_id)
        self.assertEqual(released.mls_time, "9.000")
        self.assertEqual(released.options, 99)

        stayer.refresh_from_db()
        self.assertEqual(stayer.team_id, team.id)
        self.assertEqual(stayer.mls_time, "6.111")

        carrigg.refresh_from_db()
        self.assertEqual(carrigg.team_id, team.id)
        self.assertFalse(Player.objects.filter(mlb_id="444444").exists())
        self.assertEqual(Player.objects.count(), before)

        self.assertEqual(Contract.objects.get(pk=contract.pk).total_amount, 760000)
        self.assertIn("Restored 5 players", out.getvalue())
