"""Outrighted players follow stored MLS, not the 40-man flag."""

import datetime
from decimal import Decimal
from io import StringIO

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from npl.tests.books_helpers import seed_books
from npl.models import Contract, ContractYear, Player, Season, Team, TeamSeason, Transaction, TransactionProposal, TransactionType
from npl.offseason.outrights import normalize_mls
from npl.rosters import is_active_mlb
from npl.transactions.impact import counts_on_forty, on_85man
from npl.transactions.pending import _current_salary


def _player(mlb_id, name, team, **fields):
    fields.setdefault("is_owned", True)
    return Player.objects.create(
        mlb_id=mlb_id,
        name=name,
        first_name=name.split()[0],
        last_name=name.split()[-1],
        team=team,
        **fields,
    )


def _deal(player, team, amount, salary_class, year=None):
    year = settings.LEAGUE_YEAR if year is None else year
    contract = Contract.objects.create(player=player, team=team, total_years=1, total_amount=amount)
    return ContractYear.objects.create(
        contract=contract, year=year, amount=amount, salary_class=salary_class
    )


def _type(code, label):
    kind, _created = TransactionType.objects.get_or_create(
        code=code,
        defaults={"transaction_type": label},
    )
    return kind


class OutrightServiceTests(TestCase):
    def test_a_service_year_is_172_days(self):
        self.assertEqual(normalize_mls(Decimal("2.171")), Decimal("2.171"))
        self.assertEqual(normalize_mls(Decimal("2.172")), Decimal("3.000"))
        self.assertEqual(normalize_mls(Decimal("3.000")), Decimal("3.000"))
        self.assertEqual(normalize_mls(Decimal("1.042")), Decimal("1.042"))


