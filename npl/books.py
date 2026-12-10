"""Write a parsed team tab onto the club, its contracts, and its ledger."""

from decimal import Decimal, InvalidOperation

from npl import models
from npl.service_time import FIVE_PLUS, mark_five_plus
from npl.sheetload import OPTION_CLASSES, current_summary, league_minimum
from npl.transactions.clubs import current_team, franchise_number


def _blank(text):
    text = (text or "").strip()
    if text in {"", "-"}:
        return ""
    return text


def _player_for(row):
    """The player this sheet row belongs to.

    An MLB id is the only safe key. Scoresheet ids are reused: Cole Carrigg
    and Clayton Kershaw both carry 1703, and a fallback would write Kershaw's
    17.124 and 99 options onto Carrigg. When the row has no MLB id, a
    scoresheet id is used only if exactly one player has it.
    """
    mlb_id = _blank(row.get("mlb_id"))
    if mlb_id.isdigit():
        return models.Player.objects.filter(mlb_id=mlb_id).first()
    scoresheet_id = _blank(row.get("scoresheet_id"))
    if not scoresheet_id or scoresheet_id == "-":
        return None
    matches = list(models.Player.objects.filter(scoresheet_id=scoresheet_id)[:2])
    if len(matches) == 1:
        return matches[0]
    return None


def _service_decimal(mls):
    text = _blank(mls)
    if "." not in text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def apply_player_row(player, row):
    """Service, options, and the sheet flags that change what a club can do."""
    mls = _blank(row.get("mls"))
    if "." in mls:
        player.mls_time = mls
        service = _service_decimal(mls)
        if service is not None:
            player.service_time = service
            mark_five_plus(player)
    elif mls.isdigit():
        player.mls_year = mls
    options = _blank(row.get("options"))
    if options.isdigit():
        player.options = int(options)
    sta = _blank(row.get("sta"))
    if sta:
        player.sta = sta
        player.status = sta.lower()
        if "QO" in [part.strip() for part in sta.split(",")]:
            player.has_been_qo = True
    if "name_italic" in row:
        player.offseason_fa = bool(row.get("name_italic"))
    for field in (
        "mlb_days",
        "option_days",
        "nonroster_days",
        "sos_service_years",
        "sos_service_days",
    ):
        if row.get(field) is not None:
            setattr(player, field, row[field])
    if "option_used" in row and row.get("option_used") is not None:
        player.option_used = bool(row["option_used"])
    player.save()


def apply_contracts(team, parsed):
    for row in parsed.get("players") or []:
        player = _player_for(row)
        if player is None:
            continue
        apply_player_row(player, row)
        contract = models.Contract(team=team, player=player)
        years = row.get("years") or []
        contract.total_years = len(years)
        contract.total_amount = sum(item["amount"] for item in years)
        contract.notes = row.get("terms") or ""
        contract.terms_pending = bool(row.get("terms_pending"))
        if row.get("buyout") is not None:
            contract.can_buyout = True
            contract.buyout_amount = row["buyout"]
            contract.buyout = str(row["buyout"])
        contract.save()
        for item in years:
            models.ContractYear.objects.create(
                contract=contract,
                year=item["year"],
                amount=item["amount"],
                salary_class=item.get("salary_class") or "guaranteed",
            )


def add_missing_option_years(team, parsed):
    """Write option years a blank first cell kept out of the contract load.

    A ``1`` or ``-`` row is left alone. A year that is already stored is
    left alone, including one a posted decline marked. This does not set
    ``player.team`` and does not delete a contract or a year.
    """
    added = []
    skipped = []
    for row in parsed.get("players") or []:
        if row.get("marker") != "":
            continue
        option_years = [
            item for item in (row.get("years") or []) if item.get("salary_class") in OPTION_CLASSES
        ]
        if not option_years:
            continue
        player = _player_for(row)
        if player is None:
            skipped.append(row.get("name") or row.get("mlb_id") or "")
            continue
        contract = None
        for item in option_years:
            if models.ContractYear.objects.filter(contract__player=player, year=item["year"]).exists():
                continue
            if contract is None:
                contract = models.Contract.objects.filter(player=player, team=team).order_by("-id").first()
            if contract is None:
                contract = models.Contract.objects.create(player=player, team=team)
            year = models.ContractYear.objects.create(
                contract=contract,
                year=item["year"],
                amount=item["amount"],
                salary_class=item["salary_class"],
            )
            added.append(year)
    return added, skipped


