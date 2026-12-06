# Lukas's 2026 service-time calculator, as he sent it.
# One fix: "Restricted List: Place" and "Rule 5 Return Accepted" were adjacent
# string literals, so Python concatenated them and both transactions were skipped.
import csv
import datetime as dt
import math
import statsapi
import sys

import pandas as pd

# files
ROSTER_FILE = "roster_pulls/2026_roster-files/npl-rosters_2026-10-12.csv"
TRANSACTION_FILE = "roster_pulls/2026_roster-files/npl-transactions_2026.csv"
FA_FILE = "roster_pulls/2026_roster-files/npl_free-agents_2026.csv"
LOG_FILE = "service_time/2026_service-time/npl_service-time-errors_" + str(dt.date.today()) + ".tsv"
FA_LOG_FILE = "service_time/2026_service-time/npl_service-time-FA-errors_" + str(dt.date.today()) + ".tsv"
SERVICE_AWARDS = "service_time/2026_service-time/service-time-awards.csv"

# output files
OUT_FILE_ROSTERS = "service_time/2026_service-time/npl_2026-st_roster-players_" + str(dt.date.today()) + ".tsv"
OUT_FILE_MLB_FA = "service_time/2026_service-time/npl_2026-st_mlb-fas_" + str(dt.date.today()) + ".tsv"
OUT_FILE_MILB_FA = "service_time/2026_service-time/npl_2026-st_milb-fas_" + str(dt.date.today()) + ".tsv"
OUT_FILE_UNTRASACTED_MLB_FA = "service_time/2026_service-time/npl_2026-st_ut-mlb-fas_" + str(dt.date.today()) + ".tsv"
OUT_FILE_UNTRASACTED_MILB_FA = "service_time/2026_service-time/npl_2026-st_ut-milb-fas_" + str(dt.date.today()) + ".tsv"
OUT_FILE_CONSOLIDATED = "service_time/2026_service-time/npl_2026-st_all-players_" + str(dt.date.today()) + ".tsv"
open(LOG_FILE, 'w').close()
open(FA_LOG_FILE, 'w').close()

# dates
JPN_START_DATE = dt.datetime.strptime("3/23/2026", "%m/%d/%Y").date()
START_DATE = dt.datetime.strptime("3/23/2026", "%m/%d/%Y").date()
END_DATE = dt.datetime.strptime("9/27/2026", "%m/%d/%Y").date()
DATE_DELTA = (END_DATE - START_DATE).days
print(DATE_DELTA)
SERVICE_YEAR = 172

# npl teams
NPL_TEAMS = "npl-teams.csv"
NPL_TEAM_DICT = {}
with open(NPL_TEAMS, "r") as f:
    reader = csv.reader(f, delimiter = ",")
    for i, line in enumerate(reader):
        if line[0] == "TID":
            continue
        else:
            NPL_TEAM_DICT[line[2]] = int(line[0])

# transaction set
TRANSACTION_TYPES = [
    "Contract Purchased",
    "In Season FA",
    "Option to Minors",
    "Recall Option",
    "Release",
    "Restricted List: Activate",
    "Restricted List: Place",
    "Rule 5 Return Accepted",
    "Trade",
    "Outright Waivers: Claimed",
    "Outright Waivers: Cleared",
    "Waiver Request: Outright",
    "Waiver Request: Rule 5",
    "Foreign List",
    "Foreign List: Reinstated"
]

def error_log(err_file, player_name, player_id, t_date, t_line, err_message):
    print_err = '\t'.join([str(x) for x in [player_name, player_id, t_date, t_line, err_message]]) + '\n'
    with open(err_file, 'a') as ef:
        ef.write(print_err)


