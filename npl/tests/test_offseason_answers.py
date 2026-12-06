"""Lukas's answers on opening money and the five-year outright rule."""

from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from npl.books import apply_player_row
from npl.models import Owner, Player, Season, SimTeamSeason, Team, TeamSeason
from npl.transactions.service import TransactionError, create_proposal

User = get_user_model()


def _club(abbreviation):
    return Team.objects.create(
        full_name=f"{abbreviation} Club",
        short_name=abbreviation,
        abbreviation=abbreviation,
    )


class OpeningMoneyTests(TestCase):
    def setUp(self):
        self.prior = Season.objects.create(year=2026)
        self.funded = Season.objects.create(year=2027)
        self.teams = []
        # Seven worst, two tied on the cut, eight at .500, seven best.
        records = [(50, 112)] * 7 + [(70, 92), (70, 92)] + [(81, 81)] * 8 + [(100, 62)] * 7
        abbreviations = [f"W{index:02d}" for index in range(7)]
        abbreviations += ["AAA", "ZZZ"]
        abbreviations += [f"M{index:02d}" for index in range(8)]
        abbreviations += [f"B{index:02d}" for index in range(7)]
        for abbreviation, (wins, losses) in zip(abbreviations, records):
            team = _club(abbreviation)
            self.teams.append(team)
            SimTeamSeason.objects.create(
                team=team, season=self.prior, wins=wins, losses=losses
            )
        worst = self.teams[0]
        TeamSeason.objects.create(team=worst, season=self.prior, won_world_series=True)
        inactive = _club("OLD")
        inactive.active = False
        inactive.save(update_fields=["active"])
        SimTeamSeason.objects.create(team=inactive, season=self.prior, wins=0, losses=162)

    def test_tiers_follow_straight_record_not_the_title(self):
        call_command("assign_cash_and_ifa", year=2027, stdout=StringIO())
        by_abbr = {team.abbreviation: team for team in Team.objects.filter(active=True)}
        for team in self.teams[:8]:
            team.refresh_from_db()
        self.assertEqual(by_abbr["W00"].cash, 5_750_000)
        self.assertEqual(by_abbr["W00"].ifa, 5_750_000)
        self.assertEqual(by_abbr["AAA"].cash, 5_750_000)
        self.assertEqual(by_abbr["ZZZ"].cash, 5_250_000)
        self.assertEqual(by_abbr["M00"].cash, 5_250_000)
        self.assertEqual(by_abbr["B00"].cash, 4_750_000)
        self.assertEqual(by_abbr["B00"].ifa, 4_750_000)
        funded = TeamSeason.objects.get(team=by_abbr["W00"], season=self.funded)
        self.assertEqual(funded.cash, 5_750_000)
        self.assertEqual(funded.ifa, 5_750_000)
        self.assertFalse(Team.objects.get(abbreviation="OLD").cash)

    def test_a_short_standings_list_changes_nothing(self):
        SimTeamSeason.objects.filter(team__abbreviation="B00").delete()
        with self.assertRaises(CommandError):
            call_command("assign_cash_and_ifa", year=2027, stdout=StringIO())
        self.assertFalse(Team.objects.filter(cash__isnull=False).exists())


class FiveYearOutrightTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="five@example.com", password="secret")
        self.owner = Owner.objects.create(name="Five", user=self.user)
        self.team = _club("FIV")
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="500000",
            name="Veteran Hitter",
            first_name="Veteran",
            last_name="Hitter",
            team=self.team,
            roster_40man=True,
        )

    def _outright(self):
        return create_proposal(
            user=self.user,
            team=self.team,
            code="waiver_request_outright",
            assets=[{"asset_type": "player", "player": self.player}],
            waiver_type="outright",
        )

    def test_five_years_refuses_the_outright_and_sets_the_flag(self):
        self.player.service_time = Decimal("5.000")
        self.player.save(update_fields=["service_time"])
        with self.assertRaises(TransactionError) as caught:
            self._outright()
        self.assertIn("will not accept an outright assignment", str(caught.exception))
        self.player.refresh_from_db()
        self.assertTrue(self.player.five_plus_service)

    def test_under_five_years_can_clear_waivers(self):
        self.player.service_time = Decimal("4.171")
        self.player.save(update_fields=["service_time"])
        proposal = self._outright()
        self.assertEqual(proposal.kind, "waiver_request_outright")
        self.player.refresh_from_db()
        self.assertFalse(self.player.five_plus_service)

    def test_the_flag_survives_a_repurchase_with_no_service_cell(self):
        self.player.five_plus_service = True
        self.player.service_time = None
        self.player.save(update_fields=["five_plus_service", "service_time"])
        with self.assertRaises(TransactionError):
            self._outright()
        self.player.refresh_from_db()
        self.assertTrue(self.player.five_plus_service)

    def test_sheet_load_sets_the_flag_and_does_not_clear_it(self):
        apply_player_row(self.player, {"mls": "5.085"})
        self.player.refresh_from_db()
        self.assertTrue(self.player.five_plus_service)
        apply_player_row(self.player, {"mls": "1.000"})
        self.player.refresh_from_db()
        self.assertTrue(self.player.five_plus_service)
        self.assertEqual(self.player.service_time, Decimal("1.000"))

    def test_minors_elect_free_agency_and_the_active_roster_does_not(self):
        from npl.management.commands.elect_veteran_free_agents import veterans_in_the_minors

        self.player.five_plus_service = True
        self.player.roster_40man = True
        self.player.save()
        self.assertFalse(veterans_in_the_minors().filter(pk=self.player.pk).exists())

        self.player.roster_tripleA = True
        self.player.save(update_fields=["roster_tripleA"])
        call_command("elect_veteran_free_agents", stdout=StringIO())
        self.player.refresh_from_db()
        self.assertEqual(self.player.team_id, self.team.id)

        call_command("elect_veteran_free_agents", "--confirm", stdout=StringIO())
        self.player.refresh_from_db()
        self.assertIsNone(self.player.team_id)
        self.assertFalse(self.player.roster_tripleA)
        self.assertFalse(self.player.is_owned)
        self.assertTrue(self.player.five_plus_service)
