"""Homepage league table: every club's counts and money by division."""

from datetime import date

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from npl.league_summary import league_table, thirty_man_rule
from npl.models import Division, League, Player, Season, Team
from npl.tests.books_helpers import seed_books


class ThirtyManRuleTests(SimpleTestCase):
    def season(self, phase):
        return Season(year=2027, phase=phase, opening_day=date(2027, 3, 25), end_of_season=date(2027, 9, 26))

    def test_offseason_has_no_active_roster_limit(self):
        self.assertIsNone(thirty_man_rule(self.season(Season.OFFSEASON), date(2026, 12, 29)))
        self.assertIsNone(thirty_man_rule(None, date(2026, 12, 29)))

    def test_regular_season_is_exactly_thirty_then_thirty_to_forty_in_september(self):
        season = self.season(Season.REGULAR)
        self.assertEqual(thirty_man_rule(season, date(2027, 5, 1)), (30, 30))
        self.assertEqual(thirty_man_rule(season, date(2027, 9, 2)), (30, 40))
        self.assertIsNone(thirty_man_rule(season, date(2027, 3, 20)))
        self.assertIsNone(thirty_man_rule(season, date(2027, 9, 30)))


class LeagueTableTests(TestCase):
    def setUp(self):
        al = League.objects.create(name="AL")
        nl = League.objects.create(name="NL")
        oil = Division.objects.create(name="Oil Can Division", league=al)
        train = Division.objects.create(name="Big Train Division", league=nl)
        self.valk = Team.objects.create(
            full_name="New York Valkyries", short_name="Valkyries", abbreviation="VALK",
            league=al, division=oil, cash=2_000_000, ifa=7_375_000,
        )
        self.dur = Team.objects.create(
            full_name="Durham Tobacconists", short_name="Tobacconists", abbreviation="DUR",
            league=nl, division=train, cash=-500_000, ifa=6_500_000,
        )
        seed_books(self.dur, 160_000_000, 27_000_000)
        seed_books(self.valk, 190_000_000, -3_000_000)
        Season.objects.create(year=2027, phase=Season.OFFSEASON, is_current=True)
        for n in range(41):
            Player.objects.create(mlb_id=f"9{n:03d}", name=f"Forty {n}", team=self.dur, roster_40man=True, roster_30man=n < 32)
        Player.objects.create(mlb_id="8000", name="Hurt", team=self.dur, roster_40man=True, roster_eosIL=True)
        for n in range(3):
            Player.objects.create(mlb_id=f"7{n:03d}", name=f"Farm {n}", team=self.valk)

    def test_national_league_first_with_site_figures_and_flags(self):
        table = league_table(today=date(2026, 12, 29))
        self.assertEqual([g["label"] for g in table["groups"]], ["NL Big Train Division", "AL Oil Can Division"])
        dur = table["groups"][0]["teams"][0]
        self.assertEqual(dur["cap_space"], 27_000_000)
        self.assertEqual(dur["reserve"]["value"], 41)  # end-of-season IL left out
        self.assertEqual(dur["forty"]["value"], 41)
        self.assertTrue(dur["forty"]["flag"])
        self.assertFalse(dur["reserve"]["flag"])
        # 32 active in the offseason is not a problem.
        self.assertEqual(dur["thirty"]["value"], 32)
        self.assertFalse(dur["thirty"]["flag"])
        valk = table["groups"][1]["teams"][0]
        self.assertEqual(valk["cap_space"], -3_000_000)
        self.assertFalse(valk["forty"]["flag"])

    def test_thirty_man_flags_in_season(self):
        Season.objects.filter(year=2027).update(
            phase=Season.REGULAR, opening_day=date(2027, 3, 25), end_of_season=date(2027, 9, 26)
        )
        table = league_table(today=date(2027, 5, 1))
        dur = table["groups"][0]["teams"][0]
        valk = table["groups"][1]["teams"][0]
        self.assertTrue(dur["thirty"]["flag"])
        self.assertEqual(dur["thirty"]["title"], "Over the active roster limit by 2")
        self.assertTrue(valk["thirty"]["flag"])
        self.assertEqual(valk["thirty"]["title"], "Under the active roster limit by 30")

    def test_homepage_shows_the_table_above_transactions(self):
        user = get_user_model().objects.create_user(email="table@example.com", password="secret")
        self.client.force_login(user)
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        self.assertIn("NL Big Train Division", html)
        self.assertIn('href="/teams/tobacconists/"', html)
        self.assertIn("$27,000,000", html)
        self.assertIn("−$3,000,000", html)
        self.assertIn('class="text-right over-limit" title="Over the 40-man limit by 1"', html)
        self.assertIn("The 30-man has no limit until Opening Day.", html)
        self.assertLess(html.index("Clubs</h2>"), html.index("Transactions</h2>"))
