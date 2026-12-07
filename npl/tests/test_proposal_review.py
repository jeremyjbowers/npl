"""Directors approve a filing without the admin form loading every player."""

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from npl.admin import TransactionAssetInline
from npl.models import Owner, Player, Team, Transaction, TransactionAsset, TransactionProposal
from npl.transactions.catalog import KINDS
from npl.transactions.present import VERBS, filing_headline
from npl.transactions.service import create_proposal

User = get_user_model()


def _loads_every_player(sql):
    text = " ".join(sql.split())
    return 'FROM "npl_player"' in text and " WHERE " not in text


class ProposalReviewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.owner_user = User.objects.create_user(email="owner@example.com", password="secret")
        self.director = User.objects.create_user(
            email="director@example.com", password="secret", is_staff=True
        )
        self.owner = Owner.objects.create(name="Owner", user=self.owner_user)
        self.team = Team.objects.create(full_name="Review Club", short_name="Rev", abbreviation="REV")
        self.team.owners.add(self.owner)
        self.player = Player.objects.create(
            mlb_id="100002",
            name="Named Player",
            first_name="Named",
            last_name="Player",
            team=self.team,
        )
        self.proposal = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="retirement",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        Player.objects.bulk_create(
            [
                Player(mlb_id=f"9{i:05d}", name=f"Crowd {i}", first_name="Crowd", last_name=str(i))
                for i in range(40)
            ]
        )
        Transaction.objects.bulk_create(
            [Transaction(raw_player=f"Old {i}", team=self.team) for i in range(40)]
        )

    def test_the_review_page_reads_only_the_named_player(self):
        self.client.force_login(self.director)
        with CaptureQueriesContext(connection) as captured:
            page = self.client.get(f"/transactions/proposals/{self.proposal.id}/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Named Player")
        self.assertContains(page, f"proposal {self.proposal.id}:")
        self.assertContains(page, ">Rev</a> retire")
        self.assertContains(page, "Approve")
        self.assertContains(page, "Return to team with note")
        self.assertContains(page, ">Deny<")
        self.assertContains(page, "No flags.")
        self.assertContains(page, 'class="btn is-approve no-underline px-3 py-3 text-lg font-bold" name="action" value="post"')
        self.assertContains(page, 'class="btn is-return no-underline px-3 py-3 text-lg font-bold" name="action" value="flag"')
        self.assertContains(page, 'class="btn is-deny no-underline px-3 py-3 text-lg font-bold" name="action" value="deny"')
        self.assertContains(page, "A denial can include one, and it stays on the filing.")
        self.assertContains(page, 'href="/admin/npl/transactionproposal/"')
        self.assertContains(page, "Review proposals")
        self.assertContains(page, 'href="/transactions/"')
        filed = timezone.localtime(self.proposal.created)
        self.assertContains(page, f"Filed week {filed.isocalendar()[1]},")
        self.assertContains(page, "ET")
        self.assertNotContains(page, "This has not been processed")
        self.assertNotContains(page, "does not move the player")
        self.assertNotContains(page, "Club note")
        self.assertNotContains(page, ">Club<")
        html = page.content.decode()
        self.assertLess(html.index("Named Player"), html.index(">Impact<"))
        self.assertLess(html.index(">Impact<"), html.index(">Director review<"))
        self.assertLess(html.index(">Approve<"), html.index('name="flag_note"'))
        self.assertLess(html.index("Return to team with note"), html.index('name="flag_note"'))
        self.assertLess(html.index(">Deny<"), html.index('name="flag_note"'))
        self.assertNotContains(page, "Crowd 1")
        self.assertNotContains(page, "Old 1")
        self.assertFalse(any(_loads_every_player(query["sql"]) for query in captured.captured_queries))

        self.client.force_login(self.owner_user)
        owner_page = self.client.get(f"/transactions/proposals/{self.proposal.id}/")
        self.assertContains(owner_page, "Named Player")
        self.assertContains(owner_page, 'href="/transactions/list/"')
        self.assertContains(owner_page, "My submissions")
        self.assertNotContains(owner_page, "Approve")
        self.assertNotContains(owner_page, "Return to team")
        self.assertNotContains(owner_page, ">Deny<")
        self.assertNotContains(owner_page, "Director review")
        self.assertNotContains(owner_page, "Review proposals")

    def test_a_director_can_flag_and_post_from_the_page(self):
        self.client.force_login(self.director)
        url = f"/transactions/proposals/{self.proposal.id}/"
        missing = self.client.post(url, {"action": "flag", "flag_note": "   "})
        self.assertRedirects(missing, url)
        self.proposal.refresh_from_db()
        self.assertFalse(self.proposal.flagged)

        flagged = self.client.post(url, {"action": "flag", "flag_note": "Name the player."}, follow=True)
        self.assertContains(flagged, "Returned to the club.")
        flagged_html = flagged.content.decode()
        self.assertLess(flagged_html.index("Flagged as improper."), flagged_html.index(">Director review<"))
        self.proposal.refresh_from_db()
        self.assertTrue(self.proposal.flagged)
        self.assertEqual(self.proposal.flag_note, "Name the player.")
        self.assertEqual(self.proposal.flagged_by, self.director)
        self.assertEqual(self.proposal.status, TransactionProposal.PROPOSED)

        self.client.force_login(self.owner_user)
        refused = self.client.post(url, {"action": "post"})
        self.assertEqual(refused.status_code, 403)

        self.client.force_login(self.director)
        posted = self.client.post(url, {"action": "post"}, follow=True)
        self.assertContains(posted, "Posted to the transaction log")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, TransactionProposal.EXECUTED)
        self.assertEqual(Transaction.objects.filter(proposal=self.proposal).count(), 1)
        self.assertContains(posted, "already on the transaction log")
        self.assertNotContains(posted, "Approve")
        self.assertNotContains(posted, "Return to team")
        self.assertNotContains(posted, ">Deny<")

    def test_the_admin_list_opens_the_review_page(self):
        superuser = User.objects.create_superuser(email="super@example.com", password="secret")
        self.client.force_login(superuser)
        listing = self.client.get("/admin/npl/transactionproposal/")
        self.assertContains(
            listing,
            f'href="/transactions/proposals/{self.proposal.id}/" target="_blank" rel="noopener"',
        )
        self.assertNotContains(
            listing, f"/admin/npl/transactionproposal/{self.proposal.id}/change/"
        )

        self.client.force_login(self.director)
        opened = self.client.get(f"/admin/npl/transactionproposal/{self.proposal.id}/change/")
        self.assertRedirects(opened, f"/transactions/proposals/{self.proposal.id}/")

    def test_the_asset_form_does_not_list_every_player_or_ledger_row(self):
        request = RequestFactory().get("/admin/npl/transactionproposal/")
        request.user = User.objects.create_superuser(email="form@example.com", password="secret")
        inline = TransactionAssetInline(TransactionProposal, admin.site)
        formset = inline.get_formset(request, self.proposal)(instance=self.proposal)
        html = formset.as_p()
        player_field = html.split('for="id_assets-0-player"', 1)[1].split("</p>", 1)[0]
        ledger_field = html.split('for="id_assets-0-executed_transaction"', 1)[1].split("</p>", 1)[0]
        self.assertIn("Named Player", player_field)
        self.assertIn("vForeignKeyRawIdAdminField", player_field)
        self.assertNotIn("<select", player_field)
        self.assertNotIn("<select", ledger_field)
        self.assertNotIn("Crowd 1", html)
        self.assertNotIn("Old 1", html)

    def test_the_headline_names_the_player_the_position_and_the_club(self):
        self.player.position = "RHP"
        self.player.save(update_fields=["position"])
        self.proposal.kind = "non_tender"
        self.proposal.save(update_fields=["kind"])
        self.player.mlb_org = "COL"
        self.player.save(update_fields=["mlb_org"])
        proposal = TransactionProposal.objects.prefetch_related(
            "assets__player__team", "assets__from_team", "assets__to_team"
        ).get(pk=self.proposal.pk)
        headline = filing_headline(proposal)
        self.assertEqual(
            headline["text"],
            f"proposal {proposal.id}: Rev nontender Named Player (RHP, COL)",
        )
        self.assertFalse(headline["show_pieces"])

        other = Team.objects.create(full_name="Beta Club", short_name="Beta", abbreviation="BET")
        player_asset = proposal.assets.get()
        player_asset.to_team = other
        player_asset.save(update_fields=["to_team", "last_modified"])
        TransactionAsset.objects.create(
            proposal=proposal,
            asset_type="cash",
            amount=500000,
            from_team=other,
            to_team=self.team,
            raw_label="Cash",
        )
        proposal.kind = "trade"
        proposal.save(update_fields=["kind"])
        proposal = TransactionProposal.objects.prefetch_related(
            "assets__player__team", "assets__from_team", "assets__to_team"
        ).get(pk=proposal.pk)
        trade = filing_headline(proposal)
        self.assertEqual(
            trade["text"],
            f"proposal {proposal.id}: Rev trade Named Player (RHP, COL) to Beta and $500,000 cash from Beta to Rev",
        )
        self.assertTrue(trade["show_pieces"])

    def test_every_transaction_kind_has_a_review_verb(self):
        self.assertEqual(set(VERBS), set(KINDS))

    def test_a_failed_check_is_a_flag_and_the_actions_keep_their_colors(self):
        self.player.team = None
        self.player.save(update_fields=["team"])
        self.client.force_login(self.director)
        page = self.client.get(f"/transactions/proposals/{self.proposal.id}/")
        self.assertContains(page, "Named Player is not on Rev.")
        self.assertNotContains(page, "No flags.")
        self.assertContains(page, 'class="btn is-approve no-underline px-3 py-3 text-lg font-bold" name="action" value="post"')
        self.assertContains(page, 'class="btn is-return no-underline px-3 py-3 text-lg font-bold" name="action" value="flag"')
        self.assertContains(page, 'class="btn is-deny no-underline px-3 py-3 text-lg font-bold" name="action" value="deny"')

    def test_deny_closes_the_filing_and_leaves_the_roster_and_cap(self):
        self.team.cap_space = 4_000_000
        self.team.save(update_fields=["cap_space"])
        self.player.roster_40man = True
        self.player.roster_status = "MLB"
        self.player.save(update_fields=["roster_40man", "roster_status"])
        url = f"/transactions/proposals/{self.proposal.id}/"

        self.client.force_login(self.owner_user)
        refused = self.client.post(url, {"action": "deny", "flag_note": "Send it back."})
        self.assertEqual(refused.status_code, 403)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, TransactionProposal.PROPOSED)
        self.assertFalse(self.proposal.flagged)
        self.assertEqual(self.proposal.deny_note, "")

        self.client.force_login(self.director)
        note = "Cap room is already committed."
        denied = self.client.post(
            url,
            {"action": "deny", "flag_note": note},
            follow=True,
        )
        self.assertContains(denied, "Denied.")
        self.assertNotContains(denied, "Returned to the club.")
        self.assertContains(denied, "This filing is denied.")
        self.assertContains(denied, f"Director note: {note}")
        self.assertNotContains(denied, ">Approve<")
        self.assertNotContains(denied, "Return to team")
        self.assertNotContains(denied, ">Deny<")
        self.assertNotContains(denied, "Needs a fix")
        self.proposal.refresh_from_db()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(self.proposal.status, TransactionProposal.DENIED)
        self.assertFalse(self.proposal.flagged)
        self.assertEqual(self.proposal.flag_note, "")
        self.assertEqual(self.proposal.deny_note, note)
        self.assertEqual(Transaction.objects.filter(proposal=self.proposal).count(), 0)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.player.roster_status, "MLB")
        self.assertEqual(self.player.team_id, self.team.id)
        self.assertEqual(self.team.cap_space, 4_000_000)

        again = self.client.post(url, {"action": "post"}, follow=True)
        self.assertContains(again, "This proposal is closed.")
        self.proposal.refresh_from_db()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(self.proposal.status, TransactionProposal.DENIED)
        self.assertEqual(Transaction.objects.filter(proposal=self.proposal).count(), 0)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, 4_000_000)

        week = self.proposal.processing_week.isoformat()
        listing = self.client.get(f"/transactions/proposals/?week={week}")
        self.assertContains(listing, ">Denied<")
        self.assertContains(listing, "status=denied")
        self.assertContains(listing, f"Director note: {note}")
        self.assertNotContains(listing, "Needs a fix")

        self.client.force_login(self.owner_user)
        club = self.client.get("/transactions/list/")
        self.assertContains(club, "Denied")
        self.assertContains(club, f"Director note: {note}")
        self.assertNotContains(club, "Needs a fix")
        filing = self.client.get(url)
        self.assertContains(filing, f"Director note: {note}")
        self.assertNotContains(filing, "Needs a fix")
        self.assertNotContains(filing, ">Deny<")
        detail = self.client.get(f"/api/v1/transactions/proposals/{self.proposal.id}/")
        self.assertEqual(detail.status_code, 200)
        body = detail.json()
        self.assertEqual(body["status"], "denied")
        self.assertFalse(body["flagged"])
        self.assertEqual(body["flag_note"], "")
        self.assertEqual(body["deny_note"], note)

        returned = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="retirement",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        returned.flagged = True
        returned.flag_note = "Fix the name."
        returned.flagged_by = self.director
        returned.save(update_fields=["flagged", "flag_note", "flagged_by", "last_modified"])
        self.client.force_login(self.director)
        closed = self.client.post(
            f"/transactions/proposals/{returned.id}/",
            {"action": "deny"},
            follow=True,
        )
        returned.refresh_from_db()
        self.player.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(returned.status, TransactionProposal.DENIED)
        self.assertFalse(returned.flagged)
        self.assertEqual(returned.flag_note, "Fix the name.")
        self.assertEqual(returned.deny_note, "")
        self.assertContains(closed, "This filing is denied.")
        self.assertNotContains(closed, "Returned to the club.")
        self.assertNotContains(closed, "Needs a fix")
        self.assertNotContains(closed, "Fix the name.")
        self.assertNotContains(closed, "Director note:")
        self.assertEqual(Transaction.objects.filter(proposal=returned).count(), 0)
        self.assertTrue(self.player.roster_40man)
        self.assertEqual(self.team.cap_space, 4_000_000)
        self.client.force_login(self.owner_user)
        club = self.client.get("/transactions/list/")
        self.assertNotContains(club, "Needs a fix")
        self.assertNotContains(club, "Fix the name.")

    def test_a_blank_deny_note_still_denies_and_stores_no_note(self):
        self.client.force_login(self.director)
        url = f"/transactions/proposals/{self.proposal.id}/"
        missing = self.client.post(url, {"action": "deny"}, follow=True)
        self.assertContains(missing, "This filing is denied.")
        self.assertNotContains(missing, "Director note:")
        self.assertNotContains(missing, "Needs a fix")
        self.assertNotContains(missing, "Returned to the club.")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, TransactionProposal.DENIED)
        self.assertFalse(self.proposal.flagged)
        self.assertEqual(self.proposal.deny_note, "")
        self.assertEqual(self.proposal.flag_note, "")
        self.assertEqual(Transaction.objects.filter(proposal=self.proposal).count(), 0)

        another = create_proposal(
            user=self.owner_user,
            team=self.team,
            code="retirement",
            assets=[{"asset_type": "player", "player": self.player}],
        )
        blank = self.client.post(
            f"/transactions/proposals/{another.id}/",
            {"action": "deny", "flag_note": "   "},
            follow=True,
        )
        self.assertContains(blank, "This filing is denied.")
        self.assertNotContains(blank, "Director note:")
        another.refresh_from_db()
        self.assertEqual(another.status, TransactionProposal.DENIED)
        self.assertFalse(another.flagged)
        self.assertEqual(another.deny_note, "")
        self.assertEqual(Transaction.objects.filter(proposal=another).count(), 0)

    def test_a_note_that_only_restates_the_move_stays_off_the_page(self):
        self.proposal.notes = "Non-tender Named Player (RHP, COL)"
        self.proposal.save(update_fields=["notes"])
        self.client.force_login(self.director)
        page = self.client.get(f"/transactions/proposals/{self.proposal.id}/")
        self.assertNotContains(page, "Non-tender Named Player")
        self.proposal.notes = "https://example.com/injury"
        self.proposal.save(update_fields=["notes"])
        cited = self.client.get(f"/transactions/proposals/{self.proposal.id}/")
        self.assertContains(cited, "https://example.com/injury")
