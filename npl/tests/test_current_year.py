"""The current salary column is the league year. 2027 follows 2026."""

import re
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase

from npl import models
from npl.books import apply_finances
from npl.management.commands.reload_sheets import Command
from npl.sheetload import current_summary


class CurrentYearColumnTests(SimpleTestCase):
    def test_the_current_year_column_is_2027(self):
        self.assertEqual(settings.LEAGUE_YEAR, 2027)

    def test_roster_headers_start_at_the_current_year(self):
        html = render_to_string(
            "includes/player_columns.html",
            {"team": object(), "user": AnonymousUser()},
        )
        headers = [int(year) for year in re.findall(r"<th[^>]*>(20\d\d)</th>", html)]
        self.assertEqual(headers, list(range(2027, 2035)))
        self.assertEqual(headers[0], settings.LEAGUE_YEAR)

    def test_summary_for_the_league_year_is_the_current_row(self):
        parsed = {
            "summary": [
                {"year": 2026, "payroll": 100},
                {"year": 2027, "payroll": 200},
            ]
        }
        self.assertEqual(current_summary(parsed, settings.LEAGUE_YEAR)["payroll"], 200)

    def test_reload_sheets_reads_the_team_tabs(self):
        with patch("npl.management.commands.reload_sheets.call_command") as mocked:
            Command().handle()
        self.assertEqual(
            [call.args[0] for call in mocked.call_args_list],
            [
                "load_mlb_rosters",
                "initial_load_teams",
                "initial_load_npl_roster_sheet",
                "initial_load_contracts",
                "initial_load_transactions",
            ],
        )


class CurrentYearBooksTests(TestCase):
    def test_contract_window_and_books_use_2027(self):
        team = models.Team.objects.create(full_name="Year Club", short_name="Year", abbreviation="YRC")
        player = models.Player.objects.create(mlb_id="2700001", name="Year Player", team=team)
        contract = models.Contract.objects.create(player=player, team=team, total_years=2, total_amount=30)
        models.ContractYear.objects.create(contract=contract, year=2026, amount=10)
        models.ContractYear.objects.create(contract=contract, year=2027, amount=20)
        window = contract.years()
        self.assertEqual(len(window), 8)
        self.assertEqual(window[0].amount, 20)
        self.assertEqual(window[0].year, 2027)
        self.assertEqual(window[-1]["amount"], "-")

        apply_finances(
            team,
            {
                "summary": [
                    {"year": 2026, "payroll": 100, "cap_space": 1, "cash": 2, "luxury": 3},
                    {"year": 2027, "payroll": 200, "cap_space": 4, "cash": 5, "luxury": 6},
                ],
                "players": [
                    {"years": [{"year": 2026, "amount": 10}, {"year": 2027, "amount": 20}]}
                ],
                "lines": [],
                "projections": {},
            },
        )
        team.refresh_from_db()
        self.assertEqual(team.mlb_payroll, 200)
        self.assertEqual(team.contract_salary, 20)
        self.assertEqual(team.cap_space, 4)
