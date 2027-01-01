"""A trade that puts a club over 40 is a red warning, not a block.

Clubs make trades and then fix their rosters, so the trade has to go
through the whole way: filed, agreed and posted by the league office.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase

from npl.models import Owner, Player, Team, TransactionProposal
from npl.transactions.service import (
    TransactionError,
    agree,
    create_proposal,
    execute_proposal,
    proposal_to_dict,
)

User = get_user_model()


class TradeOverFortyManTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="alpha@example.com", password="secret")
        self.other = User.objects.create_user(email="beta@example.com", password="secret")
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        self.team = Team.objects.create(full_name="Alpha Club", short_name="Alpha", abbreviation="ALP")
        self.full = Team.objects.create(full_name="Beta Club", short_name="Beta", abbreviation="BET")
        self.team.owners.add(Owner.objects.create(name="Alpha", user=self.user))
        self.full.owners.add(Owner.objects.create(name="Beta", user=self.other))
        for number in range(40):
            Player.objects.create(
                mlb_id=f"800{number:03d}",
                name=f"Beta Player {number}",
                team=self.full,
                roster_40man=True,
            )
        self.player = Player.objects.create(
            mlb_id="700001",
            name="Traded Player",
            team=self.team,
            roster_40man=True,
        )

    def _trade(self):
        return create_proposal(
            user=self.user,
            team=self.team,
            code="trade",
            counterparty_team=self.full,
            assets=[
                {
                    "asset_type": "player",
                    "player": self.player,
                    "from_team": self.team,
                    "to_team": self.full,
                }
            ],
        )

    def test_trade_over_forty_is_filed_agreed_and_posted_with_a_warning(self):
        proposal = self._trade()
        self.assertEqual(proposal.status, TransactionProposal.AWAITING)

        warnings = proposal_to_dict(proposal)["warnings"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("Beta at 41 players on the 40-man", warnings[0])
        self.assertIn("must remove a player", warnings[0])

        agree(self.other, proposal)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.AGREED)

        self.client.force_login(self.director)
        page = self.client.get(f"/transactions/proposals/{proposal.pk}/")
        self.assertContains(page, "roster-warning")
        self.assertContains(page, "Beta at 41 players on the 40-man")
        self.assertNotContains(page, "The limit is 40.")

        execute_proposal(self.director, proposal)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, TransactionProposal.EXECUTED)
        self.assertEqual(proposal_to_dict(proposal)["warnings"], [])

    def test_counterparty_sees_the_warning_before_agreeing(self):
        self._trade()
        self.client.force_login(self.other)
        page = self.client.get("/transactions/list/")
        self.assertContains(page, "Beta at 41 players on the 40-man")

    def test_trade_under_forty_has_no_warning(self):
        Player.objects.filter(team=self.full).first().delete()
        proposal = self._trade()
        self.assertEqual(proposal_to_dict(proposal)["warnings"], [])

    def test_a_purchase_over_forty_is_still_refused(self):
        minor = Player.objects.create(
            mlb_id="700002",
            name="Farm Player",
            team=self.full,
            roster_doubleA=True,
        )
        with self.assertRaises(TransactionError) as refused:
            create_proposal(
                user=self.other,
                team=self.full,
                code="purchase_contract",
                assets=[{"asset_type": "player", "player": minor}],
            )
        self.assertIn("The limit is 40.", str(refused.exception))
