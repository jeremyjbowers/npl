# NPL MCP

Agents can look up rosters, roster limits, players, draft picks, trades, the transaction ledger, open auctions, club finances, and your wishlist. A read-write key can also file a club move on this same server.

A nontender, an option, a recall, a release, an injured-list placement, a purchase, an in-limbo assignment, and a restricted-list placement post when the club files them, and the roster updates then. A trade, a signing, and a waiver wait for the league office. An MLB signing does not post on its own. Draft selections and auction bids are not tools. A read-only key can look up the kinds, the proposals, and the open waivers, and it cannot file.

Works with Claude, Codex, GitHub Copilot, Cursor, and any other client that speaks MCP.

## How it works

1. The site serves MCP at `https://YOUR-HOST/mcp` (Streamable HTTP).
2. You authenticate with a long-lived owner API key in the `Authorization: Bearer npl_…` header.
3. The client stores the URL and the key. There is no OAuth step.

The same key works on the JSON API under `/api/mcp/v1/…` if you want to curl the data without MCP. `/api/mcp/v1/` works on the ordinary WSGI site. Remote MCP clients need the ASGI app so `/mcp` is mounted.

## Generate or revoke a key

Sign in and open **API keys** (`/my/api-keys/`).

- **Generate key** creates a read key or a read-write key. A read-write key is the one an agent uses to file a move. The secret stays on that page, so you can copy it later. Only you can see your keys.
- **Revoke** turns a key off. A revoked key cannot call the API. The row stays so you can tell which agent you turned off.

A commissioner can also mint one from the shell:

```bash
export DJANGO_SETTINGS_MODULE=config.do_app_platform.settings
django-admin create_owner_api_token --list-owners
django-admin create_owner_api_token --email OWNER@EMAIL --label "claude" --scope read
```

Send the `npl_…` value privately. The owner can also read it on `/my/api-keys/`.

## Owner setup

```json
{
  "mcpServers": {
    "npl": {
      "url": "https://YOUR-NPL-HOST/mcp",
      "headers": {
        "Authorization": "Bearer npl_YOUR_TOKEN_HERE"
      }
    }
  }
}
```

| Client | Where this usually goes |
| --- | --- |
| Claude | Settings → Developer / MCP connectors |
| Codex | Remote MCP server settings |
| GitHub Copilot | MCP / agent tools |
| Cursor | Settings → MCP → `mcp.json` |

Look for a remote MCP URL plus a headers or Authorization field.

### Sanity check

```bash
curl -s -H "Authorization: Bearer npl_YOUR_TOKEN" \
  https://YOUR-NPL-HOST/mcp/health

curl -s -H "Authorization: Bearer npl_YOUR_TOKEN" \
  https://YOUR-NPL-HOST/api/mcp/v1/season/
```

`X-NPL-Token: npl_…` is accepted as well as the Authorization header.

## Optional stdio bridge

Use this only when a client cannot do remote HTTPS MCP. It calls the same JSON API.

```json
{
  "mcpServers": {
    "npl": {
      "command": "django-admin",
      "args": ["mcp_serve"],
      "env": {
        "DJANGO_SETTINGS_MODULE": "config.dev.settings",
        "NPL_API_URL": "https://YOUR-NPL-HOST",
        "NPL_API_TOKEN": "npl_YOUR_TOKEN_HERE"
      }
    }
  }
}
```

## Tools

