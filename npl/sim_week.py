"""Simulate one week of games and fold the box scores into the season.

A week is one six-game series. The games are played in order, and each
club's ledger carries who started, who relieved, and how much playing time
was used from one game to the next, so rest and real-MLB playing time hold
across the series (see ``npl.usage``). Every lineup change the sim makes is
written to the box score's notes.
"""

from dataclasses import dataclass

from npl import models, platoon
from npl.computer_manager import ComputerManager, starter
from npl.defense import position_problem
from npl.engine_client import EngineError
from npl.sim_cards import (
    SimError,
    hitter_card,
    pitcher_card,
    replacement_hitter_card,
    replacement_pitcher_card,
)
from npl.sim_play import SideBook, play_game
from npl.sim_season import rebuild_sim_season
from npl.usage import ledger_for, sim_usage
from npl.weekly_plan import active_roster, is_pitcher, script_from_plan

REPLACEMENT_RELIEVERS = 2


@dataclass
class StandIn:
    """A generic AAA player. The sim treats him like a player with no hand preference."""

    mlb_id: str
    name: str
    bats: str = "R"
    throws: str = "R"
    first_name: str = ""
    last_name: str = "AAA"
    birthdate: object = None
    fg_is_injured: bool = False


def simulate_week(season, week, engine):
    """Play the week's remaining games. Games that already have a score stay as they are."""
    games = list(
        models.WeekGame.objects.filter(series__week=week)
        .select_related("series__week", "series__home_team", "series__road_team")
        .order_by("series_id", "number")
    )
    plans = {
        (plan.team_id, plan.series_id): plan
        for plan in models.WeeklyPlan.objects.filter(series__week=week).prefetch_related(
            "lineup_slots__player",
            "rotation_slots__player",
            "bullpen_slots__player",
            "pinch_hits__player",
            "pinch_hits__for_player",
            "defense_subs__out_player",
            "defense_subs__in_player",
            "pinch_runs__player",
            "pinch_runs__for_player",
        )
    }
    cards = {
        card.player_id: card
        for card in models.PlayerWeekCard.objects.filter(season=season, week=week.number)
    }
    baselines = platoon.season_baselines(season.year)
    used = sim_usage(season, week.number)
    ledgers = {}
    played = 0
    skipped = 0
    errors = []
    for game in games:
        series = game.series
        for team in (series.road_team, series.home_team):
            key = (team.id, series.id)
            if key not in ledgers:
                roster = active_roster(team)
                ledgers[key] = ledger_for(roster, season, week.number, used, enforce=season.enforce_usage)
                ledgers[key].roster = roster
        road_ledger = ledgers[(series.road_team_id, series.id)]
        home_ledger = ledgers[(series.home_team_id, series.id)]
        if game.is_played:
            road_ledger.record(game.box_score, "away", game.number)
            home_ledger.record(game.box_score, "home", game.number)
            skipped += 1
            continue
        try:
            box = _one_game(game, plans, cards, season, engine, road_ledger, home_ledger, baselines)
        except (SimError, EngineError) as error:
            errors.append(f"{game}: {error}")
            continue
        game.road_score = box["score"]["away"]
        game.home_score = box["score"]["home"]
        game.box_score = box
        game.save(update_fields=["road_score", "home_score", "box_score", "last_modified"])
        road_ledger.record(box, "away", game.number)
        home_ledger.record(box, "home", game.number)
        played += 1
    rebuilt = rebuild_sim_season(season)
    result = {"played": played, "skipped": skipped, "errors": errors, **rebuilt}
    if errors:
        raise SimError([*errors, f"Played {played} and left {len(errors)} unplayed."])
    return result


def _one_game(game, plans, cards, season, engine, road_ledger, home_ledger, baselines):
    series = game.series
    road_plan = plans.get((series.road_team_id, series.id))
    home_plan = plans.get((series.home_team_id, series.id))
    notes = []
    road_starter = _starter(road_plan, series.road_team, game.number, cards, road_ledger, notes)
    home_starter = _starter(home_plan, series.home_team, game.number, cards, home_ledger, notes)
    road_book, road_club = _side(
        road_plan, series.road_team, road_starter, home_starter.throws, game.number, season, cards, road_ledger, baselines, notes
    )
    home_book, home_club = _side(
        home_plan, series.home_team, home_starter, road_starter.throws, game.number, season, cards, home_ledger, baselines, notes
    )
    road_park = f"park-{series.road_team_id}"
    home_park = f"park-{series.home_team_id}"
    fixture = {
        "postseason": False,
        "parks": [{"id": road_park, "run_factor": 1.0}, {"id": home_park, "run_factor": 1.0}],
        "weather": None,
        "away": {**road_club, "id": str(series.road_team_id), "name": series.road_team.name, "home_park_id": road_park},
        "home": {**home_club, "id": str(series.home_team_id), "name": series.home_team.name, "home_park_id": home_park},
    }
    seed = max(1, int(series.week.seed or 1)) * 100000 + series.id * 10 + game.number
    box = play_game(engine, fixture, road_book, home_book, seed)
    box["notes"] = notes
    return box


