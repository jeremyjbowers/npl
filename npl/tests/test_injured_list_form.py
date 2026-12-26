"""Injured-list placements, moves, and returns post when the club files them."""

import datetime

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.forms import InjuredListForm
from npl.tests.books_helpers import seed_books
from npl.models import InjuredListStint, Owner, Player, Season, Team, TransactionProposal
from npl.transactions.catalog import AUTO_POST
from npl.transactions.moves import manifest_executed_moves
from npl.transactions.present import filing_headline
from npl.transactions.service import TransactionError, create_proposal

User = get_user_model()

CAP = 10_000_000


class InjuredListFormTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="hitmen@example.com", password="secret")
        self.owner = Owner.objects.create(name="Hitmen", user=self.user)
        self.team = Team.objects.create(
            full_name="Hitmen Club",
            short_name="Hitmen",
            abbreviation="HIT",
            cap_space=CAP,
        )
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="920001",
            name="Hurt Player",
            first_name="Hurt",
            last_name="Player",
            team=self.team,
            roster_40man=True,
            roster_status="MLB",
            options=2,
        )
        self.season = Season.objects.create(
            year=settings.LEAGUE_YEAR, phase=Season.REGULAR, is_current=True
        )
        seed_books(self.team, 0, CAP)
        self.client.force_login(self.user)

    def _fill_40(self):
        have = Player.objects.filter(team=self.team, roster_40man=True).count()
        for index in range(40 - have):
            Player.objects.create(
                mlb_id=f"9201{index:03d}",
                name=f"Roster {index}",
                first_name="Roster",
                last_name=str(index),
                team=self.team,
                roster_40man=True,
            )

    def _file(self, code, **kwargs):
        self.player.refresh_from_db()
        return create_proposal(
            user=self.user,
            team=self.team,
            code=code,
            assets=[{"asset_type": "player", "player": self.player}],
            **kwargs,
        )

    def test_the_form_names_each_injured_list_change(self):
        self.assertIn("il_activate", AUTO_POST)
        page = self.client.get("/transactions/form/step2/?type=injured_list")
        self.assertContains(page, "Injured-list change")
        self.assertContains(page, "Place on 7-day IL")
        self.assertContains(page, "Place on 56-day IL")
        self.assertContains(page, "Place on end-of-season IL")
        self.assertContains(page, "Place on COVID IL")
        self.assertContains(page, "Move to another IL")
        self.assertContains(page, "Activate / return from the IL")
        self.assertContains(page, "Move to")
        self.assertContains(page, "Do not write the change in the notes.")
        self.assertContains(page, "A director does not have to approve them.")
        form = InjuredListForm(user=self.user)
        self.assertEqual(
            [label for _value, label in form.fields["il_type"].choices],
            [
                "Place on 7-day IL",
                "Place on 56-day IL",
                "Place on end-of-season IL",
                "Place on COVID IL",
                "Move to another IL",
                "Activate / return from the IL",
            ],
        )
        self.assertEqual(form.fields["il_destination"].label, "Move to")
        self.assertEqual(
            [label for _value, label in form.fields["il_destination"].choices],
            ["Select the list…", "7-day IL", "56-day IL", "End-of-season IL", "COVID IL"],
        )

    def test_a_move_needs_a_destination_on_the_form(self):
        self.player.roster_7dayIL = True
        self.player.save()
        form = InjuredListForm(
            user=self.user,
            data={
                "team": str(self.team.id),
                "player": self.player.mlb_id,
                "il_type": "moving",
                "injury_description": "7-day to 56-day",
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn("il_destination", form.errors)

        with self.assertRaises(TransactionError) as caught:
            self._file("il_move", notes="7-day to 56-day")
        self.assertIn("Choose the injured list he is moving to.", str(caught.exception))
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_56dayIL)

    def test_moving_to_the_56_day_il_posts_and_sets_that_flag(self):
        self.player.roster_7dayIL = True
        self.player.save()
        InjuredListStint.objects.create(
            player=self.player, team=self.team, length="7", active_stint=True
        )
        self._fill_40()
        posted = self.client.post(
            "/transactions/form/step2/?type=injured_list",
            {
                "team": str(self.team.id),
                "player": self.player.mlb_id,
                "il_type": "moving",
                "il_destination": "56-day",
                "injury_description": "Hamstring",
            },
            follow=True,
        )
        self.assertEqual(posted.status_code, 200)
        self.assertContains(posted, "is posted")
        self.assertContains(posted, "The roster is updated.")
        self.assertNotContains(posted, "processing window")
        proposal = TransactionProposal.objects.get()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertEqual(proposal.kind, "il_move")
        self.assertEqual(proposal.contract_terms["il_destination"], "56-day")
        self.assertNotIn("56-day", proposal.notes)
        self.assertFalse(proposal.il_stints.exists())
        stint = self.player.il_stints.get()
        self.assertEqual(stint.length, "56")
        self.assertTrue(stint.active_stint)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_56dayIL)
        self.assertFalse(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_eosIL)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.team.cap_space, CAP)
        self.assertEqual(filing_headline(proposal)["verb"], "move to the 56-day IL")
        roster = self.client.get("/teams/hitmen/")
        sections = {section["key"]: section for section in roster.context["roster_sections"]}
        self.assertIn("Hurt Player", [player.name for player in sections["roster_56dayIL"]["players"]])
        self.assertNotIn("roster_7dayIL", sections)

    def test_a_56_day_move_still_needs_a_full_40_man(self):
        self.player.roster_7dayIL = True
        self.player.save()
        with self.assertRaises(TransactionError) as caught:
            self._file("il_move", contract_terms={"il_destination": "56-day"})
        self.assertIn("NPL Rules 8.2.1", str(caught.exception))
        self.assertIn("40 players", str(caught.exception))
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_56dayIL)

        posted = self.client.post(
            "/transactions/form/step2/?type=injured_list",
            {
                "team": str(self.team.id),
                "player": self.player.mlb_id,
                "il_type": "56-day",
                "injury_description": "Hamstring",
            },
        )
        self.assertEqual(posted.status_code, 200)
        self.assertContains(posted, "NPL Rules 8.2.1")
        self.assertEqual(TransactionProposal.objects.count(), 0)

    def test_moving_to_the_end_of_season_il_needs_a_citation_and_drops_the_40_man(self):
        self.player.roster_7dayIL = True
        self.player.save()
        form = InjuredListForm(
            user=self.user,
            data={
                "team": str(self.team.id),
                "player": self.player.mlb_id,
                "il_type": "moving",
                "il_destination": "eos",
                "injury_description": "Out for the year",
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn("source_url", form.errors)

        with self.assertRaises(TransactionError) as caught:
            self._file("il_move", contract_terms={"il_destination": "eos"}, notes="Out for the year")
        self.assertIn("URL", str(caught.exception))
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_40man)

        proposal = self._file(
            "il_move",
            contract_terms={"il_destination": "eos"},
            notes="Out for the year. https://www.mlb.com/news/hurt-player",
        )
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.player.roster_eosIL)
        self.assertFalse(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, CAP)

    def test_there_is_still_no_injured_list_outside_the_regular_season(self):
        self.season.phase = Season.OFFSEASON
        self.season.save()
        self.player.roster_7dayIL = True
        self.player.save()
        with self.assertRaises(TransactionError) as placement:
            self._file("il_7", notes="Hamstring")
        self.assertIn("no injured list outside the regular season", str(placement.exception).lower())
        self.assertIn("NPL Rules 8.2.", str(placement.exception))
        with self.assertRaises(TransactionError) as moved:
            self._file("il_move", contract_terms={"il_destination": "covid"})
        self.assertIn("no injured list outside the regular season", str(moved.exception).lower())
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_56dayIL)
        self.assertFalse(self.player.roster_eosIL)

    def test_covid_clears_the_other_injured_list_flags(self):
        self.player.roster_7dayIL = True
        self.player.save()
        proposal = self._file("il_covid", notes="COVID")
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertEqual(proposal.il_stints.get().length, "covid")
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_56dayIL)
        self.assertFalse(self.player.roster_eosIL)
        self.assertTrue(self.player.roster_40man)

    def test_activation_posts_and_returns_him_from_the_il(self):
        self.player.roster_7dayIL = True
        self.player.save()
        InjuredListStint.objects.create(
            player=self.player, team=self.team, length="7", active_stint=True
        )
        posted = self.client.post(
            "/transactions/form/step2/?type=injured_list",
            {
                "team": str(self.team.id),
                "player": self.player.mlb_id,
                "il_type": "activate",
                "injury_description": "Ready",
            },
            follow=True,
        )
        self.assertContains(posted, "is posted")
        self.assertContains(posted, "The roster is updated.")
        proposal = TransactionProposal.objects.get()
        self.assertEqual(proposal.kind, "il_activate")
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertFalse(self.player.il_stints.get().active_stint)
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_56dayIL)
        self.assertFalse(self.player.roster_eosIL)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.roster_status, "MLB")
        roster = self.client.get("/teams/hitmen/")
        sections = {section["key"]: section for section in roster.context["roster_sections"]}
        self.assertIn("Hurt Player", [player.name for player in sections["mlb"]["players"]])
        self.assertNotIn("roster_7dayIL", sections)

    def test_activation_is_refused_when_he_is_not_on_an_injured_list(self):
        form = InjuredListForm(
            user=self.user,
            data={
                "team": str(self.team.id),
                "player": self.player.mlb_id,
                "il_type": "activate",
                "injury_description": "Ready",
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn("player", form.errors)
        with self.assertRaises(TransactionError) as caught:
            self._file("il_activate")
        self.assertIn("not on an injured list", str(caught.exception))

    def test_an_end_of_season_player_cannot_be_activated_during_the_season(self):
        self.player.roster_40man = False
        self.player.roster_eosIL = True
        self.player.save()
        with self.assertRaises(TransactionError) as caught:
            self._file("il_activate", effective_date=datetime.date(2026, 7, 6))
        self.assertIn("cannot be activated", str(caught.exception))
        self.assertIn("NPL Rules 8.2.1", str(caught.exception))
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_eosIL)
        self.assertFalse(self.player.roster_40man)

        self._fill_40()
        with self.assertRaises(TransactionError) as full:
            self._file("il_activate", effective_date=datetime.date(2026, 12, 7))
        self.assertIn("The limit is 40.", str(full.exception))
        self.player.refresh_from_db()
        self.assertTrue(self.player.roster_eosIL)
        self.assertFalse(self.player.roster_40man)

        Player.objects.filter(team=self.team, roster_40man=True).exclude(pk=self.player.pk).delete()
        returned = self._file("il_activate", effective_date=datetime.date(2026, 12, 7))
        self.assertEqual(returned.status, TransactionProposal.EXECUTED)
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_eosIL)
        self.assertTrue(self.player.roster_40man)

    def test_a_later_return_survives_a_second_pass(self):
        self._file("il_7", notes="Hamstring")
        self._fill_40()
        self._file("il_move", contract_terms={"il_destination": "56-day"}, notes="Transferred")
        self._file("il_activate", notes="Ready")
        self.player.refresh_from_db()
        self.assertFalse(self.player.roster_56dayIL)
        self.assertTrue(self.player.roster_40man)

        self.player.roster_7dayIL = True
        self.player.roster_56dayIL = False
        self.player.roster_eosIL = False
        self.player.roster_40man = True
        self.player.save()
        manifest_executed_moves()
        manifest_executed_moves()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertFalse(self.player.roster_7dayIL)
        self.assertFalse(self.player.roster_56dayIL)
        self.assertFalse(self.player.roster_eosIL)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.team.cap_space, CAP)
