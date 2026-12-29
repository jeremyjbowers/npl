"""FastMCP tools shared by the HTTPS server and the stdio bridge."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

from npl.mcp_app import filings, roster_status, services, staff, staff_jobs, staff_records
from npl.mcp_app.db import db_sync
from npl.mcp_app.context import get_current_owner, require_current_owner


INSTRUCTIONS = (
    "Read-only National Pastime League tools for rosters, cap and cash, "
    "auctions, drafts, trades, and wishlists. list_teams includes each club's "
    "owners as id and name. list_trades returns the players, "
    "draft picks, and cash each club received, with club names. "
    "list_transactions includes team_name, acquiring_team_name, draft_pick, and cash. "
    "list_pick_inventory is the unused draft picks. list_team_ledger includes "
    "contract payroll_lines plus cash and IFA adjustments. list_free_agents ranks "
    "unowned players by full-season MLB WAR and pages with offset. That WAR is the "
    "whole MLB season, not the portion with one NPL club. npl_lines are the "
    "club-split sim stats. get_player lists the NPL clubs he has been on. "
    "forty_man is the 40-man count (roster_40man, excluding the end-of-season IL "
    "and the foreign list). reserve is the 85-man count (everyone except "
    "end-of-season IL, foreign, and retired). A read-write key files club "
    "moves with create_transaction_proposal: a nontender (non_tender), a trade, "
    "sending a player down (option_minors), calling a player up (recall_option), "
    "a release, an injured-list move, a signing, or a waiver claim. Pass player "
    "as the mlb_id. Omit team when the account owns one club. A trade needs "
    "counterparty, the other club's abbreviation. Draft selections and auction "
    "bids are not on this server. A nontender, option, recall, release, "
    "injured-list placement, purchase, in-limbo assignment, and restricted-list "
    "placement update the roster when filed. A decline option posts when filed "
    "and marks the option year declined. That amount is not his salary. He comes "
    "off the roster unless a later guaranteed year still binds him. His contract's "
    "buyout is debited from cash once, as a cash ledger line naming him and the "
    "filing. A trade, a signing, and a waiver wait for the league office. An MLB "
    "signing does not post on its own. "
    "agree_transaction, decline_transaction, "
    "and withdraw_transaction answer a proposal. claim_waiver claims an open "
    "waiver and is not an auction bid. nominate_free_agent and place_auction_bid "
    "run offseason and IFA auctions (open bidding: a bid is your maximum and can only go up). "
    "A read-only key can look these up and "
    "cannot file. list_transaction_proposals is what has been filed. "
    "list_transactions is the posted ledger. "
    "Tools named staff_ are for league staff only and refuse any other key. "
    "staff_list_models, staff_describe_model, staff_search_objects, staff_get_object, "
    "staff_create_object, staff_update_object, and staff_delete_object read and edit "
    "any record, like the Django admin; writes preview until dry_run is false. "
    "staff_list_job_commands, staff_list_jobs, staff_get_job, staff_schedule_job, "
    "staff_update_job, staff_run_job_now, staff_delete_job, staff_list_job_runs, and "
    "staff_get_job_run drive the scheduled job engine; writes preview until dry_run is false."
)


def _dump(data: Any) -> str:
    return json.dumps(data, indent=2, default=str)


def _http_get(path: str, params: dict | None = None) -> Any:
    base = (os.environ.get("NPL_API_URL") or "").rstrip("/")
    token = os.environ.get("NPL_API_TOKEN") or ""
    if not base or not token:
        raise RuntimeError("Stdio mode requires NPL_API_URL and NPL_API_TOKEN")
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=60.0) as client:
        response = client.get(f"{base}{path}", params=params or {}, headers=headers)
        if response.status_code == 401:
            raise RuntimeError("NPL API token rejected (401)")
        response.raise_for_status()
        return response.json()


def _http_send(method: str, path: str, body: dict | None = None) -> Any:
    base = (os.environ.get("NPL_API_URL") or "").rstrip("/")
    token = os.environ.get("NPL_API_TOKEN") or ""
    if not base or not token:
        raise RuntimeError("Stdio mode requires NPL_API_URL and NPL_API_TOKEN")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    kwargs: dict[str, Any] = {"headers": headers}
    if body is not None:
        headers["Content-Type"] = "application/json"
        kwargs["content"] = json.dumps(body).encode()
    with httpx.Client(timeout=60.0) as client:
        response = client.request(method, f"{base}{path}", **kwargs)
    if response.status_code == 401:
        raise RuntimeError("NPL API token rejected (401)")
    if response.status_code >= 400:
        detail = ""
        try:
            payload = response.json()
            detail = payload.get("error") or payload.get("detail") or ""
        except ValueError:
            detail = response.text
        raise RuntimeError(detail or f"NPL API {response.status_code}")
    if not response.content:
        return {"ok": True}
    return response.json()


def _remote_result(fn) -> str:
    try:
        return _dump(fn())
    except Exception as exc:
        return _dump({"error": str(exc)})


def _params(values: dict) -> dict:
    return {key: value for key, value in values.items() if value is not None and value != ""}


def build_mcp(*, mode: str = "local") -> FastMCP:
    """mode=local uses the Django ORM. mode=remote calls NPL_API_URL."""
    mcp = FastMCP("npl", instructions=INSTRUCTIONS)
    if mode == "remote":
        _register_remote_tools(mcp)
    else:
        _register_local_tools(mcp)
    return mcp


def _register_local_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def get_season_context() -> str:
        """Current NPL season, phase, cap, and the authenticated owner's team."""
        owner = get_current_owner()
        data = await db_sync(services.get_season_context, owner=owner)
        return _dump(data)

    @mcp.tool()
    async def list_teams() -> str:
        """List NPL clubs with division, owners, payroll, cap space, cash, and IFA pool. owners is id and name for each Owner."""
        data = await db_sync(services.list_teams)
        return _dump(data)

    @mcp.tool()
    async def get_team_roster(abbreviation: str | None = None) -> str:
        """Roster sections for one club. Omit abbreviation to use your club. WAR is the full MLB season. npl_lines are the club-split sim stats."""
        owner = get_current_owner()
        data = await db_sync(services.get_team_roster, abbreviation=abbreviation, owner=owner)
        return _dump(data)

    @mcp.tool()
    async def get_roster_compliance(abbreviation: str | None = None) -> str:
        """40-man and 85-man counts against the roster limits, plus any warnings."""
        owner = get_current_owner()
        data = await db_sync(services.get_roster_compliance,
            abbreviation=abbreviation, owner=owner
        )
        return _dump(data)

    @mcp.tool()
    async def search_players(
        name: str | None = None,
        position: str | None = None,
        owned: str | None = None,
        team: str | None = None,
        level: str | None = None,
        roster_40man: str | None = None,
        roster_30man: str | None = None,
        sort: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> str:
        """Search players. sort is name or war. war ranks by full-season MLB WAR. offset pages past the limit. total is the full match count."""
        data = await db_sync(services.search_players,
            name=name,
            position=position,
            owned=owned,
            team=team,
            level=level,
            roster_40man=roster_40man,
            roster_30man=roster_30man,
            sort=sort,
            offset=offset,
            limit=limit,
        )
        return _dump(data)

    @mcp.tool()
    async def list_free_agents(
        name: str | None = None,
        position: str | None = None,
        level: str | None = None,
        pool: str | None = None,
        season: int | None = None,
        sort: str | None = None,
        offset: int = 0,
        limit: int = 200,
    ) -> str:
        """Unowned players ranked by full-season MLB WAR. That WAR is not split by NPL club. Pass offset for the next page. pool is mlb_current, milb_current, mlb_prior, or milb_prior."""
        data = await db_sync(services.list_free_agents,
            name=name,
            position=position,
            level=level,
            pool=pool,
            season=season,
            sort=sort,
            offset=offset,
            limit=limit,
        )
        return _dump(data)

    @mcp.tool()
    async def get_player(mlb_id: str) -> str:
        """One player: contract, full-season MLB WAR, club-split sim lines, and the NPL clubs he has been on."""
        data = await db_sync(services.get_player, mlb_id)
        return _dump(data)

    @mcp.tool()
    async def list_draft_picks(
        team: str | None = None,
        year: str | None = None,
        season: str | None = None,
        draft_type: str | None = None,
        original_team: str | None = None,
        held: str | None = None,
        limit: int = 500,
    ) -> str:
        """List draft picks. draft_type rule4 is the Rule 4 draft (season midseason); open, aa, and balance are older drafts. held=true is picks no player has been taken with. Each pick has an id, a label, and its slot_value from the draft sheet."""
        data = await db_sync(services.list_draft_picks,
            team=team,
            year=year,
            season=season,
            draft_type=draft_type,
            original_team=original_team,
            held=held,
            limit=limit,
        )
        return _dump(data)

    @mcp.tool()
    async def list_pick_inventory(
        team: str | None = None,
        year: str | None = None,
        season: str | None = None,
        draft_type: str | None = None,
        limit: int = 1000,
    ) -> str:
        """Unused draft picks still held by clubs, grouped by club name. slot_pool is the slot money of a club's Rule 4 picks in rounds 1-5, the cash they bring at the roster freeze. To trade a pick, pass its id as draft_pick on an asset of create_transaction_proposal."""
        data = await db_sync(services.list_pick_inventory,
            team=team,
            year=year,
            season=season,
            draft_type=draft_type,
            limit=limit,
        )
        return _dump(data)

    @mcp.tool()
    async def list_trades(
        team: str | None = None,
        season: int | None = None,
        limit: int = 200,
    ) -> str:
        """List trades. Each deal includes the players, draft picks, and cash each club received, plus club names."""
        data = await db_sync(services.list_trades, team=team, season=season, limit=limit)
        return _dump(data)

    @mcp.tool()
    async def list_transactions(
        team: str | None = None,
        year: int | None = None,
        limit: int = 200,
    ) -> str:
        """List posted ledger rows, including club names, draft-pick text, and cash."""
        data = await db_sync(services.list_transactions, team=team, year=year, limit=limit)
        return _dump(data)

    @mcp.tool()
    async def get_my_wishlist() -> str:
        """Your club's wishlist, with rank, tier, notes, and tags."""
        owner = require_current_owner()
        data = await db_sync(services.get_my_wishlist, owner)
        return _dump(data)

    @mcp.tool()
    async def list_auctions() -> str:
        """Open and upcoming auctions. Other clubs' bids and identities stay hidden. my_bid is your club's bid (your maximum in an open auction). Open offseason and IFA auctions also show the current price, next_minimum, bid_count and whether you lead."""
        owner = get_current_owner()
        data = await db_sync(services.list_auctions, owner=owner)
        return _dump(data)

    @mcp.tool()
    async def list_team_ledger(
        abbreviation: str | None = None,
        year: int | None = None,
        book: str | None = None,
    ) -> str:
        """Cash and IFA adjustments plus payroll_lines, the contract salary of each player. book is payroll, cash, or ifa. Omit abbreviation for your club."""
        owner = get_current_owner()
        data = await db_sync(services.list_team_ledger,
            abbreviation=abbreviation, owner=owner, year=year, book=book
        )
        return _dump(data)

    _register_filing_tools(mcp, remote=False)
    _register_staff_tools(mcp)


def _register_remote_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    def get_season_context() -> str:
        """Current NPL season, phase, cap, and the authenticated owner's team."""
        return _dump(_http_get("/api/mcp/v1/season/"))

    @mcp.tool()
    def list_teams() -> str:
        """List NPL clubs with division, owners, payroll, cap space, cash, and IFA pool. owners is id and name for each Owner."""
        return _dump(_http_get("/api/mcp/v1/teams/"))

    @mcp.tool()
    def get_team_roster(abbreviation: str | None = None) -> str:
        """Roster sections for one club. Omit abbreviation to use your club. WAR is the full MLB season. npl_lines are the club-split sim stats."""
        if abbreviation:
            return _dump(_http_get(f"/api/mcp/v1/teams/{abbreviation}/roster/"))
        return _dump(_http_get("/api/mcp/v1/roster/"))

    @mcp.tool()
    def get_roster_compliance(abbreviation: str | None = None) -> str:
        """40-man and 85-man counts against the roster limits."""
        if abbreviation:
            return _dump(_http_get(f"/api/mcp/v1/teams/{abbreviation}/compliance/"))
        return _dump(_http_get("/api/mcp/v1/compliance/"))

    @mcp.tool()
    def search_players(
        name: str | None = None,
        position: str | None = None,
        owned: str | None = None,
        team: str | None = None,
        level: str | None = None,
        roster_40man: str | None = None,
        roster_30man: str | None = None,
        sort: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> str:
        """Search players. sort is name or war. offset pages past the limit."""
        params = _params(
            {
                "name": name,
                "position": position,
                "owned": owned,
                "team": team,
                "level": level,
                "roster_40man": roster_40man,
                "roster_30man": roster_30man,
                "sort": sort,
                "offset": offset,
                "limit": limit,
            }
        )
        return _dump(_http_get("/api/mcp/v1/players/search/", params=params))

    @mcp.tool()
    def list_free_agents(
        name: str | None = None,
        position: str | None = None,
        level: str | None = None,
        pool: str | None = None,
        season: int | None = None,
        sort: str | None = None,
        offset: int = 0,
        limit: int = 200,
    ) -> str:
        """Unowned players ranked by full-season MLB WAR. Pass offset for the next page."""
        params = _params(
            {
                "name": name,
                "position": position,
                "level": level,
                "pool": pool,
                "season": season,
                "sort": sort,
                "offset": offset,
                "limit": limit,
            }
        )
        return _dump(_http_get("/api/mcp/v1/free-agents/", params=params))

    @mcp.tool()
    def get_player(mlb_id: str) -> str:
        """One player: contract, full-season MLB WAR, club-split sim lines, and NPL club stints."""
        return _dump(_http_get(f"/api/mcp/v1/players/{mlb_id}/"))

    @mcp.tool()
    def list_draft_picks(
        team: str | None = None,
        year: str | None = None,
        season: str | None = None,
        draft_type: str | None = None,
        original_team: str | None = None,
        held: str | None = None,
        limit: int = 500,
    ) -> str:
        """List draft picks. draft_type rule4 is the Rule 4 draft. held=true is picks no player has been taken with. Each pick has an id, a label, and its slot_value from the draft sheet."""
        params = _params(
            {
                "team": team,
                "year": year,
                "season": season,
                "draft_type": draft_type,
                "original_team": original_team,
                "held": held,
                "limit": limit,
            }
        )
        return _dump(_http_get("/api/mcp/v1/draft-picks/", params=params))

    @mcp.tool()
    def list_pick_inventory(
        team: str | None = None,
        year: str | None = None,
        season: str | None = None,
        draft_type: str | None = None,
        limit: int = 1000,
    ) -> str:
        """Unused draft picks still held by clubs, grouped by club name. slot_pool is the slot money of a club's Rule 4 picks in rounds 1-5, the cash they bring at the roster freeze. To trade a pick, pass its id as draft_pick on an asset of create_transaction_proposal."""
        params = _params(
            {
                "team": team,
                "year": year,
                "season": season,
                "draft_type": draft_type,
                "limit": limit,
            }
        )
        return _dump(_http_get("/api/mcp/v1/pick-inventory/", params=params))

    @mcp.tool()
    def list_trades(team: str | None = None, season: int | None = None, limit: int = 200) -> str:
        """List trades. Each deal includes the players, draft picks, and cash each club received, plus club names."""
        params = _params({"team": team, "season": season, "limit": limit})
        return _dump(_http_get("/api/mcp/v1/trades/", params=params))

    @mcp.tool()
    def list_transactions(team: str | None = None, year: int | None = None, limit: int = 200) -> str:
        """List posted ledger rows, including club names, draft-pick text, and cash."""
        params = _params({"team": team, "year": year, "limit": limit})
        return _dump(_http_get("/api/mcp/v1/transactions/", params=params))

    @mcp.tool()
    def get_my_wishlist() -> str:
        """Your club's wishlist, with rank, tier, notes, and tags."""
        return _dump(_http_get("/api/mcp/v1/wishlist/"))

    @mcp.tool()
    def list_auctions() -> str:
        """Open auctions. Other clubs' bid amounts stay hidden."""
        return _dump(_http_get("/api/mcp/v1/auctions/"))

    @mcp.tool()
    def list_team_ledger(
        abbreviation: str | None = None,
        year: int | None = None,
        book: str | None = None,
    ) -> str:
        """Cash and IFA adjustments plus payroll_lines, the contract salary of each player."""
        params = _params({"year": year, "book": book})
        if abbreviation:
            return _dump(_http_get(f"/api/mcp/v1/teams/{abbreviation}/ledger/", params=params))
        return _dump(_http_get("/api/mcp/v1/ledger/", params=params))

    _register_filing_tools(mcp, remote=True)


def _register_filing_tools(mcp: FastMCP, *, remote: bool) -> None:
    if remote:

        @mcp.tool()
        def list_transaction_kinds() -> str:
            """Codes a club can file. Draft selections and auction bids are not listed."""

            def run():
                payload = _http_get("/api/v1/transactions/kinds/?fileable=1")
                return payload

            return _remote_result(run)

        @mcp.tool()
        def list_transaction_proposals() -> str:
            """Proposals your clubs have filed or been asked to agree to. Not the posted ledger."""
            return _remote_result(lambda: _http_get("/api/v1/transactions/proposals/"))

        @mcp.tool()
        def get_transaction_proposal(proposal_id: int) -> str:
            """One proposal your club is party to, including assets and who still has to agree."""
            return _remote_result(
                lambda: _http_get(f"/api/v1/transactions/proposals/{proposal_id}/")
            )

        @mcp.tool()
        def create_transaction_proposal(
            code: str,
            team: str | int | None = None,
            player: str | int | None = None,
            counterparty: str | int | None = None,
            counterparty_teams: list[str | int] | None = None,
            assets: list[dict[str, Any]] | None = None,
            notes: str | None = None,
            effective_date: str | None = None,
            contract_terms: dict[str, Any] | None = None,
            veteran_disposition: str | None = None,
            amount: int | None = None,
        ) -> str:
            """File a move for the key's owner. code is non_tender, trade, option_minors (send down), recall_option (call up), release, an injured-list code, a signing, or a waiver request. player is the mlb_id for a one-player move. Omit team when the account owns one club; otherwise pass an abbreviation. A trade needs counterparty, the other club's abbreviation. assets lists the pieces of a larger trade; from_team and to_team take an abbreviation or an id. A draft pick piece is asset_type draft_pick with draft_pick set to the pick id from list_pick_inventory; its slot value moves with it. Draft selections and auction bids are refused. A nontender, option, recall, release, injured-list placement, purchase, in-limbo assignment, and restricted-list placement update the roster when filed. A decline option posts when filed and marks the option year declined. That amount is not his salary. He comes off the roster unless a later guaranteed year still binds him. The buyout is debited from cash. Exercising a club option locks that year as salary. A trade, a signing, and a waiver wait for the league office. An MLB signing does not post on its own. Needs a read-write key."""

            def run():
                body = filings.proposal_body(
                    code=code,
                    team=team,
                    player=player,
                    counterparty=counterparty,
                    counterparty_teams=counterparty_teams,
                    assets=assets,
                    notes=notes,
                    effective_date=effective_date,
                    contract_terms=contract_terms,
                    veteran_disposition=veteran_disposition,
                    amount=amount,
                )
                return _http_send("POST", "/api/v1/transactions/proposals/", body)

            return _remote_result(run)

        @mcp.tool()
        def agree_transaction(proposal_id: int) -> str:
            """Agree to a proposal waiting on your club. Needs a read-write key. The player stays put until the league office posts the move."""
            return _remote_result(
                lambda: _http_send("POST", f"/api/v1/transactions/proposals/{proposal_id}/agree/", {})
            )

        @mcp.tool()
        def decline_transaction(proposal_id: int) -> str:
            """Decline a proposal waiting on your club. Needs a read-write key."""
            return _remote_result(
                lambda: _http_send(
                    "POST", f"/api/v1/transactions/proposals/{proposal_id}/decline/", {}
                )
            )

        @mcp.tool()
        def withdraw_transaction(proposal_id: int) -> str:
            """Withdraw a proposal your club filed. Needs a read-write key."""
            return _remote_result(
                lambda: _http_send(
                    "POST", f"/api/v1/transactions/proposals/{proposal_id}/withdraw/", {}
                )
            )

        @mcp.tool()
        def list_open_waivers() -> str:
            """Open waivers a club can claim. This is not an auction."""
            return _remote_result(lambda: _http_get("/api/v1/waivers/"))

        @mcp.tool()
        def claim_waiver(
            waiver_id: int,
            notes: str | None = None,
            team: str | int | None = None,
        ) -> str:
            """Claim a player on an open waiver. This is not an auction bid. Needs a read-write key."""

            def run():
                body = {"notes": notes or ""}
                if team not in (None, ""):
                    body["team"] = team
                return _http_send("POST", f"/api/v1/waivers/{waiver_id}/claim/", body)

            return _remote_result(run)

        return

    @mcp.tool()
    async def list_transaction_kinds() -> str:
        """Codes a club can file, including a nontender, a trade, option_minors (send down), and recall_option (call up). Draft selections and auction bids are not listed."""
        return _dump(filings.list_transaction_kinds())

    @mcp.tool()
    async def list_transaction_proposals() -> str:
        """Proposals your clubs have filed or been asked to agree to. This is not the posted ledger."""
        data = await db_sync(filings.list_transaction_proposals)
        return _dump(data)

    @mcp.tool()
    async def get_transaction_proposal(proposal_id: int) -> str:
        """One proposal your club is party to, including assets and who still has to agree."""
        data = await db_sync(filings.get_transaction_proposal, proposal_id)
        return _dump(data)

    @mcp.tool()
    async def create_transaction_proposal(
        code: str,
        team: str | int | None = None,
        player: str | int | None = None,
        counterparty: str | int | None = None,
        counterparty_teams: list[str | int] | None = None,
        assets: list[dict[str, Any]] | None = None,
        notes: str | None = None,
        effective_date: str | None = None,
        contract_terms: dict[str, Any] | None = None,
        veteran_disposition: str | None = None,
        amount: int | None = None,
    ) -> str:
        """File a move for the key's owner. code is non_tender, trade, option_minors (send down), recall_option (call up), release, an injured-list code, a signing, or a waiver request. player is the mlb_id for a one-player move. Omit team when the account owns one club; otherwise pass an abbreviation. A trade needs counterparty, the other club's abbreviation. assets lists the pieces of a larger trade; from_team and to_team take an abbreviation or an id. A draft pick piece is asset_type draft_pick with draft_pick set to the pick id from list_pick_inventory; its slot value moves with it. Draft selections and auction bids are refused. A nontender, option, recall, release, injured-list placement, purchase, in-limbo assignment, and restricted-list placement update the roster when filed. A decline option posts when filed and marks the option year declined. That amount is not his salary. He comes off the roster unless a later guaranteed year still binds him. The buyout is debited from cash. Exercising a club option locks that year as salary. A trade, a signing, and a waiver wait for the league office. An MLB signing does not post on its own. Needs a read-write key."""
        data = await db_sync(filings.create_transaction_proposal,
            code=code,
            team=team,
            player=player,
            counterparty=counterparty,
            counterparty_teams=counterparty_teams,
            assets=assets,
            notes=notes,
            effective_date=effective_date,
            contract_terms=contract_terms,
            veteran_disposition=veteran_disposition,
            amount=amount,
        )
        return _dump(data)

    @mcp.tool()
    async def agree_transaction(proposal_id: int) -> str:
        """Agree to a proposal waiting on your club. Needs a read-write key. The player stays put until the league office posts the move."""
        data = await db_sync(filings.agree_transaction, proposal_id)
        return _dump(data)

    @mcp.tool()
    async def decline_transaction(proposal_id: int) -> str:
        """Decline a proposal waiting on your club. Needs a read-write key."""
        data = await db_sync(filings.decline_transaction, proposal_id)
        return _dump(data)

    @mcp.tool()
    async def withdraw_transaction(proposal_id: int) -> str:
        """Withdraw a proposal your club filed. Needs a read-write key."""
        data = await db_sync(filings.withdraw_transaction, proposal_id)
        return _dump(data)

    @mcp.tool()
    async def list_open_waivers() -> str:
        """Open waivers a club can claim. This is not an auction."""
        data = await db_sync(filings.list_open_waivers)
        return _dump(data)

    @mcp.tool()
    async def claim_waiver(
        waiver_id: int,
        notes: str | None = None,
        team: str | int | None = None,
    ) -> str:
        """Claim a player on an open waiver. This is not an auction bid. Needs a read-write key."""
        data = await db_sync(filings.claim_waiver, waiver_id, notes=notes or "", team=team)
        return _dump(data)

    @mcp.tool()
    async def nominate_free_agent(player: str | int, kind: str = "fa") -> str:
        """Nominate an unowned player for auction. player is the mlb_id. kind is fa (free agent) or ifa. In the offseason he posts the next day at 3 PM ET for open bidding, and if nobody bids your club signs him at the minimum. Needs a read-write key."""
        data = await db_sync(filings.nominate_free_agent, player, kind=kind)
        return _dump(data)

    @mcp.tool()
    async def place_auction_bid(auction_id: int, amount: str) -> str:
        """Bid in an open offseason or IFA auction (see list_auctions). amount is your maximum: whole points from 11, 0.1-9.9 for a minor-league contract when the auction allows it, or whole dollars for IFA. The site bids for you only as high as needed. Bids can be raised, never lowered. Needs a read-write key."""
        data = await db_sync(filings.place_auction_bid, auction_id, amount)
        return _dump(data)


def _register_staff_tools(mcp: FastMCP) -> None:
    """League-office tools. Each call checks that the key's user is staff.

    Served by the site's /mcp only. The stdio bridge does not list them.
    """

    @mcp.tool()
    async def staff_amnesty_player(
        player: str | int,
        team: str | None = None,
        notes: str | None = None,
        dry_run: bool = True,
    ) -> str:
        """League staff only. Contract amnesty for a club's new owner: the player leaves the club as a free agent and his contract years from the current league year on are deleted (seasons already played stay), with no termination pay, buyout, or cash charge. player is the mlb_id. team is the club's abbreviation; omit it to use his current club. dry_run true (the default) only previews the contract years voided and the cap space before and after. Show that to the commissioner, then call again with dry_run false to file and post it. Posting needs a read-write key."""
        data = await db_sync(
            staff.amnesty_player, player, team=team, notes=notes or "", dry_run=dry_run
        )
        return _dump(data)

    @mcp.tool()
    async def staff_audit_club(team: str | None = None, year: int | None = None) -> str:
        """Staff only. Why a club's money figures are what they are, the same checks as the Staff audit tab on its team page. team is an abbreviation or nickname; omit it for every club's warnings, worst first. year defaults to the league year. A club's result has warnings (level error = does not add up, check = look at it), cap_math (cap, counted contracts, each payroll ledger line, cap space, and the stored figures), contracts (every contract year for the year, counted or not and why), missing_contracts (40-man players with no salary), carried (each carried-salary line beside the other club's matching line), cash and ifa (ledger lines against the balance shown), roster counts, and recent posted filings and admin edits. Every row has its record id and admin_url. Fix a row with staff_update_object (ClubLedgerEntry, ContractYear, Contract or Player; the preview shows cap space before and after) or staff_set_roster_status, then run this again."""
        data = await db_sync(staff.audit_club, team=team, year=year)
        return _dump(data)

    @mcp.tool()
    async def staff_list_roster_status_problems(team: str | None = None) -> str:
        """Staff only. Owned players in between roster sections: on option or on the end-of-season IL in the offseason, in Triple-A with no assignment, in two sections, or in none. Each row has suggested_status when the fix is clear. team is an abbreviation; omit it for the whole league. statuses lists the sections staff_set_roster_status accepts."""
        data = await db_sync(roster_status.list_roster_status_problems, team=team)
        return _dump(data)

    @mcp.tool()
    async def staff_set_roster_status(
        mlb_ids: list[str],
        status: str,
        note: str | None = None,
        dry_run: bool = True,
    ) -> str:
        """Staff only. Move players into one roster section, bypassing the filing checks. status is mlb (40-man), option, il_7, il_56, il_eos, outrighted (Triple-A, assigned outright), nonroster, double_a, or single_a. Nothing posts to the ledger, no option year is spent, and no waiver opens. The result shows the flags that change and the club's 40-man and 85-man counts. It is a preview until dry_run is false, which needs a read-write key. Show the preview to the person and apply only after they agree. A sheet reload does not undo an applied fix. Players on the restricted, foreign, or retired list are refused."""
        data = await db_sync(
            roster_status.set_roster_status,
            mlb_ids,
            status,
            note=note or "",
            dry_run=dry_run,
        )
        return _dump(data)

    @mcp.tool()
    async def staff_list_roster_corrections(
        team: str | None = None,
        mlb_id: str | None = None,
        limit: int = 100,
    ) -> str:
        """Staff only. Roster fixes made with staff_set_roster_status, newest first, with the flags before and after and who made them."""
        data = await db_sync(
            roster_status.list_roster_corrections, team=team, mlb_id=mlb_id, limit=limit
        )
        return _dump(data)

    @mcp.tool()
    async def staff_list_models() -> str:
        """Staff only. Every database model the staff_*_object tools can reach, with its row count, whether it can be created or deleted here, and a caution when a direct edit skips league logic. These generic tools are the MCP version of the Django admin, for edge cases no purpose-built tool covers. Prefer a purpose-built tool when one fits."""
        return _dump(await db_sync(staff_records.list_models))

    @mcp.tool()
    async def staff_describe_model(model: str) -> str:
        """Staff only. A model's fields: type, null, choices, related model, whether writable and why not. model is a name such as Player, contractyear, or npl.player. Secret fields (password and API key hashes) are left out."""
        return _dump(await db_sync(staff_records.describe_model, model))

    @mcp.tool()
    async def staff_search_objects(
        model: str,
        filters: dict[str, Any] | None = None,
        q: str | None = None,
        order_by: list[str] | None = None,
        fields: list[str] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """Staff only. Find records of any model. filters is an object of Django lookups, such as {"mlb_id": "607208"} or {"team__abbreviation": "DUR", "year__gte": 2027}. q searches the model's text fields (contains, any case). order_by is field names, - for descending. fields limits the columns returned. Foreign keys come back as the related row's key (id, or mlb_id for a player). limit is at most 200; page with next_offset."""
        data = await db_sync(
            staff_records.search_objects,
            model,
            filters=filters,
            q=q,
            order_by=order_by,
            fields=fields,
            limit=limit,
            offset=offset,
        )
        return _dump(data)

    @mcp.tool()
    async def staff_get_object(model: str, pk: str | int) -> str:
        """Staff only. One record by primary key, with every field, the text of each related row, and the model's caution."""
        return _dump(await db_sync(staff_records.get_object, model, pk))

    @mcp.tool()
    async def staff_create_object(
        model: str,
        values: dict[str, Any],
        note: str | None = None,
        dry_run: bool = True,
    ) -> str:
        """Staff only. Create a record of any model, like Add in the Django admin. values maps field names to values; a foreign key takes the related row's key (key in staff_describe_model: id, or mlb_id for a player), a many-to-many a list of ids. The model's validation and the admin's save logic run, so a one-off ScheduledJob (mode once, run_at) gets its next_run as in the admin. dry_run true (the default) saves inside a transaction and rolls it back, so the preview shows the exact row. Show it to the person, then call again with dry_run false, which needs a read-write key and is logged in the admin history with note. This writes only the row: it posts no league move."""
        data = await db_sync(
            staff_records.create_object, model, values, dry_run=dry_run, note=note or ""
        )
        return _dump(data)

    @mcp.tool()
    async def staff_update_object(
        model: str,
        pk: str | int,
        values: dict[str, Any],
        note: str | None = None,
        dry_run: bool = True,
    ) -> str:
        """Staff only. Change fields on one record of any model, like Change in the Django admin. values maps field names to new values; only those fields are validated and changed, though save() may recompute others (the preview shows every field that changes). dry_run true (the default) rolls the save back. Show the preview to the person, then call again with dry_run false, which needs a read-write key and is logged in the admin history with note. Account privileges and secrets can't be changed. This changes only the row: it does not post, undo, or replay a league move. Read the caution. For a contract, contract year, ledger line, player or salary cap, cap_space_changes lists each club whose cap space would move, before and after."""
        data = await db_sync(
            staff_records.update_object, model, pk, values, dry_run=dry_run, note=note or ""
        )
        return _dump(data)

    @mcp.tool()
    async def staff_delete_object(
        model: str,
        pk: str | int,
        note: str | None = None,
        dry_run: bool = True,
    ) -> str:
        """Staff only. Delete one record of any model. dry_run true (the default) deletes inside a transaction and rolls it back, so by_model shows every row the delete would cascade to. Show it to the person, then call again with dry_run false, which needs a read-write key and is logged in the admin history with note. Accounts and API keys can't be deleted here."""
        data = await db_sync(
            staff_records.delete_object, model, pk, dry_run=dry_run, note=note or ""
        )
        return _dump(data)

    @mcp.tool()
    async def staff_list_job_commands(search: str | None = None) -> str:
        """Staff only. Management commands the scheduler can run, with each one's help text. search filters by name or help. Read a command's help before scheduling it: many rewrite league data."""
        return _dump(await db_sync(staff_jobs.list_job_commands, search=search))

    @mcp.tool()
    async def staff_list_jobs(
        enabled: bool | None = None,
        command: str | None = None,
        status: str | None = None,
    ) -> str:
        """Staff only. Scheduled jobs, soonest next_run first: command, args, one-off or recurring (cron, site timezone), enabled, running, and the last run's status and error. status filters on the last run: running, success, or failed. Times are in the site timezone."""
        data = await db_sync(staff_jobs.list_jobs, enabled=enabled, command=command, status=status)
        return _dump(data)

    @mcp.tool()
    async def staff_get_job(job_id: int, runs: int = 5) -> str:
        """Staff only. One scheduled job with its command's help and its latest runs (up to runs, at most 50), each with the end of its stdout, stderr, and error."""
        return _dump(await db_sync(staff_jobs.get_job, job_id, runs=runs))

    @mcp.tool()
    async def staff_list_job_runs(
        job_id: int | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> str:
        """Staff only. Run logs, newest first, for one job or all of them. status is running, success, or failed. Logs are kept 7 days and each is cut to its last 2,000 characters."""
        data = await db_sync(staff_jobs.list_job_runs, job_id=job_id, status=status, limit=limit)
        return _dump(data)

    @mcp.tool()
    async def staff_get_job_run(run_id: int) -> str:
        """Staff only. One run log with its full saved stdout, stderr, and error."""
        return _dump(await db_sync(staff_jobs.get_job_run, run_id))

    @mcp.tool()
    async def staff_schedule_job(
        command: str,
        args: str | None = None,
        name: str | None = None,
        run_at: str | None = None,
        in_minutes: int | None = None,
        cron: str | None = None,
        max_runtime_minutes: int | None = None,
        note: str | None = None,
        dry_run: bool = True,
    ) -> str:
        """Staff only. Create a scheduled job. command is a name from staff_list_job_commands; args are its flags as on the command line (e.g. "--year 2027 --dry-run"). For a one-off pass run_at (ISO time; no offset means the site timezone; "now" for the next tick) or in_minutes from now. For a recurring job pass cron, five fields in the site timezone (e.g. "0 6 * * *"). The worker checks every 60 seconds. dry_run true (the default) shows the job and its next_run without saving. Show that to the person, then call again with dry_run false, which needs a read-write key."""
        data = await db_sync(
            staff_jobs.schedule_job,
            command,
            args=args or "",
            name=name,
            run_at=run_at,
            in_minutes=in_minutes,
            cron=cron,
            max_runtime_minutes=max_runtime_minutes,
            note=note or "",
            dry_run=dry_run,
        )
        return _dump(data)

    @mcp.tool()
    async def staff_update_job(
        job_id: int,
        changes: dict[str, Any] | None = None,
        run_at: str | None = None,
        in_minutes: int | None = None,
        note: str | None = None,
        dry_run: bool = True,
    ) -> str:
        """Staff only. Change a scheduled job. changes may hold name, command, args, cron (makes it recurring), max_runtime_minutes, and enabled (false pauses it, true resumes it). run_at or in_minutes makes it a one-off at that time and turns it back on. Re-enabling a one-off whose run_at has passed runs it on the next tick. A running job can't be changed. dry_run true (the default) shows the changes and the new next_run without saving; dry_run false needs a read-write key."""
        data = await db_sync(
            staff_jobs.update_job,
            job_id,
            changes=changes,
            run_at=run_at,
            in_minutes=in_minutes,
            note=note or "",
            dry_run=dry_run,
        )
        return _dump(data)

    @mcp.tool()
    async def staff_run_job_now(job_id: int, note: str | None = None, dry_run: bool = True) -> str:
        """Staff only. Queue a job for the worker's next tick (within about a minute), like the admin's Run on the next tick. It turns the job on. A recurring job then returns to its cron rule; a one-off turns itself off after it runs. dry_run true (the default) only shows what would run; dry_run false needs a read-write key."""
        return _dump(await db_sync(staff_jobs.run_job_now, job_id, note=note or "", dry_run=dry_run))

    @mcp.tool()
    async def staff_delete_job(job_id: int, note: str | None = None, dry_run: bool = True) -> str:
        """Staff only. Delete a scheduled job and its run logs. To stop it without losing the logs, use staff_update_job with enabled false. A running job can't be deleted. dry_run true (the default) only shows what would go; dry_run false needs a read-write key."""
        return _dump(await db_sync(staff_jobs.delete_job, job_id, note=note or "", dry_run=dry_run))