def _card(cards, player, side):
    card = cards.get(player.mlb_id)
    block = ((card.true_talent or {}).get(side) or {}) if card else {}
    return block.get("talent") if isinstance(block, dict) else None


def _defense(cards, player):
    card = cards.get(player.mlb_id)
    return (card.true_talent or {}).get("defense") if card else None


def _starter(plan, team, number, cards, ledger, notes):
    if plan is None or not plan.rotation_saved:
        raise SimError(f"{team.abbreviation} has no rotation filed for game {number}.")
    script = script_from_plan(plan, number, "R")

    def problem(player):
        if not _card(cards, player, "pitching"):
            return "has no pitching card"
        return ledger.starter_problem(player, number)

    choice = starter(script.planned_starter, script.rotation, problem)
    for skipped, reason in choice.skipped:
        notes.append(f"{team.abbreviation} game {number}: {skipped.name} did not start; he {reason}.")
    if choice.player is not None:
        return choice.player
    for group in (script.mirp, script.mopup, script.others, script.sirp, script.righty, script.lefty):
        for player in group:
            if player is None or not _card(cards, player, "pitching"):
                continue
            if ledger.reliever_problem(player, number) is None:
                notes.append(f"{team.abbreviation} game {number}: no rotation arm could start, so {player.name} started from the bullpen.")
                return player
    notes.append(f"{team.abbreviation} game {number}: nobody could start, so a AAA pitcher started.")
    return StandIn(mlb_id=f"aaa-{team.abbreviation.lower()}-arm-start", name="Pitcher, AAA")


def _bench_candidates(plan, roster, lineup_ids):
    seen = set(lineup_ids)
    ordered = []
    for player in _bench(plan) + [player for player in roster if not is_pitcher(player)]:
        if player.mlb_id in seen:
            continue
        seen.add(player.mlb_id)
        ordered.append(player)
    return ordered


def _fill(slot, plan, ledger, cards, used_ids, team, number, notes):
    """The player who takes this lineup spot: the filed one, a bench player, or a AAA fill-in."""
    player, position = slot.player, slot.position
    reason = None
    if not _card(cards, player, "hitting"):
        reason = "has no hitting card"
    else:
        reason = ledger.hitter_problem(player)
    if reason is None:
        return player, None
    for candidate in _bench_candidates(plan, getattr(ledger, "roster", []), used_ids):
        if not _card(cards, candidate, "hitting") or ledger.hitter_problem(candidate):
            continue
        if position_problem(candidate, position, _defense(cards, candidate)):
            continue
        notes.append(f"{team.abbreviation} game {number}: {player.name} sat ({reason}); {candidate.name} played {position}.")
        return candidate, None
    notes.append(f"{team.abbreviation} game {number}: {player.name} sat ({reason}); a AAA player played {position}.")
    return None, replacement_hitter_card(team, position, slot.order)