# player class
class PlayerObj:
    def __init__(self, name, mlb_id, team, ss_id = "", pos = "", mlb = "", sta = "",
                 service_years = 0, service_days = 0, opt_num = 3,
                 cur_status = "MLB", missing_service = False):
        self.name = name

        self.ss_id = ss_id

        self.mlb_id = mlb_id
        self.pos = pos
        if isinstance(sta, str):
            self.sta = sta
        else:
            self.sta = ""
        self.mlb = mlb
        self.team = team
        self.service_years = service_years
        if service_days is None:
            self.service_days = None
        else:
            self.service_days = round(service_days, 3)
        self.opt_num = opt_num

        self.last_transaction = START_DATE

        self.mlb_days = 0
        self.nr_days = 0
        self.option_days = 0
        self.milb_signing = False

        # tracks options used this year
        self.times_optioned = 0

        # can be any of: MLB, Option, OR Waivers, R5 Waivers, NR
        self.cur_status = cur_status
        self.pre_waiver_status = None
        self.has_error = False
        self.missing_service = missing_service

        self.transaction_list = []

    def is_mlb(self):
        return (self.service_years < 1000 or self.mlb_days > 0)

    def add_player(self, t_date, t_index, team, milb = False):
        self.nr_days += (t_date - self.last_transaction).days
        self.team = team

        ## check for players who are already on a roster for whom we've seen previous transactions
        ## if this is the first transaction, assume that this is the first time a player has been added AND
        ## that they stayed on a roster through the end of the season
        if self.cur_status in ['MLB', 'Option'] and len(self.transaction_list) != 0:
            log_message = "Error: Player added while already on an NPL roster (MLB or on option) w/ previous transactions recorded"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        self.last_transaction = t_date
        if milb:
            self.cur_status = "NR"
            self.milb_signing = True
        else:
            self.cur_status = "MLB"
            self.milb_signing = False
        self.transaction_list.append(("Added Player", str(t_date)))

    def option(self, t_date, t_index):
        self.mlb_days += (t_date - self.last_transaction).days

        ## check for errors
        if self.cur_status != "MLB" and len(self.transaction_list) != 0:
            log_message = "Error: Player was optioned without being on a major league roster"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        ## update status trackers
        self.last_transaction = t_date
        self.cur_status = "Option"
        self.times_optioned += 1
        self.transaction_list.append(("Option to Minors", str(t_date)))

    def recall(self, t_date, t_index):
        ## check if time in the minors has been greater than 21 days; if not, time counts towards service time, not option days
        t_period = (t_date - self.last_transaction).days
        self.option_days += t_period
        #if self.cur_status == "Option" and t_period < 21:
            #self.mlb_days += t_period
            #self.times_optioned -= 1
        #else: ## if player was not on option (e.g., OR Waivers) or time was longer than 21, treat as normal
            #self.option_days += t_period

        ## check for errors
        if self.cur_status != "Option" and self.cur_status != "OR Waivers":
            log_message = "Error: Player was recalled without being on option"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        ## update status trackers
        self.last_transaction = t_date
        self.cur_status = "MLB"
        self.transaction_list.append(("Recall Option", str(t_date)))

    def outright_waivers(self, t_date, t_index):
        if self.cur_status == "Option":
            self.option_days += (t_date - self.last_transaction).days
        else:
            self.mlb_days += (t_date - self.last_transaction).days

        ## check for errors
        if self.cur_status not in ['MLB', 'Option'] and len(self.transaction_list) != 0:
            log_message = "Error: Player placed on outright waivers without being in MLB / on option"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        ## update status trackers
        self.last_transaction = t_date
        self.pre_waiver_status = self.cur_status
        self.cur_status = "OR Waivers"
        self.transaction_list.append(("Waiver Request: Outright", str(t_date)))

    def foreign_list(self, t_date, t_index):
        if self.cur_status == "Option":
            self.option_days += (t_date - self.last_transaction).days
        else:
            self.mlb_days += (t_date - self.last_transaction).days

        ## check for errors
        if self.cur_status not in ['MLB', 'Option', 'OR Waivers', 'NR'] and len(self.transaction_list) != 0:
            log_message = "Error: Player placed on outright waivers without being in MLB / on option"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        ## update status trackers
        self.last_transaction = t_date
        self.cur_status = "NR"
        self.transaction_list.append(("Foreign List", str(t_date)))

    def foreign_list_reinstate(self, t_date, t_index):
        ## check for errors
        if self.cur_status not in ["NR"]:
            log_message = "Error: Player reinstated from foreign list without being on NR"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        ## update status trackers
        self.last_transaction = t_date
        self.cur_status = "MLB"
        self.transaction_list.append(("Foreign List: Reinstated", str(t_date)))

    def r5_waivers(self, t_date, t_index):
        self.mlb_days += (t_date - self.last_transaction).days

        ## check for errors
        if self.cur_status != 'MLB' and len(self.transaction_list) != 0:
            log_message = "Error: Player placed on R5 waivers without being on an MLB roster"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        ## update status trackers
        self.last_transaction = t_date
        self.cur_status = "R5 Waivers"
        self.transaction_list.append(("Waiver Request: Outright", str(t_date)))

    def r5_return(self, t_date, t_index):
        self.mlb_days += (t_date - self.last_transaction).days

        ## check for errors
        if self.cur_status != 'R5 Waivers':
            log_message = "Error: Rule 5 return accepted without player being on R5 waivers"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        ## update status trackers
        self.last_transaction = t_date
        self.cur_status = "NR"
        self.transaction_list.append(("Rule 5 Return Accepted", str(t_date)))

    def waiver_claim(self, t_date, t_index, t_team):
        if self.cur_status == "OR Waivers":
            self.nr_days += (t_date - self.last_transaction).days
        elif self.cur_status == "R5 Waivers":
            self.mlb_days += (t_date - self.last_transaction).days

        ## check for errors
        if self.cur_status not in ["OR Waivers", "R5 Waivers"]:
            log_message = "Error: Player claimed on waivers but never placed on waivers previously"
            error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
            self.has_error = True

        ## update status trackers
        self.last_transaction = t_date
        self.team = t_team
        self.cur_status = self.pre_waiver_status
        self.pre_waiver_status = None
        self.transaction_list.append(("Waivers: Claimed", str(t_date)))

    def release(self, t_date, t_index):
        if self.cur_status == "MLB" or self.cur_status == "R5 Waivers":
            self.mlb_days += (t_date - self.last_transaction).days
        elif self.cur_status == "Option":
            self.option_days += (t_date - self.last_transaction).days
        else:
            self.nr_days += (t_date - self.last_transaction).days

        ## check for errors
        if self.cur_status == "NR" and self.milb_signing != True:
            if len(self.transaction_list) != 0:
                log_message = "Error: Player released without being on roster"
                error_log(LOG_FILE, self.name, self.mlb_id, t_date, t_index, log_message)
                self.has_error = True

        ## update status trackers
        self.team = 1000
        self.last_transaction = t_date
        self.cur_status = "NR"
        self.transaction_list.append(("Release", str(t_date)))

    def eos(self):
        if self.service_years > 1000 and len(self.transaction_list) == 1 and self.transaction_list[0][0] == "Release":
            self.nr_days = DATE_DELTA
            self.mlb_days = 0
        elif self.cur_status == "MLB" or self.cur_status == "R5 Waivers":
            self.mlb_days += (END_DATE - self.last_transaction).days
        elif self.cur_status == "Option":
            self.option_days += (END_DATE - self.last_transaction).days
        else:
            self.nr_days += (END_DATE - self.last_transaction).days
        self.last_transaction = END_DATE

        # total day check
        if self.mlb_days + self.option_days + self.nr_days != DATE_DELTA:
            self.has_error = True
        # increment check
        if self.mlb_days % 7 not in [0, DATE_DELTA % 7]:
            self.has_error = True
        if self.option_days % 7 not in [0, DATE_DELTA % 7]:
            self.has_error = True
        if self.nr_days % 7 not in [0, DATE_DELTA % 7]:
            self.has_error = True


    def out_str(self):
        # adjust if option days are below 21
        if self.option_days < 21:
            out_mlb_days = self.mlb_days + self.option_days
            out_opt_days = 0
        else:
            out_mlb_days = self.mlb_days
            out_opt_days = self.option_days
        # calculate end service
        season_mlb_days = min(SERVICE_YEAR, out_mlb_days)
        end_service_days = self.service_days + float(season_mlb_days) / 1000
        end_service_years = self.service_years + math.floor(end_service_days / (SERVICE_YEAR / 1000))
        end_service = end_service_years + (end_service_days % (SERVICE_YEAR / 1000))
        end_service = round(end_service, 3)

        # check option use; if times_optioned is greater than 0 AND total option days are geq 21
        # second condition catches instances where player was sent to OR waivers after two weeks in minors
        if isinstance(self.opt_num, str):
            self.opt_num = 0
            end_opt_num = 0
            option_used = False
        elif math.isnan(self.opt_num):
            self.opt_num = 0
            end_opt_num = 0
            option_used = False
        else:
            option_used = (self.times_optioned > 0 and self.option_days >= 21)
            if option_used:
                end_opt_num = self.opt_num - 1
            else:
                end_opt_num = self.opt_num

        # adjust options to 99 if ST > 99
        if end_service >= 5:
            end_opt_num = 99

        # catch negative options, which are due to illegal options not caught in-season
        end_opt_num = max(end_opt_num, 0)

        # convert to approrpirate string
        end_service_str = str(end_service).ljust(5, '0')
        if end_service > 1000:
            end_service_str = str(int(round(end_service, 0)))
            end_opt_num = "-"

        # create out string
        out_string = '\t'.join([str(x) for x in [self.name, self.ss_id, self.mlb_id, self.pos, self.mlb,
                                                 end_service_str, end_opt_num, self.sta,
                                                 self.team, option_used,
                                                 self.has_error, self.missing_service,
                                                 out_mlb_days, out_opt_days, self.nr_days,
                                                 self.service_years, self.service_days]])
        return(out_string)

    def __repr__(self):
        print_str = ';'.join([str(x) for x in [self.name, self.mlb_id, self.team, self.cur_status]])
        print_str += '\n' + ';'.join([str(self.service_years),
                                      str(self.service_days).zfill(5),
                                      str(int(self.opt_num))])
        print_str += '\n' + ';'.join([str(x) for x in [self.mlb_days, self.option_days, self.nr_days]])
        return(print_str)

