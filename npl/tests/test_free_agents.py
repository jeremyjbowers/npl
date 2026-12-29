"""The Free Agents page reads the 2027 Free Agents tab and renders its pools."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from npl.free_agents import (
    clear_free_agent_cache,
    link_free_agent_sheet,
    load_free_agent_sheet,
    parse_free_agent_sheet,
)
from npl.models import Player, Team

User = get_user_model()

# Rows copied from the Free Agents tab (gid 534746962), not invented.
SHEET_ROWS = [
    ["NPL FREE AGENTS", "", "", "", "", "", "", "", ""],
    ["", "", "", "", "", "", "", "", ""],
    ["2027 MLB FA", "", "", "", "", "", "", "", "", "", "", "", "", "Received 2026 QO"],
    ["(players who entered FA in 2027 or who have been part of an in-season auction)", "", "", "", "", "", "", "", ""],
    ["Player", "SS#", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", "Former Team"],
    ["Benson, Will", "1657", "666181", "OF", " CIN ", "3.154", "0", "", "Bears"],
    ["Bummer, Aaron", "1088", "607481", "LHP", " ATL ", "8.050", "99", "", "Bears"],
    ["Realmuto, J.T.", "1387", "592663", "C", " PHI ", "11.044", "99", "QO", "Calling"],
    ["Heaney, Andrew", "-", "571760", "LHP", " FA ", "9.090", "99", "", "Bosses"],
    ["", "", "", "", "", "", "", "", ""],
    ["2027 MiLB FA", "", "", "", "", "", "", "", ""],
    ["(players w/ no MLB service time who entered FA in 2027)", "", "", "", "", "", "", "", ""],
    ["Player", "SS#", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", "NPL Club"],
    ["", "", "", "", "", "", "", "", ""],
    ["2026 MLB FA", "", "", "", "", "", "", "", ""],
    ["(players w/ MLB service time who entered FA in 2025 or who were part of an in-season auction in 2026)", "", "", "", "", "", "", "", ""],
    ["Player", "SS#", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", ""],
    ["Alexander, CJ", "4165", "680769", "3B", " HOU ", "0.014", "0", "", ""],
    ["Alfonzo, Eliezer", "-", "672613", "C", " LAD ", "0.000", "3", "", ""],
    ["2026 MiLB FA", "", "", "", "", "", "", "", ""],
    ["(players w/ no MLB service time who entered FA in 2026)", "", "", "", "", "", "", "", ""],
    ["Player", "SS#", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", ""],
    ["Ahuna, Maui", "-", "694757", "SS", " SF ", "2027.000", "-", "", ""],
    ["PREVIOUS MLB FA", "", "", "", "", "", "", "", ""],
    ["(players in free agency prior to 2026 w/ no auction activity)", "", "", "", "", "", "", "", ""],
    ["Player", "SS#", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", ""],
    ["Aardsma, David", "-", "1535", "RHP", " ATL ", "7.030", "99", "", ""],
    ["PREVIOUS MiLB FA", "", "", "", "", "", "", "", ""],
    ["(players in free agency prior to 2026 w/ no MLB service time at the time of release)", "", "", "", "", "", "", "", ""],
    ["Player", "SS#", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", ""],
    ["Abreu, Osvaldo", "-", "673576", "SS", " WAS ", "2019", "-", "", ""],
]


def _names(section):
    return [player["cells"][0]["text"] for player in section["players"]]


class ParseFreeAgentSheetTests(SimpleTestCase):
    def test_pools_follow_the_sheet_and_keep_its_players(self):
        sheet = parse_free_agent_sheet(SHEET_ROWS)

        self.assertEqual(sheet["year"], 2027)
        self.assertEqual(sheet["sheet_title"], "NPL FREE AGENTS")
        self.assertEqual(
            [section["title"] for section in sheet["sections"]],
            [
                "2027 MLB FA",
                "2027 MiLB FA",
                "2026 MLB FA",
                "2026 MiLB FA",
                "PREVIOUS MLB FA",
                "PREVIOUS MiLB FA",
            ],
        )
        mlb = sheet["sections"][0]
        self.assertEqual(
            mlb["note"],
            "(players who entered FA in 2027 or who have been part of an in-season auction)",
        )
        self.assertEqual(
            [column["label"] for column in mlb["columns"]],
            ["Player", "MLB#", "POS", "MLB", "MLS", "OPT", "STA", "Former Team"],
        )
        self.assertNotIn("SS#", [column["label"] for column in mlb["columns"]])
        self.assertEqual(
            _names(mlb),
            ["Benson, Will", "Bummer, Aaron", "Realmuto, J.T.", "Heaney, Andrew"],
        )
        benson = mlb["players"][0]
        self.assertEqual(benson["mlb_id"], "666181")
        self.assertEqual([cell["text"] for cell in benson["cells"]], [
            "Benson, Will", "666181", "OF", "CIN", "3.154", "0", "", "Bears",
        ])
        realmuto = mlb["players"][2]
        self.assertEqual(realmuto["cells"][6]["text"], "QO")
        self.assertTrue(mlb["players"][1]["cells"][5]["red"])
        self.assertFalse(benson["cells"][5]["red"])
        self.assertEqual(mlb["players"][3]["cells"][1]["text"], "571760")
        self.assertEqual(sheet["sections"][1]["players"], [])
        self.assertEqual(sheet["sections"][1]["columns"][-1]["label"], "NPL Club")
        self.assertNotIn("Former Team", [column["label"] for column in sheet["sections"][2]["columns"]])
        self.assertEqual(_names(sheet["sections"][2]), ["Alexander, CJ", "Alfonzo, Eliezer"])
        self.assertEqual(sheet["sections"][3]["players"][0]["cells"][4]["text"], "2027.000")
        self.assertEqual(_names(sheet["sections"][4]), ["Aardsma, David"])
        self.assertEqual(_names(sheet["sections"][5]), ["Abreu, Osvaldo"])
        flat = " ".join(name for section in sheet["sections"] for name in _names(section))
        self.assertNotIn("Invented Player", flat)
        self.assertNotIn("Received 2026 QO", flat)


class LoadFreeAgentSheetTests(SimpleTestCase):
    def tearDown(self):
        clear_free_agent_cache()

    @patch("npl.free_agents._fetch_public_csv")
    @patch("npl.free_agents.utils.get_sheet", return_value=SHEET_ROWS)
    def test_the_sheets_api_is_the_source(self, get_sheet, public):
        clear_free_agent_cache()

        sheet = load_free_agent_sheet()

        get_sheet.assert_called_once()
        self.assertEqual(get_sheet.call_args.args[1], "Free Agents!A:N")
        public.assert_not_called()
        self.assertEqual(_names(sheet["sections"][0])[0], "Benson, Will")
        self.assertIsNone(sheet["error"])

    @patch("npl.free_agents._fetch_public_csv", return_value=SHEET_ROWS)
    @patch("npl.free_agents.utils.get_sheet", side_effect=FileNotFoundError("credentials.json"))
    def test_public_csv_covers_a_missing_credential(self, get_sheet, public):
        clear_free_agent_cache()

        sheet = load_free_agent_sheet()

        get_sheet.assert_called_once()
        public.assert_called_once()
        self.assertEqual(_names(sheet["sections"][0])[0], "Benson, Will")
        self.assertIsNone(sheet["error"])

    @patch("npl.free_agents._fetch_public_csv", side_effect=OSError("offline"))
    @patch("npl.free_agents.utils.get_sheet", side_effect=OSError("offline"))
    def test_a_failed_read_is_an_empty_page_with_an_error(self, get_sheet, public):
        clear_free_agent_cache()

        sheet = load_free_agent_sheet()

        self.assertEqual(sheet["sections"], [])
        self.assertEqual(sheet["error"], "The free-agent sheet could not be loaded.")


class FreeAgentPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="fa@example.com", password="secret")
        self.client.force_login(self.user)
        Team.objects.create(full_name="The Bears", short_name="Bears", abbreviation="BRS")
        Player.objects.create(
            mlb_id="666181",
            name="Will Benson",
            first_name="Will",
            last_name="Benson",
            position="OF",
        )

    def test_anonymous_visitors_are_sent_to_login(self):
        self.client.logout()
        response = self.client.get("/free-agents/")
        self.assertRedirects(
            response,
            "/accounts/login/?next=/free-agents/",
            fetch_redirect_response=False,
        )

    @patch("npl.views.free_agents.load_free_agent_sheet", return_value=parse_free_agent_sheet(SHEET_ROWS))
    def test_the_page_lists_the_sheet_pools(self, _load):
        response = self.client.get("/free-agents/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1 class=\"text-2xl font-bold\">Free Agents</h1>", html=False)
        self.assertContains(response, "scroll-margin-top: 8rem")
        self.assertContains(response, "2027.")
        self.assertContains(response, "2027 MLB FA (4)")
        self.assertContains(response, "Benson, Will")
        self.assertContains(response, "CIN")
        self.assertContains(response, "3.154")
        self.assertNotContains(response, "SS#")
        self.assertNotContains(response, ">1657<")
        self.assertContains(response, 'href="/players/666181/"')
        self.assertContains(response, 'href="/teams/bears/"')
        self.assertContains(response, "Bears")
        self.assertContains(response, "QO")
        self.assertContains(response, "2027 MiLB FA (0)")
        self.assertContains(response, "No players are listed.")
        self.assertContains(response, "Alexander, CJ")
        self.assertContains(response, "Ahuna, Maui")
        self.assertContains(response, "2027.000")
        self.assertContains(response, "Aardsma, David")
        self.assertContains(response, "Abreu, Osvaldo")
        self.assertContains(response, 'href="/free-agents/" class="underline">Free Agents</a>')
        self.assertContains(response, 'href="/free-agents/" class="block underline">Free Agents</a>')
        self.assertNotContains(response, "Invented Player")
        self.assertNotContains(response, "Received 2026 QO")

    @patch(
        "npl.views.free_agents.load_free_agent_sheet",
        return_value={
            "year": 2027,
            "sheet_title": "NPL FREE AGENTS",
            "sections": [],
            "error": "The free-agent sheet could not be loaded.",
        },
    )
    def test_a_failed_sheet_read_is_shown(self, _load):
        response = self.client.get("/free-agents/")
        self.assertContains(response, "Free Agents")
        self.assertContains(response, "The free-agent sheet could not be loaded.")

    def test_links_use_players_and_clubs_that_exist(self):
        sheet = parse_free_agent_sheet(SHEET_ROWS)
        link_free_agent_sheet(sheet["sections"], Team.objects.all())
        players = sheet["sections"][0]["players"]
        benson, bummer, realmuto = players[0], players[1], players[2]
        self.assertEqual(benson["cells"][0]["href"], "/players/666181/")
        self.assertEqual(benson["cells"][-1]["href"], "/teams/bears/")
        self.assertEqual(bummer["cells"][0]["href"], "")
        self.assertEqual(bummer["cells"][-1]["href"], "/teams/bears/")
        self.assertEqual(realmuto["cells"][-1]["href"], "")
