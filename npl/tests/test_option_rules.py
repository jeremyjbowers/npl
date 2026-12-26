"""Club exercise, a missed vest, and a player option posted at the sheet's remaining terms."""

from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from npl.models import Contract, ContractYear, Owner, Player, Season, Team
from npl.tests.books_helpers import seed_books
from npl.sheetload import CLUB_OPTION, GUARANTEED, PLAYER_OPTION, VESTING_OPTION
from npl.transactions.service import TransactionError, create_proposal
from npl.transactions.vesting import MET, MISSED, vest_result

User = get_user_model()

OPTION = 2_565_000
BUYOUT = 513_000
CAP = 4_000_000
PAYROLL = 12_000_000
CASH = 900_000
# Gerrit Cole's 2027, 2028, and 2029 years on the roster sheet.
COLE_YEARS = (22_877_900, 20_590_100, 18_531_100)
COLE_REMAINING = 61_999_100
GRATEROL_TERMS = "Offseason FA (2025); Vests with 50 IP + does not end season on IL"


class OptionRuleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="ducks@example.com", password="secret")
        self.owner = Owner.objects.create(name="Ducks Owner", user=self.user)
        self.team = Team.objects.create(
            full_name="Ducksnorts",
            short_name="Ducksnorts",
            abbreviation="DUK",
            cap_space=CAP,
            mlb_payroll=PAYROLL,
            contract_salary=PAYROLL,
            cash=CASH,
        )
        self.team.owners.add(self.owner)
        Season.objects.create(year=settings.LEAGUE_YEAR, phase=Season.OFFSEASON, is_current=True)
        self.client.force_login(self.user)

    def _player(self, mlb_id, name, roster_40man=True):
        first, last = name.split()
        return Player.objects.create(
            mlb_id=mlb_id,
            name=name,
            first_name=first,
            last_name=last,
            team=self.team,
            roster_40man=roster_40man,
            position="RHP",
            mls_time="13.119",
        )

    def _year(self, player, salary_class, amount, year=None, notes="", buyout=None):
        deal = Contract.objects.create(
            player=player,
            team=self.team,
            total_years=1,
            total_amount=amount,
            notes=notes,
            buyout_amount=buyout,
            can_buyout=bool(buyout),
        )
        filed = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR if year is None else year,
            amount=amount,
            salary_class=salary_class,
        )
        return deal, filed

    def test_vesting_words_are_not_guessed(self):
        self.assertIsNone(vest_result(GRATEROL_TERMS))
        self.assertIsNone(vest_result("Vests with 50 IP"))
        self.assertIsNone(vest_result(""))
        self.assertIsNone(vest_result(None))
        self.assertEqual(vest_result("Did not vest"), MISSED)
        self.assertEqual(vest_result("has not vested"), MISSED)
        self.assertEqual(vest_result("vesting not met"), MISSED)
        self.assertEqual(vest_result("Vested."), MET)
        self.assertEqual(vest_result("parameters met"), MET)

    def test_exercising_a_club_option_locks_that_year_as_salary(self):
        arm = self._player("607455", "Club Arm")
        deal, year = self._year(arm, CLUB_OPTION, OPTION, buyout=BUYOUT)
        menu = self.client.get("/transactions/form/")
        self.assertContains(menu, 'href="/transactions/form/step2/?type=exercise_option"')
        page = self.client.get("/transactions/form/step2/?type=exercise_option")
        self.assertContains(page, "The option year becomes guaranteed salary.")
        self.assertContains(page, "The buyout is not charged.")

        posted = self.client.post(
            "/transactions/form/step2/?type=exercise_option",
            {"team": str(self.team.id), "player": arm.mlb_id, "notes": ""},
            follow=True,
        )
        self.assertEqual(posted.status_code, 200, posted.content[:800])
        self.assertContains(posted, "The option year is locked as his salary.")
        year.refresh_from_db()
        arm.refresh_from_db()
        deal.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(year.salary_class, GUARANTEED)
        self.assertEqual(year.amount, OPTION)
        self.assertFalse(year.declined)
        self.assertEqual(arm.team_id, self.team.id)
        self.assertTrue(arm.roster_40man)
        self.assertEqual(self.team.cap_space, CAP)
        self.assertEqual(self.team.mlb_payroll, PAYROLL)
        self.assertEqual(self.team.cash, CASH)
        self.assertEqual(deal.buyout_amount, BUYOUT)

    def test_an_unmarked_vest_stays_vesting_and_cannot_be_filed(self):
        graterol = self._player("660813", "Brusdar Graterol")
        _deal, year = self._year(graterol, VESTING_OPTION, OPTION, notes=GRATEROL_TERMS, buyout=BUYOUT)
        from npl.transactions.vesting import club_option_player_ids

        self.assertNotIn(graterol.mlb_id, set(club_option_player_ids(self.team)))
        for code in ("decline_option", "exercise_option"):
            with self.assertRaises(TransactionError) as blocked:
                create_proposal(
                    user=self.user,
                    team=self.team,
                    code=code,
                    assets=[{"asset_type": "player", "player": graterol}],
                )
            self.assertIn("vesting terms are not marked", str(blocked.exception))
        year.refresh_from_db()
        graterol.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(year.salary_class, VESTING_OPTION)
        self.assertEqual(year.amount, OPTION)
        self.assertFalse(year.declined)
        self.assertEqual(graterol.team_id, self.team.id)
        self.assertEqual(self.team.cash, CASH)

    def test_a_missed_vest_becomes_a_club_option_and_can_be_declined(self):
        arm = self._player("660814", "Missed Vest")
        deal, year = self._year(arm, VESTING_OPTION, OPTION, notes="Did not vest", buyout=BUYOUT)
        seed_books(self.team, PAYROLL, CAP)
        posted = create_proposal(
            user=self.user,
            team=self.team,
            code="decline_option",
            assets=[{"asset_type": "player", "player": arm}],
        )
        self.assertEqual(posted.status, "executed")
        year.refresh_from_db()
        arm.refresh_from_db()
        deal.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(year.salary_class, CLUB_OPTION)
        self.assertTrue(year.declined)
        self.assertEqual(year.amount, OPTION)
        self.assertIsNone(arm.team_id)
        self.assertEqual(self.team.cap_space, CAP + OPTION)
        self.assertEqual(self.team.mlb_payroll, PAYROLL - OPTION)
        self.assertEqual(self.team.cash, CASH - BUYOUT)
        self.assertEqual(deal.buyout_amount, BUYOUT)

    def test_a_missed_vest_can_be_exercised_and_locks_the_salary(self):
        arm = self._player("660815", "Exercised Vest")
        _deal, year = self._year(arm, VESTING_OPTION, OPTION, notes="did not vest", buyout=BUYOUT)
        create_proposal(
            user=self.user,
            team=self.team,
            code="exercise_option",
            assets=[{"asset_type": "player", "player": arm}],
        )
        year.refresh_from_db()
        arm.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(year.salary_class, GUARANTEED)
        self.assertEqual(year.amount, OPTION)
        self.assertFalse(year.declined)
        self.assertEqual(arm.team_id, self.team.id)
        self.assertEqual(self.team.cash, CASH)
        self.assertEqual(self.team.cap_space, CAP)

    def test_a_met_vest_locks_as_salary_without_a_filing(self):
        arm = self._player("660816", "Met Vest")
        _deal, year = self._year(arm, VESTING_OPTION, OPTION, notes="Vested")
        out = StringIO()
        with (
            patch("npl.utils.get_sheet_grid", side_effect=AssertionError("sheet")),
            patch("npl.utils.get_sheet", side_effect=AssertionError("sheet")),
        ):
            call_command("settle_vesting", stdout=out)
        self.assertIn(f"Met Vest {settings.LEAGUE_YEAR} — locked as salary", out.getvalue())
        year.refresh_from_db()
        arm.refresh_from_db()
        self.assertEqual(year.salary_class, GUARANTEED)
        self.assertEqual(year.amount, OPTION)
        self.assertEqual(arm.team_id, self.team.id)
        with self.assertRaises(TransactionError):
            create_proposal(
                user=self.user,
                team=self.team,
                code="decline_option",
                assets=[{"asset_type": "player", "player": arm}],
            )
        year.refresh_from_db()
        self.assertEqual(year.salary_class, GUARANTEED)
        self.assertFalse(year.declined)

        again = StringIO()
        call_command("settle_vesting", stdout=again)
        self.assertIn("No vesting year has a marked result.", again.getvalue())

    def test_filing_against_a_met_vest_locks_it_and_does_not_decline_it(self):
        arm = self._player("660820", "Already Vested")
        _deal, year = self._year(arm, VESTING_OPTION, OPTION, notes="Vested", buyout=BUYOUT)
        with self.assertRaises(TransactionError) as blocked:
            create_proposal(
                user=self.user,
                team=self.team,
                code="decline_option",
                assets=[{"asset_type": "player", "player": arm}],
            )
        self.assertIn("locked as salary", str(blocked.exception))
        year.refresh_from_db()
        arm.refresh_from_db()
        self.team.refresh_from_db()
        self.assertEqual(year.salary_class, GUARANTEED)
        self.assertEqual(year.amount, OPTION)
        self.assertFalse(year.declined)
        self.assertEqual(arm.team_id, self.team.id)
        self.assertEqual(self.team.cash, CASH)

    def test_a_player_option_is_posted_at_the_sheets_remaining_terms(self):
        self.assertEqual(sum(COLE_YEARS), COLE_REMAINING)
        cole = self._player("543037", "Gerrit Cole")
        deal = Contract.objects.create(
            player=cole,
            team=self.team,
            total_years=3,
            total_amount=COLE_REMAINING,
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR - 1,
            amount=14_298_700,
            salary_class=GUARANTEED,
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=COLE_YEARS[0],
            salary_class=PLAYER_OPTION,
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR + 1,
            amount=COLE_YEARS[1],
            salary_class=GUARANTEED,
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR + 2,
            amount=COLE_YEARS[2],
            salary_class=GUARANTEED,
        )
        before = Player.objects.count()
        sheet = {
            "year": settings.LEAGUE_YEAR,
            "sheet_title": "NPL FREE AGENTS",
            "sections": [
                {
                    "title": f"{settings.LEAGUE_YEAR} MLB FA",
                    "anchor": "mlb-fa",
                    "note": "",
                    "columns": [{"label": "Player"}],
                    "players": [],
                }
            ],
            "error": "",
        }
        with patch("npl.views.free_agents.load_free_agent_sheet", return_value=sheet):
            page = self.client.get("/free-agents/")
        self.assertContains(page, "Player options")
        self.assertContains(page, "Posted with the qualifying-offer free agents.")
        self.assertContains(page, "Gerrit Cole")
        self.assertContains(page, "$61,999,100")
        self.assertContains(page, "Ducksnorts")
        mlb = page.content.decode().split("Player options", 1)[1]
        self.assertIn(">3<", mlb)
        cole.refresh_from_db()
        self.assertEqual(cole.team_id, self.team.id)
        self.assertEqual(Player.objects.count(), before)

        with self.assertRaises(TransactionError) as declined:
            create_proposal(
                user=self.user,
                team=self.team,
                code="decline_option",
                assets=[{"asset_type": "player", "player": cole}],
            )
        self.assertIn("does not decline it", str(declined.exception))
        with self.assertRaises(TransactionError) as exercised:
            create_proposal(
                user=self.user,
                team=self.team,
                code="exercise_option",
                assets=[{"asset_type": "player", "player": cole}],
            )
        self.assertIn("does not exercise it", str(exercised.exception))
        cole.refresh_from_db()
        self.assertEqual(cole.team_id, self.team.id)
        option = ContractYear.objects.get(contract=deal, year=settings.LEAGUE_YEAR)
        self.assertEqual(option.salary_class, PLAYER_OPTION)
        self.assertFalse(option.declined)

    def test_a_second_option_year_does_not_debit_the_buyout_again(self):
        arm = self._player("660817", "Two Options")
        deal = Contract.objects.create(
            player=arm,
            team=self.team,
            total_years=3,
            total_amount=OPTION * 2,
            buyout_amount=BUYOUT,
            can_buyout=True,
        )
        first = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR,
            amount=OPTION,
            salary_class=CLUB_OPTION,
        )
        second = ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR + 1,
            amount=OPTION,
            salary_class=CLUB_OPTION,
        )
        ContractYear.objects.create(
            contract=deal,
            year=settings.LEAGUE_YEAR + 2,
            amount=1_000_000,
            salary_class=GUARANTEED,
        )
        seed_books(self.team, PAYROLL, CAP)
        create_proposal(
            user=self.user,
            team=self.team,
            code="decline_option",
            assets=[{"asset_type": "player", "player": arm}],
        )
        create_proposal(
            user=self.user,
            team=self.team,
            code="decline_option",
            assets=[{"asset_type": "player", "player": arm}],
        )
        first.refresh_from_db()
        second.refresh_from_db()
        arm.refresh_from_db()
        self.team.refresh_from_db()
        self.assertTrue(first.declined)
        self.assertTrue(second.declined)
        self.assertEqual(arm.team_id, self.team.id)
        self.assertEqual(self.team.cash, CASH - BUYOUT)
        self.assertEqual(self.team.cap_space, CAP + OPTION)

    def test_a_buyout_the_club_cannot_cover_is_refused(self):
        self.team.cash = 100
        self.team.save(update_fields=["cash"])
        arm = self._player("660818", "Short Cash")
        _deal, year = self._year(arm, CLUB_OPTION, OPTION, buyout=BUYOUT)
        with self.assertRaises(TransactionError) as blocked:
            create_proposal(
                user=self.user,
                team=self.team,
                code="decline_option",
                assets=[{"asset_type": "player", "player": arm}],
            )
        self.assertIn("short of cash", str(blocked.exception))
        year.refresh_from_db()
        arm.refresh_from_db()
        self.team.refresh_from_db()
        self.assertFalse(year.declined)
        self.assertEqual(arm.team_id, self.team.id)
        self.assertEqual(self.team.cash, 100)

    def test_a_blank_cash_balance_records_the_buyout_debit(self):
        self.team.cash = None
        self.team.save(update_fields=["cash"])
        arm = self._player("660819", "Blank Cash")
        self._year(arm, CLUB_OPTION, OPTION, buyout=BUYOUT)
        create_proposal(
            user=self.user,
            team=self.team,
            code="decline_option",
            assets=[{"asset_type": "player", "player": arm}],
        )
        self.team.refresh_from_db()
        self.assertEqual(self.team.cash, -BUYOUT)