## load service awards
service_awards = pd.read_csv(SERVICE_AWARDS, encoding='latin-1')
# loop through and add IDs if necessary
sa_ids = list()
for i in range(len(service_awards)):
    sa_row = service_awards.iloc[i]
    if pd.isna(sa_row.iloc[2]):
        # lookup id
        mlb_player = statsapi.lookup_player(sa_row.iloc[0] + " " + sa_row.iloc[1])
        if len(mlb_player) != 1:
            sa_ids.append(input())
            #sa_ids.append("")
        else:
            sa_ids.append(mlb_player[0]['id'])
    else:
        sa_ids.append(sa_row.iloc[2])
service_awards['mlbid'] = sa_ids
service_awards.to_csv(SERVICE_AWARDS, sep = ',', index = False)
sa_ids = [int(service_awards.iloc[i].iloc[2]) for i in range(len(service_awards)) if int(service_awards.iloc[i].iloc[4]) == 1]
sa_ids = list(set(sa_ids))



# load roster sheet and build initial player dictionary
## NOTE - players with duplicate names must be processed MANUALLY
print("Loading rosters...")
npl_rosters = pd.read_csv(ROSTER_FILE)
player_dict = {}
prospect_dict = {}
collision_list = []
for index, row in npl_rosters.iterrows():
    player_name = row['lName'].strip() + ', ' + row['fName'].strip()
    player_id = int(row['mlbid'])

    if row['service'] < 100:
        ## detect duplicate IDs
        if player_id in player_dict:
            log_message = "Error: ID collision while loading rosters"
            error_log(LOG_FILE, player_name, player_id, '', '', log_message)
            del player_dict[player_id]
            collision_list.append(player_id)
        else:
            if row['roster_status'] in ["Non-Roster", "Assigned Outright", "Retired", "Foreign", "Restricted List"]:
                cur_status = "NR"
            else:
                cur_status = "MLB"

            if math.isnan(row['ssid']):
                player_ssid = "-"
            else:
                player_ssid = str(int(row['ssid']))

            new_player = PlayerObj(name = player_name,
                                   ss_id = player_ssid,
                                   mlb_id = player_id,
                                   pos = row['pos'],
                                   mlb = row['mlb_team'],
                                   sta = row['sta'],
                                   team = row['npl_team'],
                                   service_years = math.floor(row['service']),
                                   service_days = row['service'] % 1,
                                   opt_num = row['opt'],
                                   cur_status = cur_status)
            player_dict[player_id] = new_player
    else:
        prospect_player = PlayerObj(name = player_name,
                                   ss_id = player_ssid,
                                   mlb_id = player_id,
                                   pos = row['pos'],
                                   mlb = row['mlb_team'],
                                   sta = row['sta'],
                                   team = row['npl_team'],
                                   service_years = math.floor(row['service']),
                                   service_days = 0,
                                   opt_num = 3,
                                   cur_status = cur_status)
        prospect_dict[player_id] = prospect_player
