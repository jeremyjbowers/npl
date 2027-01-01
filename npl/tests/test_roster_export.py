"""All 24 rosters download as one CSV in Lukas's column order."""

import csv
import io

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from npl import models, roster_export

User = get_user_model()

EXPECTED_HEADER = [
    "fName", "lName", "ssid", "mlbid", "npl_team", "pos", "mlb_team", "service", "opt", "sta",
    "2026", "2027", "2028", "2029", "2030", "2031", "2032", "2033", "BO", "roster_status",
]


class RosterExportTests(TestCase):
    def setUp(self):
        models.LeagueSettings.objects.update_or_create(pk=1, defaults={"league_year": 2027})
        self.durham = models.Team.objects.create(
            full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR",
            tab_id="Tobacconists #15", active=True,
        )
        self.cheddar = models.Team.objects.create(
            full_name="Cheesequake Cheddar", short_name="Cheddar", abbreviation="CHED",
            tab_id="Cheddar #1", active=True,
        )
        self.starter = models.Player.objects.create(
            mlb_id="605397", name="Joe Musgrove", first_name="Joe", last_name="Musgrove",
            scoresheet_id="1234", team=self.durham, is_owned=True, position="P",
            mlb_org="SD", mls_time="9.138", options=0, status="qo", roster_40man=True,
        )
        contract = models.Contract.objects.create(
            player=self.starter, team=self.durham, buyout_amount=2687600
        )
        models.ContractYear.objects.create(contract=contract, year=2026, amount=16500000)
        models.ContractYear.objects.create(contract=contract, year=2027, amount=15850000)
        models.ContractYear.objects.create(
            contract=contract, year=2031, amount=17917000, salary_class="club_option"
        )
        models.ContractYear.objects.create(
            contract=contract, year=2032, amount=18000000, salary_class="club_option", declined=True
        )
        self.prospect = models.Player.objects.create(
            mlb_id="700001", name="Caden Bodine", first_name="Caden", last_name="Bodine",
            team=self.durham, is_owned=True, position="C", mls_year="2025", roster_singleA=True,
        )
        self.cheddar_player = models.Player.objects.create(
            mlb_id="700002", name="Cheese Guy", first_name="Cheese", last_name="Guy",
            team=self.cheddar, is_owned=True, position="SS", roster_40man=True,
            roster_tripleA_option=True,
        )
        models.Player.objects.create(mlb_id="700003", name="Free Agent", is_owned=False)

    def test_header_and_rows(self):
        table = roster_export.rows()
        self.assertEqual(table[0], EXPECTED_HEADER)
        body = table[1:]
        self.assertEqual([row[3] for row in body], ["700002", "605397", "700001"])
        cheddar, starter, prospect = body
        self.assertEqual(cheddar[4], 1)
        self.assertEqual(cheddar[-1], "On Option")
        self.assertEqual(
            starter,
            [
                "Joe", "Musgrove", "1234", "605397", 15, "P", "SD", "9.138", 0, "QO",
                16500000, 15850000, "", "", "", 17917000, "", "",
                2687600, "Active Roster",
            ],
        )
        self.assertEqual(prospect[7], "2025")
        self.assertEqual(prospect[10:18], [""] * 8)
        self.assertEqual(prospect[-1], "Single-A")

    def test_download_needs_sign_in(self):
        client = Client()
        response = client.get("/rosters.csv")
        self.assertEqual(response.status_code, 302)

        client.force_login(User.objects.create_user(email="owner@example.com", password="x"))
        response = client.get("/rosters.csv")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn('filename="npl-rosters-2027.csv"', response["Content-Disposition"])
        parsed = list(csv.reader(io.StringIO(response.content.decode())))
        self.assertEqual(parsed[0], EXPECTED_HEADER)
        self.assertEqual(len(parsed), 4)
        self.assertEqual(parsed[2][:2], ["Joe", "Musgrove"])

    def test_links_show_for_signed_in_users(self):
        client = Client()
        client.force_login(User.objects.create_user(email="reader@example.com", password="x"))
        page = client.get("/teams/tobacconists/").content.decode()
        self.assertIn('href="/rosters.csv"', page)

    def test_one_club_download(self):
        client = Client()
        self.assertEqual(client.get("/teams/tobacconists/roster.csv").status_code, 302)
        client.force_login(User.objects.create_user(email="one@example.com", password="x"))
        response = client.get("/teams/tobacconists/roster.csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn('filename="npl-roster-tobacconists-2027.csv"', response["Content-Disposition"])
        parsed = list(csv.reader(io.StringIO(response.content.decode())))
        self.assertEqual(parsed[0], EXPECTED_HEADER)
        self.assertEqual([row[3] for row in parsed[1:]], ["605397", "700001"])
        page = client.get("/teams/tobacconists/").content.decode()
        self.assertIn('href="/teams/tobacconists/roster.csv"', page)
        self.assertEqual(client.get("/teams/nobody/roster.csv").status_code, 404)