def _set_if(obj, field, value):
    if value is not None:
        setattr(obj, field, value)


def apply_finances(team, parsed, year=None):
    """Summary row, yearly projections, and the FINANCIALS ledger."""
    year = year or models.LeagueSettings.year()
    summary = current_summary(parsed, year)
    contract_salary = 0
    for row in parsed.get("players") or []:
        for item in row.get("years") or []:
            if item["year"] == year:
                contract_salary += item["amount"]
    carried = 0
    for line in parsed.get("lines") or []:
        if line["year"] == year and "carried" in f"{line['label']} {line['detail']}".lower():
            carried += line["amount"]

    if summary:
        _set_if(team, "mlb_payroll", summary.get("payroll"))
        _set_if(team, "cap_space", summary.get("cap_space"))
        _set_if(team, "cash", summary.get("cash"))
        _set_if(team, "luxury_cap_space", summary.get("luxury"))
        if summary.get("cash") is not None:
            team.cash_borrowing = max(0, -summary["cash"])
    team.contract_salary = contract_salary
    team.carried_salary = carried
    if parsed.get("founded"):
        team.initial_season = parsed["founded"]
    team.save()

    models.ClubLedgerEntry.objects.filter(team=team).delete()
    models.ClubLedgerEntry.objects.bulk_create(
        [
            models.ClubLedgerEntry(
                team=team,
                year=line["year"],
                book=line["book"],
                label=line["label"][:255],
                detail=(line.get("detail") or "")[:255],
                amount=line["amount"],
                row_order=line.get("row_order") or 0,
            )
            for line in parsed.get("lines") or []
        ]
    )

    for season_year, figures in (parsed.get("projections") or {}).items():
        season = models.Season.objects.filter(year=season_year).first()
        if season is None:
            season = models.Season(year=season_year)
        if figures.get("salary_cap") is not None:
            season.salary_cap = figures["salary_cap"]
        minimum = league_minimum(season_year)
        if minimum is not None and season.league_min is None:
            season.league_min = minimum
        season.save()
        team_season = models.TeamSeason.objects.filter(team=team, season=season).first()
        if team_season is None:
            team_season = models.TeamSeason(team=team, season=season)
        _set_if(team_season, "mlb_payroll", figures.get("payroll"))
        _set_if(team_season, "cap_space", figures.get("cap_space"))
        _set_if(team_season, "cash", figures.get("cash"))
        if season_year == year:
            team_season.contract_salary = contract_salary
            team_season.carried_salary = carried
            if summary:
                _set_if(team_season, "luxury_cap_space", summary.get("luxury"))
                _set_if(team_season, "roster_85_man", summary.get("roster_85"))
                _set_if(team_season, "roster_40_man", summary.get("roster_40"))
                _set_if(team_season, "roster_30_man", summary.get("roster_30"))
                if summary.get("cash") is not None:
                    team_season.cash_borrowing = max(0, -summary["cash"])
                if summary.get("payroll") is not None:
                    team_season.mlb_payroll = summary["payroll"]
                if summary.get("cap_space") is not None:
                    team_season.cap_space = summary["cap_space"]
                if summary.get("cash") is not None:
                    team_season.cash = summary["cash"]
        team_season.save()


def apply_service_counts(player, row):
    """Store one season of roster days without replacing the roster MLS or Opt.

    The team tab is the MLS and Opt owners compare to the site. The Service
    Time tab is an earlier snapshot: a full season on that tab is one service
    year behind the team tab, and its Opt is often one higher because the
    option was used after the tab was written. Copying those two cells is
    what put 4.140 and 1 option on Tyler Wells while the roster says 5.135
    and 99. The day counts stay, so a later accrual can still read them.
    """
    fields = []
    for field in (
        "mlb_days",
        "option_days",
        "nonroster_days",
        "sos_service_years",
        "sos_service_days",
    ):
        if row.get(field) is not None:
            setattr(player, field, row[field])
            fields.append(field)
    if "option_used" in row and row.get("option_used") is not None:
        player.option_used = bool(row["option_used"])
        fields.append("option_used")
    if not fields:
        return
    player.save(update_fields=fields + ["last_modified"])


def apply_service_rows(records):
    for record in records:
        player = _player_for(record)
        if player is None:
            continue
        apply_service_counts(player, record)