prospect_ids = prospect_dict.keys()
print("Done.")

# load free agents and build backup dictionary
print("Loading FAs...")
npl_fas = pd.read_csv(FA_FILE)
fa_dict = {}
dummy_mlbid = 1000
for index, row in npl_fas.iterrows():

    player_name = row['Name'].strip()
    player_id = row['MLB#']
    if player_id == '-' or player_id == '':
        player_id = dummy_mlbid
        dummy_mlbid += 1
    player_id = int(player_id)

    ## detect collisions
    if player_id in collision_list:
        log_message = "Error: ID collision while loading FAs (player name already in collision list)"
        error_log(LOG_FILE, player_name, player_id, '', '', log_message)
        continue
    elif player_id in player_dict:
        log_message = "Error: ID collision while loading FAs (player name already in roster players)"
        error_log(LOG_FILE, player_name, player_id, '', '', log_message)
        continue
    elif player_id in prospect_dict:
        log_message = "Error: ID collision while loading FAs (player name already in prospect players)"
        error_log(LOG_FILE, player_name, player_id, '', '', log_message)
        continue
    elif player_id in fa_dict:
        log_message = "Error: ID collision while loading FAs (player name already in FA players)"
        error_log(FA_LOG_FILE, player_name, player_id, '', '', log_message)
        continue
    else:
        ## add player to FA dictionary
        if math.isnan(row['MLS']):
            player_mls = 0
        else:
            player_mls = float(row['MLS'])

        new_player = PlayerObj(name = player_name,
                               ss_id = row['SS#'],
                               mlb_id = player_id,
                               pos = row['POS'],
                               mlb = row['MLB'],
                               sta = row['STA'],
                               team = 1000,
                               service_years = math.floor(player_mls),
                               service_days = player_mls % 1,
                               opt_num = row['OPT'],
                               cur_status = "NR")
        fa_dict[player_id] = new_player
