"""Roster-tab managers become passwordless users only when they are new."""

from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from npl.models import Owner, Team
from users.models import User


def _grid():
    width = 22
    rows = [[""] * width for _ in range(6)]
    rows[2][14] = "GM: Michael Wagner (michaelcw96@gmail.com)"
    rows[3][14] = "AGM: Bennett Karoll (bennettkaroll@gmail.com)"
    rows[4][1] = "POS"
    rows[4][9] = "2027"
    rows[4][17] = "BUYOUT"
    rows[5][14] = "Fan: Someone (not-a-manager@example.com)"
    return rows


def _sheets(roster):
    def get_sheet(sheet_id, sheet_range, value_cutoff=None):
        if "Rats #8" in sheet_range:
            return roster
        if "Quails #16" in sheet_range:
            width = 22
            rows = [[""] * width for _ in range(4)]
            rows[2][14] = "President, Baseball Ops: Trevor Vernola (quebecquails@gmail.com)"
            return rows
        return []

    return get_sheet


class LoadRosterManagersTests(TestCase):
    def setUp(self):
        self.rats = Team.objects.create(
            full_name="Absolute Sickos",
            short_name="Rats",
            abbreviation="RAT",
            tab_id="Rats #8",
        )
        Team.objects.create(
            full_name="Quebec Quails",
            short_name="Quails",
            abbreviation="QUE",
            tab_id="Quails #16",
        )
        Team.objects.create(full_name="No Tab", short_name="None", abbreviation="NON", tab_id="")
        Team.objects.create(
            full_name="Old Club",
            short_name="Old",
            abbreviation="OLD",
            tab_id="Old #99",
            active=False,
        )

    def test_without_confirm_nothing_is_written(self):
        out = StringIO()
        with patch(
            "npl.management.commands.load_roster_managers.utils.get_sheet",
            side_effect=_sheets(_grid()),
        ) as get_sheet:
            call_command("load_roster_managers", stdout=out)
        text = out.getvalue()
        self.assertIn(settings.ROSTER_SHEET_ID, text)
        self.assertIn(
            "Rats #8 O3 Michael Wagner <michaelcw96@gmail.com> GM: would add",
            text,
        )
        self.assertIn(
            "Rats #8 O4 Bennett Karoll <bennettkaroll@gmail.com> AGM: would add",
            text,
        )
        self.assertNotIn("not-a-manager", text)
        self.assertIn("Pass --confirm", text)
        self.assertFalse(User.objects.filter(email__iexact="michaelcw96@gmail.com").exists())
        ranges = [call.args[1] for call in get_sheet.call_args_list]
        self.assertIn("Rats #8!A:V", ranges)
        self.assertNotIn("Old #99!A:V", ranges)
        self.assertTrue(all(call.args[0] == settings.ROSTER_SHEET_ID for call in get_sheet.call_args_list))

    def test_confirm_creates_an_unusable_password_and_an_owner(self):
        out = StringIO()
        with patch(
            "npl.management.commands.load_roster_managers.utils.get_sheet",
            side_effect=_sheets(_grid()),
        ):
            call_command("load_roster_managers", "--confirm", stdout=out)
        text = out.getvalue()
        self.assertIn("Rats #8 O3 Michael Wagner <michaelcw96@gmail.com> GM: added", text)
        self.assertIn("Added 3.", text)
        user = User.objects.get(email="michaelcw96@gmail.com")
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.password.startswith("!"))
        self.assertFalse(user.check_password("michaelcw96@gmail.com"))
        self.assertFalse(user.check_password(""))
        self.assertEqual(user.first_name, "Michael")
        self.assertEqual(user.last_name, "Wagner")
        owner = Owner.objects.get(user=user)
        self.assertEqual(owner.name, "Michael Wagner")
        self.assertEqual(owner.email, "michaelcw96@gmail.com")
        self.assertEqual(owner.title, "GM")
        self.assertIn(owner, self.rats.owners.all())
        karoll = User.objects.get(email="bennettkaroll@gmail.com")
        self.assertFalse(karoll.has_usable_password())

    def test_an_existing_user_or_owner_is_not_added_again(self):
        present = User.objects.create(email="michaelcw96@gmail.com")
        present.set_unusable_password()
        present.save()
        trevor = User.objects.create(email="trevorvernola@gmail.com", first_name="Trevor", last_name="Vernola")
        trevor.set_unusable_password()
        trevor.save()
        quails = Team.objects.get(tab_id="Quails #16")
        existing = Owner.objects.create(name="Trevor Vernola", email="trevorvernola@gmail.com", user=trevor)
        quails.owners.add(existing)
        out = StringIO()
        with patch(
            "npl.management.commands.load_roster_managers.utils.get_sheet",
            side_effect=_sheets(_grid()),
        ):
            call_command("load_roster_managers", "--confirm", stdout=out)
        text = out.getvalue()
        self.assertIn(
            "Rats #8 O3 Michael Wagner <michaelcw96@gmail.com> GM: already a user",
            text,
        )
        self.assertIn(
            "Quails #16 O3 Trevor Vernola <quebecquails@gmail.com> President, Baseball Ops: "
            "already an owner as trevorvernola@gmail.com",
            text,
        )
        self.assertEqual(User.objects.filter(email__iexact="michaelcw96@gmail.com").count(), 1)
        self.assertFalse(User.objects.filter(email__iexact="quebecquails@gmail.com").exists())
        self.assertFalse(Owner.objects.filter(email__iexact="quebecquails@gmail.com").exists())
        self.assertEqual(Owner.objects.get(name="Trevor Vernola").email, "trevorvernola@gmail.com")
        self.assertEqual(quails.owners.count(), 1)
        self.assertIn("Bennett Karoll", text)
        self.assertTrue(User.objects.filter(email="bennettkaroll@gmail.com").exists())

    def test_the_same_new_email_on_two_clubs_is_one_user(self):
        other = Team.objects.create(
            full_name="Honolulu Hitmen",
            short_name="Hitmen",
            abbreviation="HIT",
            tab_id="Hitmen #14",
        )

        def get_sheet(sheet_id, sheet_range, value_cutoff=None):
            width = 22
            rows = [[""] * width for _ in range(4)]
            rows[2][14] = "GM: Michael Wagner (michaelcw96@gmail.com)"
            if "Rats #8" in sheet_range or "Hitmen #14" in sheet_range:
                return rows
            return []

        with patch(
            "npl.management.commands.load_roster_managers.utils.get_sheet",
            side_effect=get_sheet,
        ):
            call_command("load_roster_managers", "--confirm", stdout=StringIO())
        self.assertEqual(User.objects.filter(email__iexact="michaelcw96@gmail.com").count(), 1)
        owner = Owner.objects.get(email__iexact="michaelcw96@gmail.com")
        self.assertIn(owner, self.rats.owners.all())
        self.assertIn(owner, other.owners.all())

    def test_a_spaced_initial_matches_an_owner_already_on_the_club(self):
        bears = Team.objects.create(
            full_name="Denver Bears",
            short_name="Bears",
            abbreviation="DEN",
            tab_id="Bears #9",
        )
        user = User.objects.create(email="jansons.jj@gmail.com", first_name="J.J.", last_name="Jansons")
        user.set_unusable_password()
        user.save()
        owner = Owner.objects.create(name="J.J. Jansons", email="jansons.jj@gmail.com", user=user)
        bears.owners.add(owner)

        def get_sheet(sheet_id, sheet_range, value_cutoff=None):
            if "Bears #9" not in sheet_range:
                return []
            width = 22
            rows = [[""] * width for _ in range(4)]
            rows[2][14] = "General Manager: J. J. Jansons (new-jj@example.com)"
            return rows

        out = StringIO()
        with patch(
            "npl.management.commands.load_roster_managers.utils.get_sheet",
            side_effect=get_sheet,
        ):
            call_command("load_roster_managers", "--confirm", stdout=out)
        self.assertIn(
            "Bears #9 O3 J. J. Jansons <new-jj@example.com> General Manager: "
            "already an owner as jansons.jj@gmail.com",
            out.getvalue(),
        )
        self.assertFalse(User.objects.filter(email="new-jj@example.com").exists())
        self.assertEqual(bears.owners.count(), 1)
