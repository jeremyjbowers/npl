"""Build one week of player cards from the stat lines already on the players."""

from django.db import transaction

from npl import defense, platoon
from npl.cards import build_card, history_lines, majors_line
from npl.models import PlayerWeekCard


def _counts(card, side):
    if card is None:
        return None
    stored = (card.season_usage or {}).get(side)
    if not stored:
        return None
    return stored


def _age(player, year):
    if not player.birthdate:
        return None
    return max(1, year - player.birthdate.year)


def _spd(player, year):
    for back in range(0, 4):
        line = majors_line(player, year - back, "hit")
        if line and line.get("spd") is not None:
            return line["spd"]
    return None


def payload_for(player, season_year, week, previous, baselines=None):
    payload = build_card(
        history_lines(player, season_year, "hit"),
        majors_line(player, season_year, "hit"),
        _counts(previous, "hitting"),
        history_lines(player, season_year, "pitch"),
        majors_line(player, season_year, "pitch"),
        _counts(previous, "pitching"),
        week,
        age=_age(player, season_year),
        spd=_spd(player, season_year),
    )
    splits = platoon.pooled_splits(player, season_year)
    hitting = payload.get("hitting")
    if hitting:
        hitting["talent"].update(
            platoon.hitter_splits(hitting["talent"]["rates"], splits, player.bats, baselines)
        )
        hitting["talent"]["wrc_plus"] = _wrc_plus(player, season_year)
    pitching = payload.get("pitching")
    if pitching:
        pitching["talent"].update(
            platoon.pitcher_splits(pitching["talent"]["rates"], splits, player.throws, baselines)
        )
    payload["defense"] = defense.card_defense(player, season_year)
    return payload


def _wrc_plus(player, year):
    for back in range(0, 4):
        line = majors_line(player, year - back, "hit")
        if line and line.get("wrc_plus") is not None:
            return float(line["wrc_plus"])
    return 100.0


def _store(payload):
    def side(name):
        block = payload.get(name)
        if not block:
            return None
        return {
            "talent": block["talent"],
            "prior": block["prior"],
            "prior_weight": block["prior_weight"],
            "usage_known": block["usage_known"],
        }

    hitting = payload.get("hitting")
    pitching = payload.get("pitching")
    return {
        "prior_weight": payload["prior_weight"],
        "true_talent": {
            "summary": payload["summary"],
            "prior_percent": payload["prior_percent"],
            "hitting": side("hitting"),
            "pitching": side("pitching"),
            "defense": payload.get("defense"),
        },
        "week_usage": {
            "hitting": None if not hitting else hitting["week"],
            "pitching": None if not pitching else pitching["week"],
            "hitting_known": None if not hitting else hitting["usage_known"],
            "pitching_known": None if not pitching else pitching["usage_known"],
        },
        "season_usage": {
            "hitting": None if not hitting else hitting["season"],
            "pitching": None if not pitching else pitching["season"],
        },
    }


@transaction.atomic
def refresh_cards(season, week, players):
    """Write a card for each player. Returns how many were written."""
    previous = {}
    if week > 1:
        previous = {
            card.player_id: card
            for card in PlayerWeekCard.objects.filter(season=season, week=week - 1)
        }
    if not platoon.season_baselines(season.year):
        platoon.store_league_line(season.year - 1)
    baselines = platoon.season_baselines(season.year)
    written = 0
    for player in players:
        payload = payload_for(player, season.year, week, previous.get(player.mlb_id), baselines)
        stored = _store(payload)
        PlayerWeekCard.objects.update_or_create(
            player=player,
            season=season,
            week=week,
            defaults=stored,
        )
        written += 1
    return written
