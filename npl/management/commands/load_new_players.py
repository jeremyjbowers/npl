import time

from django.core.management.base import BaseCommand, CommandError
from django.conf import settings

import requests
import ujson as json

from npl import models, utils


class Command(BaseCommand):
    help = (
        "Create players and fill them from the MLB people API. "
        "Optional arguments, in order: --mlb-ids. With --mlb-ids, only those MLB ids are "
        "created and ids already on the site are skipped; without it, new_player.json is read."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--mlb-ids",
            nargs="*",
            help="MLB ids to create. Ids already on the site are left alone.",
        )

    def handle(self, *args, **options):
        if options.get("mlb_ids"):
            existing = set(
                models.Player.objects.filter(mlb_id__in=options["mlb_ids"]).values_list("mlb_id", flat=True)
            )
            for mlb_id in existing:
                self.stdout.write(f"{mlb_id} is already on the site; skipped.")
            new_players = [{"mlbid": i} for i in options["mlb_ids"] if i not in existing]
        else:
            with open('new_player.json', 'r') as readfile:
                new_players = json.loads(readfile.read())

        for player in new_players:
            p = models.Player(mlb_id=player['mlbid'])

            url = p.mlb_api_url + "?hydrate=currentTeam,team"
            r = requests.get(url, timeout=30)
            try:
                player_json = r.json().get('people', None)
            except ValueError:
                player_json = None
            if not player_json or len(player_json) != 1:
                self.stdout.write(
                    f"{player['mlbid']}: MLB people API gave no single player "
                    f"(HTTP {r.status_code}): {r.text[:200]}"
                )

            if player_json:
                if len(player_json) == 1:

                    player_json = player_json[0]
                    p.active = player_json['active']
                    p.birthdate = player_json['birthDate']
                    p.name = player_json['fullName']
                    p.last_name = player_json['useLastName']
                    p.first_name = player_json['useName']

                    try:
                        p.height = player_json['height']
                    except:
                        pass
                    
                    try:
                        p.weight = player_json['weight']
                    except:
                        pass

                    try:
                        p.bats = player_json['batSide']['code']
                    except:
                        pass

                    try:
                        p.throws = player_json['pitchHand']['code']
                    except:
                        pass
                    
                    try:
                        p.position = player_json['primaryPosition']['abbreviation']
                    except:
                        pass

                    if player_json.get('mlbDebutDate'):
                        p.mlb_debut_date = player_json['mlbDebutDate']
                        p.has_appeared_in_majors = True

                    team_abbrev = None

                    if player_json.get('currentTeam', None):
                        if player_json['currentTeam'].get('sport', None):
                            if player_json['currentTeam']['sport']['id'] == 1:
                                # MLB team, get the ID directly
                                team_abbrev = player_json['currentTeam']['abbreviation']
                            else:
                                # MiLB team
                                if player_json['currentTeam'].get('parentOrgId', None):
                                    team_abbrev = requests.get(f'https://statsapi.mlb.com/api/v1/teams/{player_json["currentTeam"]["parentOrgId"]}/').json()['teams'][0]['abbreviation']
                    
                    p.mlb_org = team_abbrev
                    p.save()
                    self.stdout.write(str(p))

            time.sleep(1)