class SettleOffseasonOutrightTests(TestCase):
    def setUp(self):
        self.team = Team.objects.create(full_name="Lion Kings", short_name="Kings", abbreviation="KING")
        self.under = _player(
            "730001",
            "Connor Phillips",
            self.team,
            service_time=Decimal("1.042"),
            roster_outrighted=True,
            roster_40man=True,
            roster_status="MLB",
        )
        _deal(self.under, self.team, 2_000_000, "guaranteed")
        self.short = _player(
            "730002",
            "Marco Raya",
            self.team,
            service_time=Decimal("2.171"),
            roster_outrighted=True,
            roster_40man=True,
        )
        _deal(self.short, self.team, 1_600_000, "pre_arb_2")
        self.veteran = _player(
            "730003",
            "Three Years",
            self.team,
            service_time=Decimal("3.000"),
            roster_outrighted=True,
            roster_40man=True,
        )
        self.rolled = _player(
            "730004",
            "Day Roll",
            self.team,
            mls_time="2.172",
            roster_outrighted=True,
            roster_40man=True,
        )
        self.bought = _player(
            "730005",
            "Already Bought",
            self.team,
            service_time=Decimal("4.010"),
            roster_outrighted=True,
            roster_40man=True,
        )
        self.blank = _player(
            "730006",
            "No Service",
            self.team,
            roster_outrighted=True,
            roster_40man=True,
        )
        self.active = _player(
            "730007",
            "Still Active",
            self.team,
            service_time=Decimal("1.000"),
            roster_40man=True,
        )
        self.gone = _player(
            "730008",
            "Non Tender",
            None,
            service_time=Decimal("1.050"),
            roster_outrighted=True,
            roster_40man=True,
            is_owned=False,
        )
        purchase = _type("purchase_contract", "Contract: Purchased")
        Transaction.objects.create(
            date=datetime.date(2026, 12, 5),
            player=self.bought,
            mlb_id=self.bought.mlb_id,
            team=self.team,
            transaction_type=purchase,
            raw_transaction_type="Contract: Purchased",
        )
        self.replaced = _player(
            "730009",
            "Outright After",
            self.team,
            service_time=Decimal("5.020"),
            roster_outrighted=True,
            roster_40man=True,
        )
        Transaction.objects.create(
            date=datetime.date(2026, 11, 1),
            player=self.replaced,
            mlb_id=self.replaced.mlb_id,
            team=self.team,
            transaction_type=purchase,
            raw_transaction_type="Contract: Purchased",
        )
        outright = _type("waiver_cleared_outright", "Cleared: OR Waivers")
        Transaction.objects.create(
            date=datetime.date(2026, 12, 8),
            player=self.replaced,
            mlb_id=self.replaced.mlb_id,
            team=self.team,
            transaction_type=outright,
            raw_transaction_type="Cleared: OR Waivers",
        )

    def test_preview_lists_the_rule_and_writes_nothing(self):
        out = StringIO()
        before = TransactionProposal.objects.count()
        call_command("settle_offseason_outrights", stdout=out)
        text = out.getvalue()
        self.assertIn("Minimum $780,000 (the 2027 CBA minimum stored in the roster code). Twice that is $1,560,000.", text)
        self.assertIn("Super Two line 2.171 (78th percentile of stored MLS from 2.000 up to 3.000).", text)
        self.assertIn(
            "Connor Phillips (730001) — KING — 1.042 — $2,000,000 — stays outrighted, off the 40-man, salary stays",
            text,
        )
        self.assertIn(
            "Marco Raya (730002) — KING — 2.171 — $1,600,000 — stays outrighted, off the 40-man, salary stays",
            text,
        )
        self.assertIn("Three Years (730003) — KING — 3.000 — no salary on file — leaves the club", text)
        self.assertIn("Day Roll (730004) — KING — 3.000 — no salary on file — leaves the club", text)
        self.assertIn(
            "Already Bought (730005) — KING — 4.010 — no salary on file — already purchased, stays on the club and on the 40-man",
            text,
        )
        self.assertIn("No Service (730006) — KING — no stored service — no salary on file — left as he is", text)
        self.assertIn("Outright After (730009) — KING — 5.020 — no salary on file — leaves the club", text)
        self.assertNotIn("Still Active", text)
        self.assertNotIn("Non Tender", text)
        self.assertIn("Pass --confirm", text)
        self.under.refresh_from_db()
        self.assertTrue(self.under.roster_40man)
        self.assertEqual(self.under.team_id, self.team.id)
        self.assertEqual(TransactionProposal.objects.count(), before)

    def test_confirm_drops_the_40_man_flag_and_keeps_him_on_the_85(self):
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        self.under.refresh_from_db()
        self.short.refresh_from_db()
        self.assertEqual(self.under.team_id, self.team.id)
        self.assertTrue(self.under.roster_outrighted)
        self.assertFalse(self.under.roster_40man)
        self.assertFalse(is_active_mlb(self.under))
        self.assertFalse(counts_on_forty(self.under))
        self.assertTrue(on_85man(self.under))
        self.assertFalse(self.short.roster_40man)
        self.assertTrue(self.short.roster_outrighted)
        self.assertEqual(self.short.team_id, self.team.id)
        self.assertTrue(on_85man(self.short))

    def test_three_years_leaves_the_club_and_a_purchase_does_not(self):
        before = TransactionProposal.objects.count()
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        for player in (self.veteran, self.rolled, self.replaced):
            player.refresh_from_db()
            self.assertIsNone(player.team_id)
            self.assertFalse(player.is_owned)
            self.assertFalse(player.roster_outrighted)
            self.assertFalse(player.roster_40man)
            self.assertFalse(on_85man(player))
        self.bought.refresh_from_db()
        self.assertEqual(self.bought.team_id, self.team.id)
        self.assertTrue(self.bought.roster_40man)
        self.assertTrue(self.bought.roster_outrighted)
        self.assertTrue(on_85man(self.bought))
        self.assertTrue(counts_on_forty(self.bought))
        self.assertEqual(TransactionProposal.objects.count(), before)

    def test_a_purchased_player_whose_40_man_flag_was_cleared_gets_it_back(self):
        self.bought.roster_40man = False
        self.bought.save(update_fields=["roster_40man"])
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        self.bought.refresh_from_db()
        self.assertTrue(self.bought.roster_40man)
        self.assertTrue(self.bought.roster_outrighted)
        self.assertEqual(self.bought.team_id, self.team.id)
        self.assertFalse(is_active_mlb(self.bought))

    def test_no_service_and_players_off_the_club_are_left_alone(self):
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        self.blank.refresh_from_db()
        self.gone.refresh_from_db()
        self.active.refresh_from_db()
        self.assertTrue(self.blank.roster_40man)
        self.assertTrue(self.blank.roster_outrighted)
        self.assertEqual(self.blank.team_id, self.team.id)
        self.assertIsNone(self.gone.team_id)
        self.assertTrue(self.gone.roster_40man)
        self.assertTrue(self.active.roster_40man)
        self.assertTrue(is_active_mlb(self.active))

    def test_an_older_purchase_does_not_keep_him(self):
        """A purchase from before this league year's log is not this deadline."""
        old = _player(
            "730010",
            "Old Purchase",
            self.team,
            service_time=Decimal("6.000"),
            roster_outrighted=True,
            roster_40man=True,
        )
        purchase = TransactionType.objects.get(code="purchase_contract")
        Transaction.objects.create(
            date=datetime.date(2025, 12, 1),
            player=old,
            mlb_id=old.mlb_id,
            team=self.team,
            transaction_type=purchase,
            raw_transaction_type="Contract: Purchased",
        )
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        old.refresh_from_db()
        self.assertIsNone(old.team_id)
        self.assertFalse(old.roster_40man)