| Tool | Purpose |
| --- | --- |
| `get_season_context` | Season, phase, cap, and your club |
| `list_teams` | Clubs, division, owners, payroll, cap space, cash, IFA |
| `get_team_roster` | Roster sections used on the team page. Omit the abbreviation for your club |
| `get_roster_compliance` | 40-man and 85-man counts against the limits |
| `search_players` | Name, position, owned, club, level, 30-man and 40-man flags. `sort=war` ranks by full-season MLB WAR. `offset` pages past the limit |
| `list_free_agents` | Unowned players, best full-season MLB WAR first. `offset` reads the next page |
| `get_player` | One player: contract, WAR, club-split sim lines, and the NPL clubs he has been on |
| `list_draft_picks` | Picks by year, season, type, or club. `held=true` is picks not yet used |
| `list_pick_inventory` | Unused draft picks grouped by the club that holds them |
| `list_trades` | Trades, with the players, draft picks, and cash each club received |
| `list_transactions` | Posted ledger rows, with club names, draft-pick text, and cash |
| `get_my_wishlist` | Your ranks, tiers, notes, and tags |
| `list_auctions` | Open auctions. Other clubs' bids stay hidden |
| `list_team_ledger` | Contract payroll lines, plus cash and IFA adjustments |
| `list_transaction_kinds` | Moves a club can file. Drafts and auction bids are omitted |
| `list_transaction_proposals` | Proposals your club filed or still has to answer. Not the posted ledger |
| `get_transaction_proposal` | One proposal, including the pieces and who has agreed |
| `create_transaction_proposal` | File a nontender, trade, send-down, call-up, release, injured-list move, signing, or waiver request |
| `agree_transaction` | Agree to a proposal waiting on your club |
| `decline_transaction` | Decline a proposal waiting on your club |
| `withdraw_transaction` | Take back a proposal your club filed |
| `list_open_waivers` | Open waivers. This is not an auction |
| `claim_waiver` | Claim a player on an open waiver |
| `staff_amnesty_player` | League staff only. Contract amnesty for a new owner: previews by default, posts with `dry_run=false` |
| `staff_list_roster_status_problems` | League staff only. Players in between roster sections, with a suggested fix |
| `staff_set_roster_status` | League staff only. Move players into one roster section: previews by default, applies with `dry_run=false` |
| `staff_list_roster_corrections` | League staff only. Roster fixes made so far, with who made them |
| `staff_list_models` | League staff only. Every model the generic record tools reach, with row counts and cautions |
| `staff_describe_model` | League staff only. A model's fields, types, choices, and which are writable |
| `staff_search_objects` | League staff only. Find records of any model with Django lookups or text search |
| `staff_get_object` | League staff only. One record by primary key |
| `staff_create_object` / `staff_update_object` / `staff_delete_object` | League staff only. Edit any record like the Django admin: previews by default, saves with `dry_run=false` |
| `staff_list_job_commands` | League staff only. Management commands the scheduler can run, with help text |
| `staff_list_jobs` / `staff_get_job` | League staff only. Scheduled jobs, next run, last status and error; one job with its latest runs |
| `staff_list_job_runs` / `staff_get_job_run` | League staff only. Run logs (kept 7 days), and one log in full |
| `staff_schedule_job` | League staff only. Create a one-off (`run_at`, `in_minutes`) or recurring (`cron`) job: previews by default |
| `staff_update_job` | League staff only. Change, pause (`enabled: false`), resume, or reschedule a job: previews by default |
| `staff_run_job_now` | League staff only. Queue a job for the worker's next tick: previews by default |
| `staff_delete_job` | League staff only. Delete a job and its logs: previews by default |

`list_teams` includes `owners` on each club. The same list is on every team object. Each owner is `{"id": <Owner id>, "name": "<name>"}`. `id` is the Owner primary key.

`create_transaction_proposal` acts as the owner of the key. `option_minors` sends a player down. `recall_option` calls him up. `non_tender` nontenders him. Omit `team` when the account owns one club, and pass an abbreviation when it owns more than one. `player` is the mlb_id for a one-player move. A trade passes `counterparty` as the other club's abbreviation. A deal with several pieces passes `assets`, and each piece's `from_team` and `to_team` is an abbreviation or an id. `list_transactions` is the posted ledger. `list_transaction_proposals` is what has been filed and not yet posted.

WAR on a player is his full MLB season. It is not the portion he played for one NPL club. `npl_lines` are the simulated counting stats already split by NPL club. `get_player` lists the clubs and the dates. The service does not prorate MLB WAR across those stints.

`forty_man` counts a player on the 40-man who is not on the end-of-season IL or the foreign list. `reserve` is the 85-man count: everyone except the end-of-season IL, the foreign list, and retired players.

### Staff tools

Tools named `staff_` refuse any key whose user is not staff (`is_staff`). A write also needs a read-write key. They are served on the site's `/mcp` only, not by the stdio bridge.