print("Done.")

# load transaction sheet
npl_transactions = pd.read_csv(TRANSACTION_FILE)

test_id = ''

# loop through each transaction
print("Processing transactions...")
for index, row in npl_transactions.iterrows():
    ## stop at end of transaction file
    if isinstance(row['Date'], float):
        break
    if row['MLBID'] == '-':
        continue

    ## get date
    t_date = dt.datetime.strptime(row['Date'], "%m/%d/%Y").date()

    ## filter for date / collision names / transaction types
    if t_date < JPN_START_DATE:
        continue
    elif row['Transaction'] not in TRANSACTION_TYPES:
        continue

    ## adjust date to START_DATE from JPN_START_DATE to account for extra two weeks of service from Japan series
    if t_date < START_DATE:
        t_date = START_DATE

    ## exit if this is a trade for a non-player asset
    if row['Transaction'] == "Trade" and math.isnan(float(row['MLBID'])):
        continue

    ## get player values
    player_name = row['Player'].strip()
    player_id = int(row['MLBID'])
    if player_id in collision_list:
        continue

    ## skip trade rows w/ players not in the current dictionary (these are prospects)
    ## TO DO for 2025: create separate prospect dictionary to check against
    if row['Transaction'] == "Trade" and player_id not in player_dict:
        continue

    ## move date to the appropriate monday if not not probably dated
    if t_date != START_DATE and t_date.weekday() != 0: ### don't do this for the first week of transactions
        t_date = t_date + dt.timedelta(days = 7 - t_date.weekday())

    ## check for new players and/or additions
    if player_id not in player_dict and row['Transaction'] in TRANSACTION_TYPES[:2]:
        ### player not in dictionary being added via FA / contract purchased (i.e., in season FA, call up, etc.)
        if player_id in fa_dict:
            new_player = fa_dict[player_id]
            del fa_dict[player_id]
        elif player_id in prospect_ids:
            new_player = PlayerObj(name = player_name,
                                   mlb_id = player_id,
                                   team = 1000,
                                   cur_status = "NR",
                                   )
            prospect_ids.remove(player_id)
        else:
            new_player = PlayerObj(name = player_name,
                                   mlb_id = player_id,
                                   team = 1000,
                                   cur_status = "NR",
                                   missing_service = True
                                   )
            log_message = "Error: New player not found in FA list"
            error_log(LOG_FILE, player_name, player_id, t_date, index, log_message)
        player_dict[player_id] = new_player
        player_dict[player_id].add_player(t_date, index, 1000,
                                            "minor league" in str(row['Notes']))
    elif player_id not in player_dict and row['Transaction'] in TRANSACTION_TYPES[2:]:
        ### player not in dictionary due to not being on roster at EOS
        if player_id in fa_dict:
            new_player = fa_dict[player_id]
            del fa_dict[player_id]
        else:
            new_player = PlayerObj(name = player_name,
                                   mlb_id = '-',
                                   team = 1000,
                                   cur_status = "NR",
                                   missing_service = True
                                   )
            if row['Transaction'] != 'Release':
                #### ignore releases in error logging, because MiLB players may have been released and never appeared previously
                log_message = "Error: New player not found in FA list"
                error_log(LOG_FILE, player_name, player_id, t_date, index, log_message)

        # set status and
        new_player.cur_status = "MLB" # set status to MLB since player started season on MLB roster
        new_player.mlb_days = (t_date - START_DATE).days
        new_player.last_transaction = t_date
        player_dict[player_id] = new_player # add, process transaction in subsequent checks
    elif row['Transaction'] in TRANSACTION_TYPES[:2]:
        ### player in dictionary being added via FA / contract purchased (i.e., player previously released / outrighted)
        cur_team = NPL_TEAM_DICT[row['Club']]
        player_dict[player_id].add_player(t_date, index, cur_team,
                                            "minor league" in str(row['Notes']))

    ## pre transaction debug
    if player_id == test_id:
        print("Instance of test player - pre transaction")
        print(row)
        print(player_dict[player_id])
        print(player_dict[player_id].cur_status)
        print(DATE_DELTA)

    ## capture options
    if row['Transaction'] == "Option to Minors":
        player_dict[player_id].option(t_date, index)

    ## capture recalls
    if row['Transaction'] == "Recall Option":
        player_dict[player_id].recall(t_date, index)

    ## capture outright waivers
    if row['Transaction'] == "Waiver Request: Outright":
        player_dict[player_id].outright_waivers(t_date, index)

    ## capture R5 waivers
    if row['Transaction'] == "Waiver Request: Rule 5":
        player_dict[player_id].r5_waivers(t_date, index)

    ## capture foreign list
    if row['Transaction'] == "Foreign List":
        player_dict[player_id].foreign_list(t_date, index)

    ## capture foreign list reinstatements
    if row['Transaction'] == "Foreign List: Reinstated":
        player_dict[player_id].foreign_list_reinstate(t_date, index)

    ## capture waiver claims
    if row['Transaction'] == "Waivers: Claimed":
        player_dict[player_id].waiver_claim(t_date, index, NPL_TEAM_DICT[row['Club']])

    ## capture R5 returns
    if row['Transaction'] == "Rule 5 Return Accepted":
        player_dict[player_id].r5_return(t_date, index)

    ## capture releases
    if row['Transaction'] == "Release":
        player_dict[player_id].release(t_date, index)

    ## capture trades
    if row['Transaction'] == "Trade":
        player_dict[player_id].team = NPL_TEAM_DICT[row['Acquiring Club']]

    ## post transaction debug
    if player_id == test_id:
        print("Instance of test player - post transaction")
        print(row)
        print(player_dict[player_id])
        print(player_dict[player_id].cur_status)
        print(DATE_DELTA)

