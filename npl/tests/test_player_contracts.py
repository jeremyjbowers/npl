"""Player pages show the player's NPL contracts."""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from npl import models
from npl.player_contracts import contracts_for_player

User = get_user_model()


@override_settings(LEAGUE_YEAR=2027)
class PlayerContractTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(email="viewer@example.com", password="secret")
        self.client.force_login(self.user)
        self.durham = models.Team.objects.create(
            full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR"
        )
        self.other = models.Team.objects.create(
            full_name="Chicago Kodiaks", short_name="Kodiaks", abbreviation="KOD"
        )
        self.player = models.Player.objects.create(
            mlb_id="553993", name="Carlos Correa", team=self.durham, position="SS"
        )
        deal = models.Contract.objects.create(
            player=self.player, team=self.durham, notes="Offseason FA (2025)",
            buyout_amount=1_000_000, buyout="If the 2031 option is declined",
        )
        for year, amount, klass in (
            (2026, 18_000_000, "guaranteed"),
            (2027, 19_300_900, "guaranteed"),
            (2028, 17_370_800, "guaranteed"),
            (2029, 28_295_700, "club_option"),
        ):
            models.ContractYear.objects.create(contract=deal, year=year, amount=amount, salary_class=klass)
        old = models.Contract.objects.create(player=self.player, team=self.other)
        models.ContractYear.objects.create(contract=old, year=2024, amount=5_000_000)
        self.free = models.Player.objects.create(mlb_id="1", name="No Deal")

    def test_current_club_first_with_remaining_total(self):
        contracts = contracts_for_player(self.player, 2027)
        self.assertEqual([c["team"] for c in contracts], [self.durham, self.other])
        current = contracts[0]
        self.assertTrue(current["current"])
        self.assertEqual(current["remaining_years"], 2)
        self.assertEqual(current["remaining_total"], 19_300_900 + 17_370_800)
        self.assertEqual(current["option_years"], 1)
        self.assertTrue(current["years"][0]["past"])
        self.assertEqual(current["years"][3]["cell_class"], "salary-club_option")

    def test_non_guaranteed_marked_only_on_current_league_year(self):
        year = models.ContractYear.objects.get(year=2027, contract__team=self.durham)
        year.salary_class = "arbitration"
        year.save()
        contracts = contracts_for_player(self.player, 2027, marked_year=2027)
        row = contracts[0]["years"][1]
        self.assertEqual(row["cell_class"], "salary-non_guaranteed")
        self.assertEqual(row["tag"][0], "NG")

    def test_player_page_shows_contract(self):
        response = self.client.get("/players/553993/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "NPL contracts")
        self.assertContains(response, "$19,300,900")
        self.assertContains(response, "Offseason FA (2025)")
        self.assertContains(response, "$1,000,000")
        self.assertContains(response, "$36,671,700 over 2 years from 2027, plus 1 option year.")
        self.assertContains(response, "Earlier contract")

    def test_player_without_contract_has_no_section(self):
        response = self.client.get("/players/1/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "NPL contract")
