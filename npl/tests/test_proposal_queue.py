"""Directors see one Monday's filings, and can step to another week or the closed ones."""

import datetime

import pytz
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from npl.models import Contract, ContractYear, Owner, Player, Team, TransactionProposal
from npl.transactions.service import create_proposal, next_processing_week
from npl.transactions.weeks import processing_monday, review_monday

User = get_user_model()
EASTERN = pytz.timezone("US/Eastern")


def at(year, month, day, hour, minute=0):
    return EASTERN.localize(datetime.datetime(year, month, day, hour, minute))


class ProcessingWeekTests(TestCase):
    def test_monday_afternoon_misses_that_weeks_cutoff(self):
        monday_morning = at(2026, 11, 23, 10)
        monday_cutoff = at(2026, 11, 23, 13)
        monday_late = at(2026, 11, 23, 13, 5)
        sunday_night = at(2026, 11, 22, 23)
        tuesday = at(2026, 11, 24, 9)

        self.assertEqual(processing_monday(monday_morning), datetime.date(2026, 11, 23))
        self.assertEqual(review_monday(monday_morning), datetime.date(2026, 11, 23))
        self.assertEqual(processing_monday(monday_cutoff), datetime.date(2026, 11, 30))
        self.assertEqual(review_monday(monday_cutoff), datetime.date(2026, 11, 23))
        self.assertEqual(processing_monday(monday_late), datetime.date(2026, 11, 30))
        self.assertEqual(review_monday(monday_late), datetime.date(2026, 11, 23))
        self.assertEqual(processing_monday(sunday_night), datetime.date(2026, 11, 23))
        self.assertEqual(review_monday(sunday_night), datetime.date(2026, 11, 23))
        self.assertEqual(processing_monday(tuesday), datetime.date(2026, 11, 30))
        self.assertEqual(review_monday(tuesday), datetime.date(2026, 11, 30))
        self.assertEqual(next_processing_week(monday_late), datetime.date(2026, 11, 30))

    def test_a_late_filing_is_stored_on_the_next_monday(self):
        user = User.objects.create_user(email="late@example.com", password="secret")
        owner = Owner.objects.create(name="Late", user=user)
        team = Team.objects.create(full_name="Late Club", short_name="Late", abbreviation="LATE")
        team.owners.add(owner)
        player = Player.objects.create(
            mlb_id="500001", name="Late Player", first_name="Late", last_name="Player", team=team
        )
        late = at(2026, 11, 23, 13, 5)
        with timezone.override(EASTERN):
            from unittest.mock import patch

            with patch("npl.transactions.weeks.timezone.now", return_value=late):
                proposal = create_proposal(
                    user=user,
                    team=team,
                    code="retirement",
                    assets=[{"asset_type": "player", "player": player}],
                )
        self.assertEqual(proposal.processing_week, datetime.date(2026, 11, 30))


class ProposalQueueTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.owner_user = User.objects.create_user(email="owner@example.com", password="secret")
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        self.owner = Owner.objects.create(name="Owner", user=self.owner_user)
        self.team = Team.objects.create(full_name="Queue Club", short_name="Queue", abbreviation="QUE")
        self.team.owners.add(self.owner)
        self.this_week = self._filing("500011", "Ada", "This", datetime.date(2026, 11, 23))
        self.next_week = self._filing("500012", "Bea", "Next", datetime.date(2026, 11, 30))
        self.closed = self._filing("500013", "Cal", "Closed", datetime.date(2026, 11, 23), executed=True)
        self.previous = self._filing("500014", "Dee", "Past", datetime.date(2026, 11, 16))
        self.older = self._filing("500015", "Eve", "Older", datetime.date(2026, 10, 5))
        self.trade = self._filing("500016", "Fay", "Dealt", datetime.date(2026, 11, 23))
        self.trade.kind = "trade"
        self.trade.save(update_fields=["kind", "last_modified"])
        self.moment = at(2026, 11, 23, 14)

    def _filing(self, mlb_id, first, last, week, executed=False):
        player = Player.objects.create(
            mlb_id=mlb_id,
            name=f"{first} {last}",
            first_name=first,
            last_name=last,
            team=self.team,
        )
        proposal = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="retirement",
            assets=[{"asset_type": "player", "player": player}],
        )
        proposal.processing_week = week
        if executed:
            proposal.status = TransactionProposal.EXECUTED
        proposal.save(update_fields=["processing_week", "status", "last_modified"])
        return proposal

    def _page(self, query=""):
        from unittest.mock import patch

        self.client.force_login(self.director)
        with patch("npl.transactions.weeks.timezone.now", return_value=self.moment):
            return self.client.get(f"/transactions/proposals/{query}")

    def test_the_default_page_is_five_weeks_around_the_current_one(self):
        page = self._page()
        self.assertEqual(page.status_code, 200)
        self.assertContains(
            page,
            f'href="/transactions/proposals/{self.this_week.id}/" target="_blank" rel="noopener"',
        )
        self.assertContains(page, "Ada This")
        self.assertContains(page, "Cal Closed")
        self.assertContains(page, "Fay Dealt")
        self.assertNotContains(page, "Bea Next")
        self.assertNotContains(page, "Dee Past")
        self.assertNotContains(page, "Eve Older")
        self.assertContains(page, "Dec 7")
        self.assertContains(page, "Nov 30")
        self.assertContains(page, "Nov 9")
        self.assertNotContains(page, "Dec 14")
        self.assertNotContains(page, "this week")
        self.assertContains(page, 'class="sm:flex gap-4"')
        self.assertContains(page, 'class="min-w-0 grow"')
        self.assertContains(page, "week-current")
        self.assertContains(page, "Transaction details")
        self.assertContains(page, ">Proposed<")
        self.assertContains(page, ">Executed<")
        self.assertContains(page, ">Retirement<")
        self.assertContains(page, ">Trade<")
        self.assertNotContains(page, ">Open<")
        self.assertContains(page, 'value="2026-10-05"')
        self.assertContains(page, "1:00 PM ET")
        self.assertContains(page, 'href="/transactions/proposals/?week=2026-11-23&amp;status=proposed"')
        self.assertContains(page, 'href="/transactions/proposals/?week=2026-11-23&amp;kind=trade"')

    def test_a_director_can_look_ahead_and_back_and_filter_kind_and_status(self):
        ahead = self._page("?week=2026-11-30")
        self.assertEqual(ahead.context["selected_week"], datetime.date(2026, 11, 30))
        self.assertContains(ahead, "Bea Next")
        self.assertNotContains(ahead, "Ada This")
        self.assertContains(ahead, "Dec 14")

        back = self._page("?week=2026-11-16")
        self.assertContains(back, "Dee Past")
        self.assertNotContains(back, "Ada This")

        executed = self._page("?week=2026-11-23&status=executed")
        self.assertContains(executed, "Cal Closed")
        self.assertNotContains(executed, "Ada This")

        proposed = self._page("?week=2026-11-23&status=proposed")
        self.assertContains(proposed, "Ada This")
        self.assertNotContains(proposed, "Cal Closed")

        trades = self._page("?week=2026-11-23&kind=trade")
        self.assertContains(trades, "Fay Dealt")
        self.assertNotContains(trades, "Ada This")

    def test_filings_are_newest_first_even_when_an_older_one_is_flagged(self):
        TransactionProposal.objects.filter(pk=self.this_week.pk).update(flagged=True)
        page = self._page()
        ids = [row["id"] for row in page.context["rows"]]
        self.assertEqual(ids, [self.trade.id, self.closed.id, self.this_week.id])

    def test_an_owners_transactions_list_is_newest_first(self):
        self.client.force_login(self.owner_user)
        page = self.client.get("/transactions/list/")
        self.assertEqual(page.status_code, 200)
        ids = [proposal.id for proposal in page.context["proposals"]]
        self.assertEqual(ids, sorted(ids, reverse=True))

    def test_an_owner_cannot_open_the_list(self):
        self.client.force_login(self.owner_user)
        refused = self.client.get("/transactions/proposals/")
        self.assertEqual(refused.status_code, 403)
        self.assertContains(refused, "Directors only.", status_code=403)

    def test_week_of_2026_11_23_loads_when_an_open_release_has_a_salary(self):
        """The list reads this year's salary for open releases and nontenders.

        A declined option is excluded. The query still reads the amount alone,
        not the rest of the year.
        """
        player = self.this_week.assets.get().player
        contract = Contract.objects.create(
            player=player, team=self.team, total_years=1, total_amount=1_200_000
        )
        ContractYear.objects.create(
            contract=contract,
            year=2027,
            amount=1_200_000,
            salary_class="guaranteed",
            declined=False,
        )
        self.this_week.kind = "release"
        self.this_week.status = TransactionProposal.PROPOSED
        self.this_week.save(update_fields=["kind", "status", "last_modified"])
        declined = self._filing("500017", "Gil", "Option", datetime.date(2026, 11, 23))
        declined.kind = "decline_option"
        declined.status = TransactionProposal.PROPOSED
        declined.save(update_fields=["kind", "status", "last_modified"])

        with CaptureQueriesContext(connection) as captured:
            page = self._page("?week=2026-11-23")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Ada This")
        self.assertContains(page, "Gil Option")
        amount_reads = [
            query["sql"]
            for query in captured.captured_queries
            if "npl_contractyear" in query["sql"].lower()
            and 'select "npl_contractyear"."amount"' in query["sql"].lower()
        ]
        self.assertTrue(amount_reads)
        for sql in amount_reads:
            self.assertIn("declined", sql.lower())
            self.assertNotIn("salary_class", sql.lower())

        self.client.force_login(self.director)
        detail = self.client.get(f"/transactions/proposals/{declined.id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Gil Option")