print("Done.")

if test_id != "":
    print(player_dict[test_id])
    print(player_dict[test_id].transaction_list)

## run EOS and days chack for each player
print("Running EOS check...")
for pid in player_dict:
    p = player_dict[pid]
    p.eos()
    p_days = p.nr_days + p.option_days + p.mlb_days
    if p_days != DATE_DELTA:
        print(p.name)
        print(','.join([str(x) for x in [p.mlb_days, p.option_days, p.nr_days, p_days]]))
        print(p.transaction_list)
    # replace service if awarded
    if p.mlb_id in sa_ids:
        p.nr_days = 0
        p.option_days = 0
        p.mlb_days = DATE_DELTA
        if p.service_years > 1000:
            p.service_years = 0
print("Done.")

print("Checking FAs data...")
for pid in fa_dict:
    fa = fa_dict[pid]
    fa.eos()
    p_days = p.nr_days + p.option_days + p.mlb_days
    if p_days != DATE_DELTA:
        print(p.name)
        print(','.join([str(x) for x in [p.mlb_days, p.option_days, p.nr_days, p_days]]))
        print(p.transaction_list)
    # replace service if awarded
    if fa.mlb_id in sa_ids:
        fa.nr_days = 0
        fa.option_days = 0
        fa.mlb_days = DATE_DELTA
