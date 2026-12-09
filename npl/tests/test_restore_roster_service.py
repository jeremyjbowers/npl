"""The one-time repair puts MLS and Opt back to the team tab."""

from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from npl.models import Contract, Player, Team


def _team_tab():
    return [
        ["", "", "", "", "", "", "MLS", "OPT", "STA", "2027", "BUYOUT"],
        ["1", "Carrigg, Cole", "1703", "694249", "OF", "COL", "0.104", "3", "", "$760,000", ""],
        ["1", "Wells, Tyler", "128", "669330", "P", "BAL", "5.135", "99", "", "$780,000", ""],
        ["1", "Suarez, Albert", "4026", "544150", "P", "BAL", "3.059", "0", "", "$760,000", ""],
        ["1", "Repurchase, Guy", "9", "111111", "OF", "COL", "", "", "", "$700,000", ""],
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
            mls_time="4.140",
            service_time="4.140",
            options=1,
        )
        suarez = Player.objects.create(
            mlb_id="544150",
            name="Albert Suarez",
            first_name="Albert",
            last_name="Suarez",
            mls_time="2.106",
            service_time="2.106",
            options=3,
        )
        repurchase = Player.objects.create(
            mlb_id="111111",
            name="Guy Repurchase",
            first_name="Guy",
            last_name="Repurchase",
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
        self.assertEqual(Contract.objects.get(pk=contract.pk).total_amount, 760000)
        self.assertIn("Restored 3 players", out.getvalue())