def _graduation_year(mls):
    """A four-digit year in the MLS column is a prospect's arrival year.

    The Orphans tab puts 2028 on Arjun Nimmala. That is not 2,028 years of
    service, and it is not a blank cell. A blank cell stays blank so a
    repurchase whose sheet omits the figure keeps it.
    """
    text = _blank(mls)
    if len(text) == 4 and text.isdigit() and text.startswith("20"):
        return text
    return ""


def _apply_status(player, row):
    sta = _blank(row.get("sta"))
    if sta:
        player.sta = sta
        player.status = sta.lower()
        if "QO" in [part.strip() for part in sta.split(",")]:
            player.has_been_qo = True
        return
    player.sta = ""
    player.status = ""


def apply_roster_service(player, row):
    """MLS and Opt from the team tab, and a five-year flag that matches that MLS.

    A blank service cell is left alone, so a repurchase whose sheet omits the
    figure keeps the flag. A figure under 5.000 clears a flag that was copied
    from another player's row. A graduation year clears a service figure, the
    day counts that would rebuild it, and a status tag the sheet does not
    list. Willie Calhoun's service row still carries scoresheet 619, which
    the team tab now uses for Arjun Nimmala, so a copied 4.067 and OR land
    on a prospect who has no salary row for the contract load to see.
    """
    mls = _blank(row.get("mls"))
    options = _blank(row.get("options"))
    year = _graduation_year(mls)
    fields = []
    if "." in mls:
        service = _service_decimal(mls)
        if service is not None:
            player.mls_time = mls
            player.service_time = service
            player.five_plus_service = service >= FIVE_PLUS
            fields.extend(["mls_time", "service_time", "five_plus_service"])
    elif year:
        player.mls_year = year
        player.mls_time = None
        player.service_time = None
        player.five_plus_service = False
        player.mlb_days = None
        player.option_days = None
        player.nonroster_days = None
        player.sos_service_years = None
        player.sos_service_days = None
        player.option_used = False
        _apply_status(player, row)
        player.options = int(options) if options.isdigit() else None
        fields.extend(
            [
                "mls_year",
                "mls_time",
                "service_time",
                "five_plus_service",
                "mlb_days",
                "option_days",
                "nonroster_days",
                "sos_service_years",
                "sos_service_days",
                "option_used",
                "sta",
                "status",
                "options",
            ]
        )
        if player.has_been_qo:
            fields.append("has_been_qo")
    elif mls.isdigit():
        player.mls_year = mls
        fields.append("mls_year")
    if not year and options.isdigit():
        player.options = int(options)
        fields.append("options")
    if not fields:
        return False
    # Club assignment stays out of this write. A full save would store every
    # column loaded with the player, including team.
    player.save(update_fields=fields + ["last_modified"])
    return True


def apply_key_sheet(parsed):
    """Season constants and the cap, cash, and IFA columns on the Key tab."""
    season_info = parsed.get("season") or {}
    year = season_info.get("year") or models.LeagueSettings.year()
    season = models.Season.objects.filter(year=year).first()
    if season is None:
        season = models.Season(year=year)
    _set_if(season, "salary_cap", season_info.get("salary_cap"))
    _set_if(season, "league_min", season_info.get("league_min") or league_minimum(year))
    _set_if(season, "ifa_deadline", season_info.get("ifa_deadline"))
    _set_if(season, "end_of_season", season_info.get("end_of_season"))
    season.save()

    for row in parsed.get("teams") or []:
        number = franchise_number(row["full_name"])
        team = current_team(number) if number else None
        if team is None:
            team = models.Team.objects.filter(full_name=row["full_name"]).first()
        if team is None:
            short_name = row["full_name"].split()[-1].strip()
            team = models.Team.objects.filter(short_name=short_name).first()
        if team is None:
            continue
        _set_if(team, "cap_space", row.get("cap_space"))
        _set_if(team, "cash", row.get("cash"))
        _set_if(team, "ifa", row.get("ifa"))
        team.save()
        team_season = models.TeamSeason.objects.filter(team=team, season=season).first()
        if team_season is None:
            team_season = models.TeamSeason(team=team, season=season)
        _set_if(team_season, "cap_space", row.get("cap_space"))
        _set_if(team_season, "cash", row.get("cash"))
        _set_if(team_season, "ifa", row.get("ifa"))
        _set_if(team_season, "roster_85_man", row.get("roster_85"))
        _set_if(team_season, "roster_40_man", row.get("roster_40"))
        _set_if(team_season, "roster_30_man", row.get("roster_30"))
        team_season.save()
    return season