class OutrightSalaryCutTests(TestCase):
    """Jarrett's cut for outrighted players who stay under 3.000."""

    def setUp(self):
        self.team = Team.objects.create(
            full_name="Bosses",
            short_name="Bosses",
            abbreviation="BOS",
            mlb_payroll=5_450_106,
            contract_salary=5_450_106,
            cap_space=20_000_000,
            cash=1_000_000,
        )
        self.season = Season.objects.create(year=settings.LEAGUE_YEAR, phase=Season.OFFSEASON, is_current=True)
        self.books = TeamSeason.objects.create(
            team=self.team,
            season=self.season,
            mlb_payroll=5_450_106,
            contract_salary=5_450_106,
            cap_space=20_000_000,
            cash=1_000_000,
        )
        self.grove = self._outright("681345", "Michael Grove", Decimal("3.095"), 1_391_103, "arbitration")
        self.bird = self._outright("681346", "Jake Bird", Decimal("1.108"), 814_001, "pre_arb_1")
        self.mejia = self._outright("681347", "Juan Mejia", Decimal("1.038"), 1_365_001, "pre_arb_1")
        self.soriano = self._outright("681348", "George Soriano", Decimal("0.116"), 780_000, "pre_arb_0")
        self.shewmake = self._outright("681349", "Braden Shewmake", Decimal("1.049"), 1_100_001, "pre_arb_1")
        seed_books(self.team, 5_450_106, 20_000_000)

    def _outright(self, mlb_id, name, service, amount, salary_class):
        player = _player(
            mlb_id,
            name,
            self.team,
            service_time=service,
            roster_outrighted=True,
            roster_40man=True,
        )
        _deal(player, self.team, amount, salary_class)
        return player

    def test_preview_names_the_cut_and_writes_nothing(self):
        out = StringIO()
        call_command("settle_offseason_outrights", stdout=out)
        text = out.getvalue()
        self.assertIn("Michael Grove (681345) — BOS — 3.095 — $1,391,103 — leaves the club", text)
        self.assertIn("Jake Bird (681346) — BOS — 1.108 — $814,001 — non-roster, salary does not count", text)
        self.assertIn("Juan Mejia (681347) — BOS — 1.038 — $1,365,001 — non-roster, salary does not count", text)
        self.assertIn("George Soriano (681348) — BOS — 0.116 — $780,000 — non-roster, salary does not count", text)
        self.assertIn(
            "Braden Shewmake (681349) — BOS — 1.049 — $1,100,001 — non-roster, salary does not count",
            text,
        )
        self.bird.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(self.bird.roster_outrighted)
        self.assertEqual(self.team.mlb_payroll, 5_450_106)
        self.assertEqual(self.team.cap_space, 20_000_000)

    def test_confirm_moves_the_cheap_group_off_the_cap_and_grove_leaves(self):
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        relieved = 814_001 + 1_365_001 + 780_000 + 1_100_001
        for player in (self.bird, self.mejia, self.soriano, self.shewmake):
            player.refresh_from_db()
            self.assertEqual(player.team_id, self.team.id)
            self.assertTrue(player.roster_nonroster)
            self.assertFalse(player.roster_outrighted)
            self.assertFalse(player.roster_40man)
            self.assertFalse(is_active_mlb(player))
            self.assertFalse(counts_on_forty(player))
            self.assertTrue(on_85man(player))
            self.assertEqual(_current_salary(player, self.team), player.contract_set.get().contractyear_set.get().amount)
        self.grove.refresh_from_db()
        self.assertIsNone(self.grove.team_id)
        self.assertFalse(self.grove.roster_outrighted)
        self.team.refresh_from_db()
        self.books.refresh_from_db()
        self.assertEqual(self.team.mlb_payroll, 5_450_106 - relieved)
        # Grove's salary stays as a carried-salary ledger line, not a contract.
        self.assertEqual(self.team.contract_salary, 0)
        self.assertEqual(self.team.cap_space, 20_000_000 + relieved)
        self.assertEqual(self.team.cash, 1_000_000)
        self.assertEqual(self.books.mlb_payroll, self.team.mlb_payroll)
        self.assertEqual(self.books.cap_space, self.team.cap_space)
        grove_year = ContractYear.objects.get(contract__player=self.grove)
        self.assertEqual(grove_year.amount, 1_391_103)
        self.assertFalse(grove_year.declined)

    def test_a_second_confirm_does_not_credit_the_cap_again(self):
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        self.team.refresh_from_db()
        payroll = self.team.mlb_payroll
        cap = self.team.cap_space
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        self.team.refresh_from_db()
        self.assertEqual(self.team.mlb_payroll, payroll)
        self.assertEqual(self.team.cap_space, cap)

    def test_a_guaranteed_salary_or_twice_the_minimum_keeps_the_obligation(self):
        guaranteed = self._outright("681350", "Guaranteed Stay", Decimal("1.020"), 900_000, "guaranteed")
        at_twice = self._outright("681351", "At Twice", Decimal("0.050"), 1_560_000, "pre_arb_0")
        over = self._outright("681352", "Over Twice", Decimal("1.050"), 1_600_000, "pre_arb_1")
        just_under = self._outright("681353", "Just Under", Decimal("1.010"), 1_559_999, "pre_arb_1")
        extended = self._outright("681358", "Extended", Decimal("0.080"), 800_000, "pre_arb_0")
        ContractYear.objects.create(
            contract=extended.contract_set.get(),
            year=settings.LEAGUE_YEAR + 1,
            amount=4_000_000,
            salary_class="guaranteed",
        )
        seed_books(self.team, 10_000_000, 30_000_000)
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        for player in (guaranteed, at_twice, over, extended):
            player.refresh_from_db()
            self.assertTrue(player.roster_outrighted, player.name)
            self.assertFalse(player.roster_nonroster)
            self.assertFalse(player.roster_40man)
            self.assertEqual(player.team_id, self.team.id)
            self.assertTrue(on_85man(player))
        just_under.refresh_from_db()
        self.assertTrue(just_under.roster_nonroster)
        self.assertFalse(just_under.roster_outrighted)
        self.team.refresh_from_db()
        # Grove stays in the payroll. The cheap group and Just Under come off.
        # Guaranteed Stay, At Twice, and Over Twice stay in the payroll.
        relieved = 814_001 + 1_365_001 + 780_000 + 1_100_001 + 1_559_999
        self.assertEqual(self.team.mlb_payroll, 10_000_000 - relieved)
        self.assertEqual(self.team.cap_space, 30_000_000 + relieved)

    def test_the_stored_season_minimum_beats_the_cba_table(self):
        """$1,500,000 is under twice $780,000 and at or over twice a stored $700,000."""
        self.season.league_min = 700_000
        self.season.save(update_fields=["league_min"])
        border = self._outright("681354", "Stored Minimum", Decimal("1.000"), 1_500_000, "pre_arb_1")
        out = StringIO()
        call_command("settle_offseason_outrights", stdout=out)
        text = out.getvalue()
        self.assertIn("Minimum $700,000 (the 2027 season's stored league minimum). Twice that is $1,400,000.", text)
        self.assertIn(
            "Stored Minimum (681354) — BOS — 1.000 — $1,500,000 — stays outrighted, off the 40-man, salary stays",
            text,
        )
        border.refresh_from_db()
        self.assertTrue(border.roster_outrighted)

    def test_a_salary_between_the_old_note_and_twice_the_2027_minimum_comes_off(self):
        """$1,500,000 is over the $1.44 million note and under twice $780,000."""
        border = self._outright("681355", "Fifteen Hundred", Decimal("1.000"), 1_500_000, "pre_arb_1")
        out = StringIO()
        call_command("settle_offseason_outrights", stdout=out)
        self.assertIn(
            "Fifteen Hundred (681355) — BOS — 1.000 — $1,500,000 — non-roster, salary does not count",
            out.getvalue(),
        )
        border.refresh_from_db()
        self.assertTrue(border.roster_outrighted)

    def test_a_missing_salary_stays_outrighted(self):
        missing = _player(
            "681359",
            "No Salary",
            self.team,
            service_time=Decimal("1.000"),
            roster_outrighted=True,
            roster_40man=True,
        )
        call_command("settle_offseason_outrights", "--confirm", stdout=StringIO())
        missing.refresh_from_db()
        self.assertTrue(missing.roster_outrighted)
        self.assertFalse(missing.roster_nonroster)
        self.assertFalse(missing.roster_40man)
        self.assertEqual(missing.team_id, self.team.id)

    def test_super_two_and_above_keeps_the_salary(self):
        under_line = self._outright("681356", "Under Line", Decimal("2.100"), 800_000, "pre_arb_2")
        on_line = self._outright("681357", "On Line", Decimal("2.140"), 800_000, "pre_arb_2")
        # Days stay under 172, so neither figure rolls into another year.
        # Band is 2.100, 2.140. Index floor(2 * 78 / 100) is 1, so the line is 2.140.
        out = StringIO()
        call_command("settle_offseason_outrights", stdout=out)
        text = out.getvalue()
        self.assertIn("Super Two line 2.140", text)
        self.assertIn("Under Line (681356) — BOS — 2.100 — $800,000 — non-roster, salary does not count", text)
        self.assertIn(
            "On Line (681357) — BOS — 2.140 — $800,000 — stays outrighted, off the 40-man, salary stays",
            text,
        )
        under_line.refresh_from_db()
        on_line.refresh_from_db()
        self.assertTrue(under_line.roster_outrighted)
        self.assertTrue(on_line.roster_outrighted)
