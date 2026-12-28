"""The qualifying offer salary is one database row per season, like the cap."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.mcp_app.services import get_season_context
from npl.models import LeagueSettings, Owner, Player, QualifyingOfferAmount, Season, Team
from npl.transactions.service import TransactionError, create_proposal

User = get_user_model()


class QualifyingOfferAmountTests(TestCase):
    def test_amount_for_reads_the_row_for_that_season(self):
        QualifyingOfferAmount.objects.create(season=2027, amount=21_050_000)
        self.assertEqual(QualifyingOfferAmount.amount_for(2027), 21_050_000)
        self.assertEqual(QualifyingOfferAmount.amount_for("2027"), 21_050_000)

    def test_years_without_a_row_are_missing(self):
        self.assertIsNone(QualifyingOfferAmount.amount_for(2027))
        self.assertIsNone(QualifyingOfferAmount.amount_for(None))
        self.assertIsNone(QualifyingOfferAmount.amount_for(""))
        self.assertIsNone(QualifyingOfferAmount.amount_for("nope"))

    def test_season_context_uses_the_row_for_the_league_year(self):
        QualifyingOfferAmount.objects.create(season=2027, amount=21_050_000)
        Season.objects.create(year=2027, is_current=True, qo_salary=1)
        self.assertEqual(get_season_context()["qo_salary"], 21_050_000)

    def test_season_context_falls_back_to_the_season_copy(self):
        Season.objects.create(year=2027, is_current=True, qo_salary=123)
        self.assertEqual(get_season_context()["qo_salary"], 123)

    def test_season_context_says_none_when_nothing_is_set(self):
        self.assertIsNone(get_season_context()["qo_salary"])


class QualifyingOfferFilingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="qo@example.com", password="secret")
        owner = Owner.objects.create(name="Offerer", user=self.user)
        self.team = Team.objects.create(full_name="Chicago Orphans", short_name="Orphans", abbreviation="ORP")
        self.team.owners.add(owner)
        self.player = Player.objects.create(
            mlb_id="645261",
            name="Rostered Player",
            first_name="Rostered",
            last_name="Player",
            team=self.team,
            roster_40man=True,
        )
        Season.objects.create(year=2027, phase=Season.OFFSEASON, is_current=True)
        league = LeagueSettings.load()
        league.league_year = 2027
        league.option_decisions_open = True
        league.save()

    def _file(self, terms=None):
        return create_proposal(
            user=self.user,
            team=self.team,
            code="qualifying_offer",
            contract_terms=terms,
            assets=[{"asset_type": "player", "player": self.player}],
        )

    def test_without_an_amount_the_offer_is_refused_and_says_why(self):
        with self.assertRaises(TransactionError) as refused:
            self._file({"years": 1, "total": 1_000_000})
        self.assertIn("No qualifying offer amount is set for 2027", str(refused.exception))

    def test_the_offer_is_one_year_at_the_league_figure(self):
        QualifyingOfferAmount.objects.create(season=2027, amount=21_050_000)
        proposal = self._file({"years": 3, "total": 1_000_000})
        self.assertEqual(proposal.contract_terms["years"], 1)
        self.assertEqual(proposal.contract_terms["start_year"], 2027)
        self.assertEqual(proposal.contract_terms["total"], 21_050_000)

    def test_the_offer_needs_no_terms_from_the_club(self):
        QualifyingOfferAmount.objects.create(season=2027, amount=21_050_000)
        proposal = self._file()
        self.assertEqual(proposal.contract_terms["total"], 21_050_000)

    def test_another_years_amount_does_not_count(self):
        QualifyingOfferAmount.objects.create(season=2026, amount=20_000_000)
        with self.assertRaises(TransactionError):
            self._file()
