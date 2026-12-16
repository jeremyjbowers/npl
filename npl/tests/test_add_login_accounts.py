"""Five login-only accounts, and nothing else."""

from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from npl.management.commands.add_login_accounts import LOGIN_ACCOUNTS
from npl.models import Owner, Player, Team
from users.models import User


class AddLoginAccountsTests(TestCase):
    def test_without_confirm_nothing_is_written(self):
        out = StringIO()
        call_command("add_login_accounts", stdout=out)
        text = out.getvalue()
        self.assertIn("Alex Remington <afremington@gmail.com>: would add", text)
        self.assertIn("Dan Louis <danieljlouis34@gmail.com>: would add", text)
        self.assertIn("Would add 5.", text)
        self.assertIn("Pass --confirm", text)
        self.assertEqual(User.objects.count(), 0)
        self.assertEqual(Owner.objects.count(), 0)

    def test_confirm_creates_five_users_with_unusable_passwords_and_no_owner(self):
        team = Team.objects.create(full_name="Readers", short_name="Readers", abbreviation="REA")
        player = Player.objects.create(mlb_id="1", name="Someone", team=team)
        out = StringIO()
        call_command("add_login_accounts", "--confirm", stdout=out)
        text = out.getvalue()
        self.assertIn("Nate Sweet <nrsweet20@gmail.com>: added", text)
        self.assertIn("Added 5.", text)
        self.assertEqual(User.objects.count(), 5)
        self.assertEqual(Owner.objects.count(), 0)
        self.assertEqual(team.owners.count(), 0)
        player.refresh_from_db()
        self.assertEqual(player.team_id, team.id)
        self.assertTrue(team.active)
        dan = User.objects.get(email="danieljlouis34@gmail.com")
        self.assertEqual(dan.first_name, "Dan")
        self.assertEqual(dan.last_name, "Louis")
        self.assertFalse(dan.has_usable_password())
        self.assertTrue(dan.password.startswith("!"))
        self.assertFalse(dan.check_password(""))
        self.assertFalse(dan.check_password("danieljlouis34@gmail.com"))
        self.assertFalse(dan.is_staff)
        for _name, email in LOGIN_ACCOUNTS:
            user = User.objects.get(email=email)
            self.assertFalse(user.has_usable_password())
            with self.assertRaises(Owner.DoesNotExist):
                user.owner

    def test_an_existing_email_is_left_alone(self):
        present = User.objects.create(email="AFREMINGTON@gmail.com", first_name="Alexander", last_name="R.")
        present.set_password("secret")
        present.save()
        owner = Owner.objects.create(name="Alex Remington", email="afremington@gmail.com", user=present)
        team = Team.objects.create(full_name="Readers", short_name="Readers", abbreviation="REA")
        team.owners.add(owner)
        out = StringIO()
        call_command("add_login_accounts", "--confirm", stdout=out)
        text = out.getvalue()
        self.assertIn("Alex Remington <afremington@gmail.com>: already a user", text)
        self.assertIn("Rhys White <rhysbrandonwhite@gmail.com>: added", text)
        self.assertIn("Added 4.", text)
        self.assertIn("Already a user: 1.", text)
        self.assertEqual(User.objects.filter(email__iexact="afremington@gmail.com").count(), 1)
        kept = User.objects.get(email__iexact="afremington@gmail.com")
        self.assertEqual(kept.pk, present.pk)
        self.assertEqual(kept.first_name, "Alexander")
        self.assertTrue(kept.check_password("secret"))
        self.assertEqual(Owner.objects.count(), 1)
        self.assertEqual(Owner.objects.get().pk, owner.pk)
        self.assertEqual(list(team.owners.values_list("pk", flat=True)), [owner.pk])
        self.assertEqual(User.objects.count(), 5)

    def test_a_second_run_does_not_add_anyone(self):
        call_command("add_login_accounts", "--confirm", stdout=StringIO())
        out = StringIO()
        call_command("add_login_accounts", "--confirm", stdout=out)
        self.assertIn("Already a user: 5.", out.getvalue())
        self.assertEqual(User.objects.count(), 5)
        self.assertEqual(Owner.objects.count(), 0)

    def test_the_command_does_not_read_the_roster_sheet_or_edit_clubs(self):
        source = Path(__file__).resolve().parents[1].joinpath(
            "management", "commands", "add_login_accounts.py"
        ).read_text()
        self.assertNotIn("get_sheet", source)
        self.assertNotIn("ROSTER_SHEET", source)
        self.assertNotIn("Owner.objects", source)
        self.assertNotIn("Team.objects", source)
        self.assertNotIn("Player.objects", source)
        self.assertNotIn(".owners", source)