def _side(plan, team, starter_player, opponent_throws, number, season, cards, ledger, baselines, notes):
    if plan is None or not plan.lineup_saved:
        raise SimError(f"{team.abbreviation} has no lineup filed.")
    hand = "L" if (opponent_throws or "").upper().startswith("L") else "R"
    slots = sorted((slot for slot in plan.lineup_slots.all() if slot.hand == hand), key=lambda slot: slot.order)
    if len(slots) != 9:
        raise SimError(f"{team.abbreviation} has no lineup filed against {hand}handers.")
    script = script_from_plan(plan, number, opponent_throws)

    hitting = {}
    players = {}
    names = {}
    defense = {}
    lineup = []
    used_ids = [slot.player.mlb_id for slot in slots]
    for slot in slots:
        player, stand_in = _fill(slot, plan, ledger, cards, used_ids, team, number, notes)
        if stand_in is not None:
            lineup.append(stand_in)
            names[stand_in["id"]] = stand_in["name"]
            players[stand_in["id"]] = StandIn(mlb_id=stand_in["id"], name=stand_in["name"])
            hitting[stand_in["id"]] = {"rates": stand_in["rates"]}
            continue
        if player.mlb_id not in used_ids:
            used_ids.append(player.mlb_id)
        talent = _card(cards, player, "hitting")
        defense[player.mlb_id] = _defense(cards, player)
        lineup.append(hitter_card(player, talent, slot.position, defense[player.mlb_id]))
        _remember(hitting, players, names, player, talent)
    for player in _bench(plan):
        if player.mlb_id in hitting or player.mlb_id in used_ids:
            continue
        talent = _card(cards, player, "hitting")
        if not talent or ledger.hitter_problem(player):
            continue
        defense[player.mlb_id] = _defense(cards, player)
        _remember(hitting, players, names, player, talent)

    pitcher_cards = {}
    pitching = {}
    pitchers = []
    if isinstance(starter_player, StandIn):
        card = replacement_pitcher_card(team, 0, True)
        starter_id = card["id"]
        players[starter_id] = StandIn(mlb_id=starter_id, name=card["name"])
        names[starter_id] = card["name"]
        pitching[starter_id] = {"rates": card["rates"]}
    else:
        talent = _card(cards, starter_player, "pitching")
        card = pitcher_card(starter_player, talent, season.year, True)
        starter_id = starter_player.mlb_id
        players[starter_id] = starter_player
        names[starter_id] = starter_player.name
        pitching[starter_id] = talent
    pitcher_cards[starter_id] = card
    pitchers.append(card)

    seen = {starter_id}
    for group in (script.closer, script.sirp, script.mirp, script.mopup, script.lefty, script.righty, script.others):
        for player in group:
            if player is None or player.mlb_id in seen:
                continue
            seen.add(player.mlb_id)
            talent = _card(cards, player, "pitching")
            if not talent:
                continue
            reason = ledger.reliever_problem(player, number)
            if reason:
                notes.append(f"{team.abbreviation} game {number}: {player.name} was not available in relief; he {reason}.")
                continue
            card = pitcher_card(player, talent, season.year, False)
            pitcher_cards[player.mlb_id] = card
            pitchers.append(card)
            pitching[player.mlb_id] = talent
            names[player.mlb_id] = player.name
            players[player.mlb_id] = player
    if len(pitchers) == 1:
        for extra in range(1, REPLACEMENT_RELIEVERS + 1):
            card = replacement_pitcher_card(team, extra, False)
            pitcher_cards[card["id"]] = card
            pitchers.append(card)
            pitching[card["id"]] = {"rates": card["rates"]}
            names[card["id"]] = card["name"]
            players[card["id"]] = StandIn(mlb_id=card["id"], name=card["name"])
        notes.append(f"{team.abbreviation} game {number}: no reliever was available, so AAA arms worked in relief.")

    manager = ComputerManager(_available_script(script, pitcher_cards))
    book = SideBook(manager, players, hitting, pitcher_cards, starter_id, names)
    book.pitching = pitching
    book.defense = defense
    book.platoon = baselines
    return book, {"lineup": lineup, "pitchers": pitchers}


def _available_script(script, pitcher_cards):
    """The script with relievers who cannot pitch today taken out, and AAA arms added last."""
    keep = lambda group: [player for player in group if player is not None and player.mlb_id in pitcher_cards]
    script.closer = keep(script.closer)
    script.sirp = keep(script.sirp)
    script.mirp = keep(script.mirp)
    script.mopup = keep(script.mopup)
    script.lefty = keep(script.lefty)
    script.righty = keep(script.righty)
    known = {player.mlb_id for group in (script.closer, script.sirp, script.mirp, script.mopup, script.lefty, script.righty) for player in group}
    script.others = keep(script.others) + [
        StandIn(mlb_id=player_id, name=card["name"])
        for player_id, card in pitcher_cards.items()
        if str(player_id).startswith("aaa-") and player_id not in known and card["fatigue"]["role"] == "reliever"
    ]
    return script


def _bench(plan):
    players = []
    for rule in plan.pinch_hits.all():
        players.append(rule.player)
    for rule in plan.defense_subs.all():
        players.append(rule.in_player)
    for rule in plan.pinch_runs.all():
        players.append(rule.player)
    return [player for player in players if player is not None]


def _remember(hitting, players, names, player, talent):
    hitting[player.mlb_id] = talent
    players[player.mlb_id] = player
    names[player.mlb_id] = player.name
