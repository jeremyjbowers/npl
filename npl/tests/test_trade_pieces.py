import datetime
from types import SimpleNamespace

from django.test import SimpleTestCase

from npl.transactions.trade_pieces import PICK, PLAYER, ClubCodes, person_name, pieces_for, round_text


class FakeClubs(ClubCodes):
    def code(self, team=None, label=None):
        return {"DockHounds": "HOUND", "Tobacconists": "DUR"}.get(label, label)


def row(**fields):
    base = dict(raw_player="", player_id=None, player=None, raw_draft_pick="", notes="", cash_considerations=None, proposal_id=None)
    base.update(fields)
    return SimpleNamespace(**base)


class TradePieceTests(SimpleTestCase):
    def test_names(self):
        self.assertEqual(person_name("Garrett, Braxton"), "Braxton Garrett")
        self.assertEqual(person_name("Witt, Bobby Jr."), "Bobby Witt Jr.")
        self.assertEqual(person_name("Samuel Basallo"), "Samuel Basallo")

    def test_rounds(self):
        self.assertEqual(round_text(2), "2nd Round")
        self.assertEqual(round_text("11"), "11th Round")
        self.assertEqual(round_text("1.1"), "PPI")

    def test_order_and_formats(self):
        rows = [
            row(raw_player="Draft Pick", raw_draft_pick="DockHounds 1st", notes="DockHounds 1st"),
            row(raw_player="Cash Reserves", cash_considerations=750000),
            row(raw_player="Draft Pick", raw_draft_pick="2027 Rule 4, Round 2, #30 (Tobacconists)"),
            row(raw_player="Basallo, Samuel", player_id="694212", player=SimpleNamespace(position="C", name="Samuel Basallo")),
        ]
        pieces = pieces_for(rows, FakeClubs(), datetime.date(2026, 12, 24))
        self.assertEqual(
            [piece["text"] for piece in pieces],
            ["C Samuel Basallo", "HOUND 2027 1st Round", "DUR 2027 2nd Round", "$750,000 cash"],
        )
        self.assertEqual([piece["order"] for piece in pieces][:2], [PLAYER, PICK])
        self.assertTrue(pieces[1]["used_note"])

    def test_pick_year_is_the_next_draft(self):
        from npl.transactions.trade_pieces import pick_year_for

        self.assertEqual(pick_year_for(datetime.date(2025, 7, 7)), "2026")
        self.assertEqual(pick_year_for(datetime.date(2026, 12, 24)), "2027")
        self.assertEqual(pick_year_for(datetime.date(2027, 3, 7)), "2027")
        self.assertEqual(pick_year_for(datetime.date(2027, 3, 8)), "2028")
