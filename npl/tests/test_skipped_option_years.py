"""Option years a blank first cell kept out of the contract load."""

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from npl.books import add_missing_option_years
from npl.models import Contract, ContractYear, Player, Team
from npl.sheetload import CLUB_OPTION, Cell, VESTING_OPTION


def _parsed():
    return {
        "players": [
            {
                "name": "Paddack, Chris",
                "mlb_id": "663978",
                "marker": "",
                "years": [
                    {"year": 2026, "amount": 961_300, "salary_class": "guaranteed"},
                    {"year": 2027, "amount": 1_201_600, "salary_class": CLUB_OPTION},
                ],
            },
            {
                "name": "Vesting, Arm",
                "mlb_id": "700001",
                "marker": "",
                "years": [
                    {"year": 2028, "amount": 4_000_000, "salary_class": VESTING_OPTION},
                ],
            },
            {
                "name": "Roster, Guy",
                "mlb_id": "700002",
                "marker": "1",
                "years": [
                    {"year": 2027, "amount": 8_000_000, "salary_class": CLUB_OPTION},
                ],
            },
            {
                "name": "Missing, Player",
                "mlb_id": "700003",
                "marker": "",
                "years": [
                    {"year": 2027, "amount": 2_000_000, "salary_class": CLUB_OPTION},
                ],
            },
        ]
    }


class SkippedOptionYearTests(TestCase):
    def setUp(self):
        self.bosses = Team.objects.create(
            full_name="Asbury Park Bosses",
            short_name="Bosses",
            abbreviation="BOS",
            tab_id="Bosses #23",
        )
        self.other = Team.objects.create(full_name="Other Club", short_name="Other", abbreviation="OTH")
        self.paddack = Player.objects.create(
            mlb_id="663978",
            name="Chris Paddack",
            first_name="Chris",
            last_name="Paddack",
            team=self.bosses,
            roster_foreign=True,
            roster_40man=False,
            options=99,
        )
        self.vesting = Player.objects.create(
            mlb_id="700001",
            name="Vesting Arm",
            first_name="Vesting",
            last_name="Arm",
            team=None,
            roster_foreign=True,
        )
        self.rostered = Player.objects.create(
            mlb_id="700002",
            name="Roster Guy",
            first_name="Roster",
            last_name="Guy",
            team=self.bosses,
            roster_40man=True,
        )

    def test_only_a_missing_blank_cell_option_year_is_written(self):
        declined = Player.objects.create(
            mlb_id="700004",
            name="Already Declined",
            first_name="Already",
            last_name="Declined",
            team=self.other,
            roster_40man=True,
        )
        kept = Contract.objects.create(player=declined, team=self.other, total_years=1, total_amount=3_000_000)
        marked = ContractYear.objects.create(
            contract=kept, year=2027, amount=3_000_000, salary_class=CLUB_OPTION, declined=True
        )
        vesting_deal = Contract.objects.create(player=self.vesting, team=self.bosses)
        ContractYear.objects.create(
            contract=vesting_deal, year=2026, amount=500_000, salary_class="guaranteed"
        )
        parsed = _parsed()
        parsed["players"].append(
            {
                "name": "Already, Declined",
                "mlb_id": "700004",
                "marker": "",
                "years": [{"year": 2027, "amount": 9_000_000, "salary_class": CLUB_OPTION}],
            }
        )

        added, skipped = add_missing_option_years(self.bosses, parsed)
        self.assertEqual([(year.contract.player_id, year.year) for year in added], [("663978", 2027), ("700001", 2028)])
        self.assertEqual(skipped, ["Missing, Player"])

        self.paddack.refresh_from_db()
        self.vesting.refresh_from_db()
        declined.refresh_from_db()
        self.rostered.refresh_from_db()
        self.assertEqual(self.paddack.team_id, self.bosses.id)
        self.assertFalse(self.paddack.roster_40man)
        self.assertEqual(self.paddack.options, 99)
        self.assertIsNone(self.vesting.team_id)
        self.assertEqual(declined.team_id, self.other.id)
        self.assertEqual(self.rostered.team_id, self.bosses.id)

        paddack_years = list(ContractYear.objects.filter(contract__player=self.paddack).order_by("year"))
        self.assertEqual([(year.year, year.salary_class, year.amount, year.declined) for year in paddack_years], [
            (2027, CLUB_OPTION, 1_201_600, False),
        ])
        self.assertEqual(paddack_years[0].contract.team_id, self.bosses.id)
        vesting_years = ContractYear.objects.filter(contract=vesting_deal).order_by("year")
        self.assertEqual(
            [(year.year, year.salary_class) for year in vesting_years],
            [(2026, "guaranteed"), (2028, VESTING_OPTION)],
        )
        self.assertEqual(Contract.objects.filter(player=self.vesting).count(), 1)
        self.assertFalse(ContractYear.objects.filter(contract__player=self.rostered).exists())

        marked.refresh_from_db()
        self.assertTrue(marked.declined)
        self.assertEqual(marked.amount, 3_000_000)
        self.assertEqual(ContractYear.objects.filter(contract__player=declined, year=2027).count(), 1)

        again, skipped_again = add_missing_option_years(self.bosses, parsed)
        self.assertEqual(again, [])
        self.assertEqual(skipped_again, ["Missing, Player"])
        self.assertEqual(ContractYear.objects.filter(contract__player=self.paddack).count(), 1)

    def test_the_command_reads_the_sheet_and_does_not_assign_a_club(self):
        self.paddack.team = None
        self.paddack.save(update_fields=["team"])

        def cell(value, bg=None):
            return Cell(value, bg=bg)

        def row(width=20):
            return [cell("") for _ in range(width)]

        header = row()
        header[9] = cell("2026")
        header[10] = cell("2027")
        header[17] = cell("BUYOUT")
        paddack = row()
        paddack[1] = cell("Paddack, Chris")
        paddack[3] = cell("663978")
        paddack[9] = cell("$961,300")
        paddack[10] = cell("$1,201,600", bg=(255, 255, 0))
        grid = [header, paddack]

        with patch(
            "npl.management.commands.add_skipped_option_years.utils.get_sheet_grid",
            return_value=grid,
        ) as fetched:
            output = StringIO()
            call_command("add_skipped_option_years", stdout=output)

        fetched.assert_called_once()
        self.paddack.refresh_from_db()
        self.assertIsNone(self.paddack.team_id)
        year = ContractYear.objects.get(contract__player=self.paddack)
        self.assertEqual(year.year, 2027)
        self.assertEqual(year.salary_class, CLUB_OPTION)
        self.assertEqual(year.amount, 1_201_600)
        self.assertFalse(year.declined)
        self.assertEqual(year.contract.team_id, self.bosses.id)
        self.assertIn("Chris Paddack — 2027 club option $1,201,600", output.getvalue())
        self.assertFalse(ContractYear.objects.filter(contract__player=self.paddack, year=2026).exists())
