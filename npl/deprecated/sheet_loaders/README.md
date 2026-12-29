# Retired sheet loaders

These management commands loaded league data from the Google sheets
(the roster workbook, the league sheet, and the club books) over the
site's database. The site is now the source of truth for rosters,
contracts, cash, transactions, teams and owners, so they are retired.

They live here, outside `npl/management/commands`, so Django does not
find them: `manage.py <name>`, `call_command`, and the job scheduler
all refuse them as unknown commands. They are kept for reference only.

| Command | What it overwrote |
| --- | --- |
| `reload_sheets` | Ran the loaders below in a row (the old hourly "Reload roster workbook" job) |
| `initial_load_teams` | Teams, divisions and owners from the roster workbook's Key tab |
| `initial_load_npl_roster_sheet` | Every club's roster and roster flags from the team tabs |
| `initial_load_contracts` | Contracts, cash, and the club ledger (it deleted every ledger line) |
| `initial_load_transactions` | Archived transactions from the league sheet's transaction tabs |
| `initial_load_fa` | Free agents, waivers and opt-outs from the league sheet |
| `initial_load_users` | Owner accounts from the Team Owners tab |
| `load_roster_managers` | Owner accounts from the team tabs' manager lines |
| `restore_roster_service` | MLS and options from the team tabs and the Service Time tab |
| `add_skipped_option_years` | Option years from the team tabs |

Still in use, and not here: `load_rule4_picks` (the Rule 4 draft picks
sheet is still the authority for pick ownership and slots), the auction
sheet tools, and the parsers in `npl/sheetload.py` that other code
imports. The row parser for the old transaction tabs moved to
`npl/transactions/sheet_rows.py`, since the director audit still reads
a saved copy of those tabs.

Do not move one of these back to run it once. It will write the sheet
over moves that have posted on the site.
