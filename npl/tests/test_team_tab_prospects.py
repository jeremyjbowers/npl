"""A team tab can include prospects without a salary."""

from django.test import SimpleTestCase

from npl.sheetload import parse_team_sheet


def _team_tab():
    return [
        ["", "", "", "", "", "", "MLS", "OPT", "STA", "2027", "BUYOUT"],
        ["1", "Carrigg, Cole", "1703", "694249", "OF", "COL", "0.104", "3", "", "$760,000", ""],
        ["1", "Wells, Tyler", "128", "669330", "P", "BAL", "5.135", "99", "", "$780,000", ""],
        ["1", "Suarez, Albert", "4026", "544150", "P", "BAL", "3.059", "0", "", "$760,000", ""],
        ["1", "Repurchase, Guy", "9", "111111", "OF", "COL", "", "", "", "$700,000", ""],
        ["-", "Nimmala, Arjun", "619", "805796", "SS", "TOR", "2028", "", "", ""],
        ["-", "Outright, Kid", "620", "805797", "SS", "TOR", "2029", "1", "OR", ""],
        ["1", "Released, Guy", "77", "333333", "OF", "COL", "1.000", "3", "", "$700,000", ""],
        ["1", "Nobody, New", "78", "444444", "OF", "COL", "2.000", "3", "", "$700,000", ""],
    ]


class TeamTabProspectTests(SimpleTestCase):
    def test_a_prospect_without_a_salary_is_on_the_service_repair_only(self):
        skipped = [row["name"] for row in parse_team_sheet(_team_tab())["players"]]
        included = [
            row["name"]
            for row in parse_team_sheet(_team_tab(), include_without_contract=True)["players"]
        ]
        self.assertNotIn("Nimmala, Arjun", skipped)
        self.assertIn("Nimmala, Arjun", included)
        self.assertIn("Carrigg, Cole", skipped)