`staff_amnesty_player` takes `player` (mlb_id) and an optional `team` (his current club by default). With `dry_run=true`, the default, it shows the contract years that would be voided and the club's cap space before and after. With `dry_run=false` it files a Contract Amnesty and posts it: he leaves the club as a free agent, his contract years from the current league year on are deleted (in the offseason that is the coming season, so seasons already played stay), and there is no termination pay, buyout, or cash charge. A sheet reload replays it, so a rebuilt contract is voided again. Carried salary another club owes on him is not touched. Clubs can no longer file a Contract Amnesty themselves.

`staff_list_roster_status_problems` lists owned players the site shows in between. In the offseason every player is on the 40-man or in the minors (assigned outright, non-roster, Double-A, or Single-A), so a player still on option or on the end-of-season IL is listed with `suggested_status: "mlb"`. In any phase it also lists a player in Triple-A with no assignment, in two sections, or in none; those have no suggestion. Pass `team` for one club.

`staff_set_roster_status` takes `mlb_ids` (one or more) and one `status`: `mlb` (40-man), `option`, `il_7`, `il_56`, `il_eos`, `outrighted`, `nonroster`, `double_a`, or `single_a`. With `dry_run=true`, the default, it shows the flags that would change and the club's 40-man and 85-man counts before and after. With `dry_run=false` it saves the player and a `RosterCorrection` row (also in the admin). A correction is not a transaction: nothing posts to the ledger, no option year is spent, no waiver opens, and `has_been_outright` is not set. A sheet reload does not undo it, because `reload_sheets` and `reapply_executed_moves` replay corrections in time order with posted filings, skipping a player who has since changed clubs. Players on the restricted, foreign, or retired list are refused; file those moves instead.

The generic record tools (`staff_list_models`, `staff_describe_model`, `staff_search_objects`, `staff_get_object`, `staff_create_object`, `staff_update_object`, `staff_delete_object`) are the MCP version of the Django admin, for edge cases no purpose-built tool covers. They reach every model in the `npl` and `users` apps. `model` is a name such as `Player`, `contractyear`, or `npl.player`. Filters are Django lookups (`{"team__abbreviation": "DUR"}`). A foreign key reads and writes as the related row's key (`id`, or `mlb_id` for a player). A create, update, or delete runs the model's `full_clean()`, then the admin's `save_model()` or `delete_model()` (so admin-side logic runs: a one-off `ScheduledJob` gets its `next_run`, a `Transaction` edit with a note writes its `TransactionEdit`), inside a transaction; with `dry_run=true`, the default, it rolls back, so the preview shows the exact changes, including every row a delete cascades to (`by_model`) or unlinks (`links_cleared`). With `dry_run=false` it commits and logs an entry in the admin history (and a django-reversion revision for versioned models). A write changes only the row: it does not post, undo, or replay a league move, and each model's `caution` says where a sheet reload or the books depend on it. Password hashes and API key hashes and secrets are never returned, written, filtered on, or sorted by. Account privileges (`is_staff`, `is_superuser`, groups, permissions, `last_login`) can't be changed, accounts can't be created or deleted (set `is_active` false), and an API key can only be revoked (`active`, `revoked_at`).

The scheduler tools drive the same engine as the admin's Scheduled jobs page; the worker (`bin/run_scheduled_jobs.sh`) checks for due jobs every 60 seconds. `staff_schedule_job` takes a `command` from `staff_list_job_commands` and its `args` as on the command line, plus `run_at` (ISO time; no offset means the site timezone, Eastern; `now` for the next tick) or `in_minutes` for a one-off, or `cron` (five fields, site timezone) for a recurring job. Saves go through the admin's `save_model`, so `next_run` is set the same way. Every write previews until `dry_run=false`, which needs a read-write key, and is logged in the admin history. A running job can't be changed, queued, or deleted. Pause with `staff_update_job` `enabled: false` to keep the logs; delete removes them.

## Deploy

`/mcp` is ASGI. Point the process at:

```bash
uvicorn config.do_app_platform.asgi:application --host 0.0.0.0 --port 8080
```

Locally:

```bash
uvicorn config.dev.asgi:application --host 127.0.0.1 --port 8000
```
