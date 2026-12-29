from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from npl.game_models import SimTeamSeason
from npl.payroll import club_books
from npl.models import Contract, Owner, Player, Season, Team, Transaction


class MoveSickosToRatsTests(TestCase):
    def setUp(self):
        self.rats = Team.objects.create(
            full_name="Rats",
            short_name="Rats",
            abbreviation="RAT",
            tab_id="Rats #8",
            cap_space=5,
            cash=1,
        )
        self.sickos = Team.objects.create(
            full_name="Absolute Sickos",
            short_name="Sickos",
            abbreviation="SCK",
            tab_id="Sickos #8",
            cap_space=42,
            cash=9,
        )
        self.bulldog = Team.objects.create(
            full_name="Los Angeles Bulldog",
            short_name="Bulldog",
            abbreviation="DOG",
            tab_id="Bulldog #18",
            cap_space=3,
        )
        self.keeper = Owner.objects.create(name="Michael Wagner", email="michaelcw96@gmail.com")
        self.orr = Owner.objects.create(name="Rob Orr", email="orrrobf@gmail.com")
        self.sickos.owners.add(self.keeper, self.orr)
        self.player = Player.objects.create(mlb_id="800008", name="Petty, Chase", team=self.rats)
        self.contract = Contract.objects.create(player=self.player, team=self.sickos, total_years=1, total_amount=780000)
        self.other = Player.objects.create(mlb_id="800009", name="Other, Pat", team=self.bulldog)
        self.trade = Transaction.objects.create(team=self.sickos, acquiring_team=self.bulldog, raw_team="Sickos")
        self.inbound = Transaction.objects.create(team=self.bulldog, acquiring_team=self.sickos, raw_team="Bulldog")

    def test_dry_run_writes_nothing(self):
        out = StringIO()
        call_command("move_sickos_to_rats", stdout=out)
        text = out.getvalue()
        self.assertIn("Dry run", text)
        self.assertIn("npl.Contract.team: 1", text)
        self.sickos.refresh_from_db()
        self.rats.refresh_from_db()
        self.contract.refresh_from_db()
        self.assertTrue(self.sickos.active)
        self.assertEqual(self.sickos.tab_id, "Sickos #8")
        self.assertEqual(self.rats.cash, 1)
        self.assertEqual(self.contract.team_id, self.sickos.pk)
        self.assertTrue(self.sickos.owners.filter(pk=self.orr.pk).exists())

    def test_confirm_moves_books_and_hides_sickos(self):
        call_command("move_sickos_to_rats", "--confirm", stdout=StringIO())
        self.sickos.refresh_from_db()
        self.rats.refresh_from_db()
        self.player.refresh_from_db()
        self.other.refresh_from_db()
        self.contract.refresh_from_db()
        self.trade.refresh_from_db()
        self.inbound.refresh_from_db()
        self.bulldog.refresh_from_db()
        self.assertEqual(self.player.team_id, self.rats.pk)
        self.assertEqual(self.other.team_id, self.bulldog.pk)
        self.assertEqual(self.contract.team_id, self.rats.pk)
        self.assertEqual(self.trade.team_id, self.rats.pk)
        self.assertEqual(self.trade.acquiring_team_id, self.bulldog.pk)
        self.assertEqual(self.inbound.acquiring_team_id, self.rats.pk)
        self.assertEqual(self.inbound.team_id, self.bulldog.pk)
        self.assertEqual(self.rats.cash, 9)
        # Cap space is worked out from the contracts Rats now holds.
        self.assertEqual(self.rats.cap_space, club_books(self.rats)["cap_space"])
        self.assertEqual(self.rats.contract_salary, 0)
        self.assertFalse(self.sickos.active)
        self.assertEqual(self.sickos.tab_id, "")
        self.assertEqual(self.rats.tab_id, "Rats #8")
        self.assertTrue(self.rats.owners.filter(pk=self.keeper.pk).exists())
        self.assertFalse(self.rats.owners.filter(pk=self.orr.pk).exists())
        self.assertFalse(self.sickos.owners.exists())
        self.assertTrue(Owner.objects.filter(pk=self.orr.pk).exists())

    def test_two_rats_rows_are_refused(self):
        Team.objects.create(full_name="Region Rats", short_name="Region Rats", tab_id="Rats #8")
        with self.assertRaises(CommandError):
            call_command("move_sickos_to_rats", "--confirm", stdout=StringIO())
        self.sickos.refresh_from_db()
        self.contract.refresh_from_db()
        self.assertTrue(self.sickos.active)
        self.assertEqual(self.contract.team_id, self.sickos.pk)

    def test_unique_row_stays_on_sickos(self):
        season = Season.objects.create(year=2026)
        SimTeamSeason.objects.create(team=self.sickos, season=season, wins=10, losses=2)
        SimTeamSeason.objects.create(team=self.rats, season=season, wins=1, losses=1)
        out = StringIO()
        call_command("move_sickos_to_rats", "--confirm", stdout=out)
        self.assertIn("left in place npl.SimTeamSeason.team", out.getvalue())
        self.assertEqual(SimTeamSeason.objects.get(team=self.sickos, season=season).wins, 10)
        self.assertEqual(SimTeamSeason.objects.get(team=self.rats, season=season).wins, 1)
        self.sickos.refresh_from_db()
        self.assertFalse(self.sickos.active)