print("Done.")

# catch prospects who received service awards
prospect_sas = list(set(prospect_ids).intersection(set(sa_ids)))
for pid in prospect_sas:
    prospect_player = prospect_dict[pid]
    prospect_player.mlb_days = DATE_DELTA
    prospect_player.service_years = 0
    player_dict[pid] = prospect_player
    #print(prospect_player)

def write_file(player_list, file_name):
    out_file = open(file_name, "w")
    out_file.writelines('\t'.join(['Name', 'SS#', 'MLB#', 'POS', 'MLB', 'MLS', 'OPT', 'STA',
                                   'Team', 'Option Used?', 'Error?', 'Missing SOS Service?',
                                   'MLB Days', 'Option Days', 'NR Days',
                                   'SOS Service Years', 'SOS Service Days']) + '\n')
    player_list.sort(key = lambda x: (x.team,
                                      not len(x.transaction_list) > 0,
                                      not x.is_mlb(),
                                      x.name.lower()),
                     reverse = False)
    for p in player_list:
        out_file.writelines(p.out_str() + '\n')

# write roster players
roster_players = [value for key, value in player_dict.items() if value.team != 1000]
write_file(roster_players, OUT_FILE_ROSTERS)
print("Wrote rostered players.")
# write transacted FAs
mlb_fas = [value for key, value in player_dict.items() if value.team == 1000 and value.is_mlb()]
write_file(mlb_fas, OUT_FILE_MLB_FA)
milb_fas = [value for key, value in player_dict.items() if value.team == 1000 and not value.is_mlb()]
write_file(milb_fas, OUT_FILE_MILB_FA)
print("Wrote transacted FAs.")
# write untransacted FAs
ut_mlb_fas = [value for key, value in fa_dict.items() if value.is_mlb()]
write_file(ut_mlb_fas, OUT_FILE_UNTRASACTED_MLB_FA)
ut_milb_fas = [value for key, value in fa_dict.items() if not value.is_mlb()]
write_file(ut_milb_fas, OUT_FILE_UNTRASACTED_MILB_FA)
print("Wrote un-transacted FAs.")
# write consoldiated file
all_players = roster_players + \
    mlb_fas + milb_fas + \
    ut_mlb_fas + ut_milb_fas
write_file(all_players, OUT_FILE_CONSOLIDATED)



