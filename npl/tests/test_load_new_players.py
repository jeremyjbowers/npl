"""load_new_players --mlb-ids creates only players the site lacks, with their debut."""

import datetime
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase

from npl.models import Player

PEOPLE = {
    "people": [
        {
            "active": True,
            "birthDate": "1993-08-17",
            "fullName": "Jesse Winker",
            "useLastName": "Winker",
            "useName": "Jesse",
            "batSide": {"code": "L"},
            "pitchHand": {"code": "L"},
            "primaryPosition": {"abbreviation": "LF"},
            "mlbDebutDate": "2017-07-01",
            "currentTeam": {"sport": {"id": 1}, "abbreviation": "NYM"},
        }
    ]
}


class LoadNewPlayersTests(TestCase):
    @patch("npl.management.commands.load_new_players.time.sleep")
    @patch("npl.management.commands.load_new_players.requests.get")
    def test_ids_are_created_once_with_a_debut(self, get, _sleep):
        get.return_value = MagicMock(json=MagicMock(return_value=PEOPLE))
        Player.objects.create(mlb_id="607208", name="Trea Turner")
        out = StringIO()
        call_command("load_new_players", "--mlb-ids", "608385", "607208", stdout=out)
        self.assertEqual(get.call_count, 1)
        winker = Player.objects.get(mlb_id="608385")
        self.assertEqual(winker.name, "Jesse Winker")
        self.assertEqual(winker.mlb_org, "NYM")
        self.assertTrue(winker.has_appeared_in_majors)
        self.assertEqual(winker.mlb_debut_date, datetime.date(2017, 7, 1))
        self.assertIn("607208 is already on the site; skipped.", out.getvalue())

    @patch("npl.management.commands.load_new_players.time.sleep")
    @patch("npl.management.commands.load_new_players.requests.get")
    def test_an_empty_answer_is_reported(self, get, _sleep):
        get.return_value = MagicMock(status_code=403, text="Forbidden", json=MagicMock(side_effect=ValueError))
        out = StringIO()
        call_command("load_new_players", "--mlb-ids", "608385", stdout=out)
        self.assertFalse(Player.objects.filter(mlb_id="608385").exists())
        self.assertIn("608385: MLB people API gave no single player (HTTP 403): Forbidden", out.getvalue())
