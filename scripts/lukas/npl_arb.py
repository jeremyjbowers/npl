import copy
import csv
import datetime as dt
import math
from plotnine import ggplot, aes, geom_point
import numpy as np
import os
from pathlib import Path
import pandas as pd
from re import sub
from sklearn.model_selection import train_test_split
import sys
import torch
import torch.nn as nn
import torch.nn.functional as F
import tqdm
import unicodedata

torch.set_default_dtype(torch.float32)

## global variables
CUR_YEAR = 2026
CUR_YEAR_TXT = "2026"
NEW_YEAR = 2027
NEW_YEAR_TXT = "2027"
M1_YEAR = CUR_YEAR - 1
M2_YEAR = CUR_YEAR - 2
SPOTRAC_START = 2015
SPOTRAC_END = 2026
PREV_NPL_MIN = 760000
NEW_NPL_MIN = 780000

### files
## contracts
CUR_YEAR_CONTRACTS = "../npl_code/roster_pulls/2026_roster-files/npl-rosters_2026-10-12.csv"
M1_YEAR_CONTRACTS = "../npl_code/roster_pulls/2025_roster-files/npl-rosters_2025-10-16.csv"
## service time
ST_FILE = "../npl_code/service_time/2026_service-time/npl_2026-st_all-players_2026-10-12.tsv"
SALARY_REFERENCE = "../npl_code/reference_data/salary-reference.csv"
## spotrac files
SPOTRAC_ARB_FILE = "../npl_code/reference_data/arb_contracts/spotrac-arb_parsed-results_2026.csv"
SPOTRAC_PREF = "../npl_code/reference_data/arb_contracts/spotrac-arb_"
SPOTRAC_PAIRED_FILE = "../npl_code/reference_data/arb_contracts/spotrac-arb_paired-data_2026.csv"
## fg files
HITTER_STATS = "../npl_code/arb_data/player_stats/fg_hitters_15-26_no-min.csv"
PITCHER_STATS = "../npl_code/arb_data/player_stats/fg_pitchers_15-26_no-min.csv"
HITTER_JOINED_STATS = "../npl_code/arb_data/fg_joined-hitter-data_2026.csv"
PITCHER_JOINED_STATS = "../npl_code/arb_data/fg_joined-pitcher-data_2026.csv"
## training files
HITTER_TRAINING_DATA = "../npl_code/arb_data/hitter-training-data_2026.csv"
PITCHER_TRAINING_DATA = "../npl_code/arb_data/pitcher-training-data_2026.csv"
## model file
HITTER_MODEL = "../npl_code/arb_data/hitter_nn-model_2026.pt"
PITCHER_MODEL = "../npl_code/arb_data/pitcher_nn-model_2026.pt"
## output file
NEW_CONTRACT_FILE = "../npl_code/arb_data/npl_26-27_new-contracts_" + str(dt.date.today()) + ".csv"

# The four reference files he sent live in this repo. His other paths stay
# pointed at the machine where he runs the notebook.
_REPO_DATA = Path(__file__).resolve().parents[2] / "data" / "lukas"
if _REPO_DATA.is_dir():
    SPOTRAC_ARB_FILE = str(_REPO_DATA / "spotrac-arb_parsed-results_2026.csv")
    SPOTRAC_PAIRED_FILE = str(_REPO_DATA / "spotrac-arb_paired-data_2026.csv")
    HITTER_STATS = str(_REPO_DATA / "fg_hitters_15-26_no-min.csv")
    PITCHER_STATS = str(_REPO_DATA / "fg_pitchers_15-26_no-min.csv")

def load_npl_contracts(contract_file):
    """
    Pulls data from the NPL roster spreadsheet. Returns Pandas dataframe.
    :param write_csv: If True, writes file to `npl_data` directory w/ current date.
    :return: Pandas dataframe.
    """
    contract_mat = pd.read_csv(contract_file)
    return(contract_mat)

def load_st(st_file):
    """
    Pulls data from the NPL roster spreadsheet. Returns Pandas dataframe.
    :param write_csv: If True, writes file to `npl_data` directory w/ current date.
    :return: Pandas dataframe.
    """
    st_mat = pd.read_csv(st_file, delimiter = "\t", encoding='unicode_escape')
    return(st_mat)

def percentile(vals, percentile):
    """
    Returns the percntile of the given list
    :param vals: List of values
    :param percentile: Percentile to return
    :return: Single value
    """
    n = len(vals)
    idx = n * percentile / 100
    return sorted(vals)[math.floor(idx)]

def spotrac_parse(sp_row, year, min_sal, avg_sal):
    """
    Parses a row of a spotrac file; returns processed, formatted row if data is present
    :param sp_row: Row of data from Spotrac arb result file
    :param year: Year for this arb result
    :param min_sal: Minimum salary for given year
    :param avg_sal: Average salary for given year
    :return: Row w/ fName, lName, MLB team, service, S2 status, raw salary, MU, and AU
    """
    # skip if value is na
    if pd.isna(sp_row['Value']):
        return()

    # collect player info
    fName = sp_row.iloc[0].split(' ')[0]
    fName = remove_accents(fName)
    lName = ' '.join(sp_row.iloc[0].split(' ')[1:])
    lName = remove_accents(lName)
    mlb = sp_row['Team']
    yos = sp_row['YOS']

    # assess arb level and S2 status
    level_split = sp_row["Arb Level"].split(' ')
    arb_level = level_split[1]
    if len(level_split) > 2:
        s2 = 1
    else:
        s2 = 0

    # find salary and normalize
    val = float(sub(r'[^\d.]', '', sp_row['Value']))
    val_mu = val / min_sal
    val_au = (val - min_sal) / (avg_sal - min_sal)
    ret_list = [year, fName, lName, mlb, yos, arb_level, s2, val, val_mu, val_au]

    return(ret_list)

def fg_load(fg_file):
    """
    Loads and processes FG stats for either hitters or pitchers
    :param fg_file: Path to FG stat file
    :return: pandas dataframe
    """
    fg_stats = pd.read_csv(fg_file)
    fg_stats['fName'] = fg_stats.apply(lambda x: remove_accents(x['Name'].split(' ')[0]), axis = 1)
    fg_stats['lName'] = fg_stats.apply(lambda x: remove_accents(' '.join(x['Name'].split(' ')[1:])), axis = 1)
    fg_stats['year'] = fg_stats['Season']
    fg_stats = fg_stats[['year', 'fName', 'lName', 'WAR']]
    return(fg_stats)

def rf_model_train(train_dat, plot_file):
    """
    Trains a random forest model on the given data.
    :param train_dat: Training matrix w/ auValue_by, level_by, yos_by, WAR, WAR_m1, WAR_m2, and auValue_ay
    :param plot_file: Output file name for target-predicted plot
    :return: Model object
    """
    ### hyperparameters
    input_vars = 6
    output_vars = 1
    max_epochs = 10000
    loss_improve_thresh = 0.0001
    learning_rate = 0.001

    ## build training data
    train_x = train_dat[["auValue_by", "level_by", "yos_by", "WAR", "WAR_m1", "WAR_m2"]]
    train_x = train_x.astype("float")
    train_y = train_dat[["auValue_ay"]]
    train_y = train_y.astype("float")

    ## setup model
    rf_model = torch.nn.Linear(input_vars, output_vars)
    criterion = torch.nn.MSELoss()
    optimizer = torch.optim.SGD(rf_model.parameters(), lr = learning_rate)

    ## train model
    prev_loss = float('inf')
    loss_improvement = float('inf')
    cur_epoch = 0
    while cur_epoch < max_epochs and loss_improvement >= loss_improve_thresh:
        inputs = torch.from_numpy(train_x.values)
        targets = torch.from_numpy(train_y.values)

        outputs = rf_model(inputs)
        loss = criterion(outputs, targets)

        optimizer.zero_grad()
        loss.backward()
        optimizer.step()

        if (cur_epoch + 1) % 5 == 0:
            print ('Epoch {}, Loss: {:.4f}'.format(cur_epoch + 1, loss.item()))

        cur_epoch += 1
        loss_improvement = prev_loss - loss.item()
        prev_loss = loss.item()

    ## visualize
    predicted = rf_model(torch.from_numpy(train_x.values)).detach().numpy()
    plot_data = pd.DataFrame({
        "target": train_y['auValue_ay'].to_list(),
        "predicted": predicted[:,0].tolist()
    })
    plot = (
            ggplot(plot_data, aes(x='target', y='predicted'))
            + geom_point()
    )
    plot.save(filename=plot_file, dpi=300)

    return(rf_model)


class ArbNN(torch.nn.Module):
    def __init__(self, input_vars, output_vars):
        super(ArbNN, self).__init__()

        ## linear layers
        self.fc1 = nn.Linear(input_vars, 40)
        self.fc2 = nn.Linear(40, 20)
        self.fc3 = nn.Linear(20, 10)
        self.fc4 = nn.Linear(10, 5)
        self.fc5 = nn.Linear(5, output_vars)

    def forward(self, x):
        x = self.fc1(x)
        x = F.relu(x)
        x = self.fc2(x)
        x = F.relu(x)
        x = self.fc3(x)
        x = F.relu(x)
        x = self.fc4(x)
        x = F.relu(x)
        x = self.fc5(x)

        return(x)

def nn_model_train(train_dat, plot_prefix, remove_zero_au = True, n_epochs = 1000, input_vars = 5, output_vars = 1):
    """
    Trains a four layer neural network on the given training data.
    :param train_dat: Training matrix w/ auValue_by, level_by, yos_by, WAR, WAR_m1, WAR_m2, and auValue_ay
    :param plot_file: Output file name for target-predicted plot
    :param remove_zero_au: Removes players w/ a arb result of 0 AU (league minimum) from the training set.
    :return: Trained model.
    """
    ## hyperparameters
    learning_rate = 0.001

    ## specify model
    nn_model = ArbNN(input_vars, output_vars)
    loss_fn = torch.nn.MSELoss()
    optimizer = torch.optim.Adam(nn_model.parameters(), lr = learning_rate)

    ## build training data
    train_x = train_dat[["auValue_by", "yos_by", "WAR", "WAR_m1", "WAR_m2"]]
    train_x = train_x.astype("float32")
    train_y = train_dat[["auValue_ay"]]
    train_y = train_y.astype("float32")

    ## remove if specified
    if remove_zero_au:
        train_x = train_x[train_y['auValue_ay'] != 0]
        train_y = train_y[train_y['auValue_ay'] != 0]

    ## train test split w/ type casting
    x_train, x_test, y_train, y_test = train_test_split(train_x, train_y, train_size = 0.7, shuffle = True)
    x_train = torch.tensor(x_train.values, dtype=torch.float32)
    y_train = torch.tensor(y_train.values, dtype=torch.float32).reshape(-1, 1)
    x_test = torch.tensor(x_test.values, dtype=torch.float32)
    y_test = torch.tensor(y_test.values, dtype=torch.float32).reshape(-1, 1)

    # training parameters
    batch_size = 10  # size of each batch
    batch_start = torch.arange(0, len(x_train), batch_size)

    # Hold the best model
    best_mse = np.inf  # init to infinity
    best_weights = None
    history = []

    print("Training model...")
    # training loop
    for epoch in range(n_epochs):
        nn_model.train()
        with tqdm.tqdm(batch_start, unit="batch", mininterval=0, disable=True) as bar:
            bar.set_description(f"Epoch {epoch}")
            for start in bar:
                # take a batch
                x_batch = x_train[start:start + batch_size]
                y_batch = y_train[start:start + batch_size]
                # forward pass
                y_pred = nn_model(x_batch)
                loss = loss_fn(y_pred, y_batch)
                # backward pass
                optimizer.zero_grad()
                loss.backward()
                # update weights
                optimizer.step()
                # print progress
                bar.set_postfix(mse=float(loss))
        # evaluate accuracy at end of each epoch
        nn_model.eval()
        y_pred = nn_model(x_test)
        mse = loss_fn(y_pred, y_test)
        mse = float(mse)
        history.append(mse)
        if mse < best_mse:
            best_mse = mse
            best_weights = copy.deepcopy(nn_model.state_dict())
    print("Done.")

    # plot MSE over epochs
    plot_data = pd.DataFrame({
        "epoch": range(1, n_epochs + 1),
        "mse": history
    })
    plot = (
            ggplot(plot_data, aes(x='epoch', y='mse'))
            + geom_point()
    )
    out_file = plot_prefix + "_mse.png"
    plot.save(filename=out_file, dpi=300)

    # restore model and return best accuracy
    nn_model.load_state_dict(best_weights)

    # predict
    predicted = nn_model(torch.from_numpy(train_x.values)).detach().numpy()
    plot_data = pd.DataFrame({
        "target": train_y['auValue_ay'].to_list(),
        "predicted": predicted[:,0].tolist()
    })
    plot = (
            ggplot(plot_data, aes(x='target', y='predicted'))
            + geom_point()
    )
    out_file = plot_prefix + "_train-preds.png"
    plot.save(filename=out_file, dpi=300)

    print(best_mse)
    return(nn_model)

def remove_accents(accent_txt):
    """
    Removes accents from text and replaces with unaccented characters.
    :param accent_txt: Text with accents
    :return: Text with accents removed
    """
    # Decompose characters (e.g., 'é' becomes 'e' + '´')
    normalized = unicodedata.normalize('NFKD', accent_txt)
    # Filter out the non-spacing accent marks
    return ''.join(c for c in normalized if not unicodedata.combining(c))

def main():
    ### reference data
    sal_ref = pd.read_csv(SALARY_REFERENCE)


    ### LOAD / PROCESS NPL DATA ###

    ## load npl contracts and calculate mean values
    print("Loading NPL contracts...")
    cur_contracts = load_npl_contracts(CUR_YEAR_CONTRACTS)
    cur_mean = round(cur_contracts[str(CUR_YEAR)].mean(), 0)
    m1_contracts = load_npl_contracts(M1_YEAR_CONTRACTS)
    m1_mean = round(m1_contracts[str(M1_YEAR)].mean(), 0)

    ## load service time and calcualte S2
    print("Loading service time...")
    st_vals = load_st(ST_FILE)
    mls_vals = list(st_vals['MLS'])
    s2_vals = [x for x in mls_vals if x >= 2 and x < 3]
    s2_thresh = percentile(s2_vals, 78)
    print(s2_thresh)

    ## create new contracts data frame
    print("Creating new contract data frame...")
    new_contracts = cur_contracts.copy(deep = True)
    # convert relevant columns to strings
    new_contracts["mlbid"] = new_contracts["mlbid"].astype(str)
    st_vals["MLB#"] = st_vals["MLB#"].astype(str)
    # subset to those players who need 2026 contract data
    overlap_count = new_contracts["mlbid"].isin(st_vals["MLB#"]).sum()
    print(overlap_count)
    new_contracts = new_contracts[
        new_contracts["mlbid"].isin(st_vals["MLB#"])
    ]
    # update service time using st_vals
    st_update = st_vals[["MLB#", "MLS"]]
    st_update.columns = ['mlbid', 'mls']
    new_contracts = pd.merge(new_contracts,
                             st_update,
                             on = 'mlbid')
    new_contracts.service = new_contracts.mls
    new_contracts = new_contracts.drop("mls", axis = 1)
    # drop pending FAs
    new_contracts = new_contracts[(new_contracts.iloc[:,11].notna()) | (new_contracts.service < 6)]

    # update pre-arb salary
    print("Updating pre-arb salaries...")
    for i, row in new_contracts.iterrows():
        if not math.isnan(row.iloc[11]): # has a 2027 contract
            continue
        elif math.isnan(row.iloc[10]): # doesn't have 2026 contract; service time award recipients
            new_contracts.at[i, NEW_YEAR_TXT] = NEW_NPL_MIN
        elif row.iloc[19] == "Assigned Outright" and row.service < s2_thresh: # no raise for Assigned Outright players
            new_contracts.at[i, NEW_YEAR_TXT] = max(row.iloc[10], NEW_NPL_MIN)
        elif row.iloc[19] == "Non-Roster" and row.service < s2_thresh: # no raise for Non-Roster players
            new_contracts.at[i, NEW_YEAR_TXT] = max(row.iloc[10], NEW_NPL_MIN)
        elif row.service < 1: # pre-arb levels
            new_contracts.at[i, NEW_YEAR_TXT] = max(row.iloc[10] * 1.05, NEW_NPL_MIN)
        elif row.service < 2:
            new_contracts.at[i, NEW_YEAR_TXT] = max(row.iloc[10] * 1.1, NEW_NPL_MIN)
        elif row.service < s2_thresh:
            new_contracts.at[i, NEW_YEAR_TXT] = max(row.iloc[10] * 1.15, NEW_NPL_MIN)
        # otherwise, is arb eligible - handle later
    new_contracts.to_csv(NEW_CONTRACT_FILE, index = False)
    # pull out arb players
    arb_players = new_contracts[new_contracts.iloc[:,11].isna()]
    arb_players["auValue_by"] = (arb_players.iloc[:,10] - PREV_NPL_MIN) / (cur_mean - PREV_NPL_MIN)
    arb_players["yos_by"] = arb_players.service

    ### BUILD TRAINING DATA ###

    ## load spotrac data
    print("Loading spotrac data...")
    if os.path.exists(SPOTRAC_ARB_FILE):
        print("Parsed arb results found. Loading...")
        spotrac_arb_data = pd.read_csv(SPOTRAC_ARB_FILE)
        print("Done.")
    else:
        print("Parsed arb results not found. Generating...")

        arb_results = list()
        for ay in range(SPOTRAC_START, SPOTRAC_END + 1):
            print(ay)
            # get reference values
            ay_idx = sal_ref.index[sal_ref['year'] == ay].tolist()[0]
            min_sal = sal_ref['min'][ay_idx]
            avg_sal = sal_ref['avg'][ay_idx + 1]
            # load CSV
            sp_df = pd.read_csv(SPOTRAC_PREF + str(ay) + ".csv")
            # parse rows and add to list
            parsed_rows = sp_df.apply(lambda row: spotrac_parse(row, ay, float(min_sal), float(avg_sal)),
                                      axis = 1)
            parsed_rows = [x for x in parsed_rows if len(x) > 0]
            arb_results += parsed_rows
        # consolidate into one dataframe
        spotrac_arb_data = pd.DataFrame(arb_results,
                                        columns = ['year', 'fName', 'lName', 'mlb', 'yos', 'level', 's2',
                                                   'value', 'muValue', 'auValue'])
        spotrac_arb_data.to_csv(SPOTRAC_ARB_FILE, index = False)

        print("Done.")

    ## pair spotrac data
    if os.path.exists(SPOTRAC_PAIRED_FILE):
        print("Paired arb results found. Loading...")
        spotrac_paired_arb_data = pd.read_csv(SPOTRAC_PAIRED_FILE)
        print("Done.")
    else:
        print("Paired arb results not found. Generating...")
        # make a copy of the dataframe and iterate the year back by one
        # this allows merging w/ base and arb year equal
        ay_copy = spotrac_arb_data.copy(deep = True)
        ay_copy['year'] = ay_copy['year'] - 1
        spotrac_paired_arb_data = pd.merge(spotrac_arb_data, ay_copy,
                                           on = ['year', 'fName', 'lName'],
                                           how = "inner", suffixes = ["_by", "_ay"])
        spotrac_paired_arb_data.to_csv(SPOTRAC_PAIRED_FILE, index = False)
        print("Done.")

    ## load and pair hitter data
    if os.path.exists(HITTER_JOINED_STATS):
        print("Joined hitter stats found. Loading...")
        hitter_joined_stats = pd.read_csv(HITTER_JOINED_STATS)
        print("Done.")
    else:
        print("Joined hitter stats not found. Generating...")
        hitter_stats = fg_load(HITTER_STATS)
        ## make copies for merging
        m1_hitter_copy = hitter_stats.copy(deep = True)
        m1_hitter_copy = m1_hitter_copy[m1_hitter_copy.year > SPOTRAC_START]
        m1_hitter_copy['year'] = m1_hitter_copy['year'] + 1
        m2_hitter_copy = hitter_stats.copy(deep = True)
        m2_hitter_copy['year'] = m2_hitter_copy['year'] + 2
        hitter_joined_stats = pd.merge(m1_hitter_copy,
                                       m2_hitter_copy,
                                       on = ["year", "fName", "lName"],
                                       how = "outer", suffixes = ["_m1", "_m2"])
        hitter_joined_stats = hitter_joined_stats[hitter_joined_stats.year <= SPOTRAC_END]
        hitter_joined_stats = hitter_joined_stats.fillna(0)
        hitter_joined_stats = pd.merge(hitter_stats[hitter_stats.year > SPOTRAC_START + 1],
                                       hitter_joined_stats,
                                       on = ["year", "fName", "lName"],
                                       how = "outer")
        hitter_joined_stats = hitter_joined_stats.fillna(0)
        hitter_joined_stats.to_csv(HITTER_JOINED_STATS, index = False)
        print("Done.")

    ## load and pair pitching data
    if os.path.exists(PITCHER_JOINED_STATS):
        print("Joined pitcher stats found. Loading...")
        pitcher_joined_stats = pd.read_csv(PITCHER_JOINED_STATS)
        print("Done.")
    else:
        print("Joined pitcher stats not found. Generating...")
        pitcher_stats = fg_load(PITCHER_STATS)
        ## make copies for merging
        m1_pitcher_copy = pitcher_stats.copy(deep = True)
        m1_pitcher_copy = m1_pitcher_copy[m1_pitcher_copy.year > SPOTRAC_START]
        m1_pitcher_copy['year'] = m1_pitcher_copy['year'] + 1
        m2_pitcher_copy = pitcher_stats.copy(deep = True)
        m2_pitcher_copy['year'] = m2_pitcher_copy['year'] + 2
        pitcher_joined_stats = pd.merge(m1_pitcher_copy,
                                        m2_pitcher_copy,
                                        on = ["year", "fName", "lName"],
                                        how = "outer", suffixes = ["_m1", "_m2"])
        pitcher_joined_stats = pitcher_joined_stats[pitcher_joined_stats.year <= SPOTRAC_END]
        pitcher_joined_stats = pitcher_joined_stats.fillna(0)
        pitcher_joined_stats = pd.merge(pitcher_stats[pitcher_stats.year > SPOTRAC_START + 1],
                                        pitcher_joined_stats,
                                        on = ["year", "fName", "lName"],
                                        how = "outer")
        pitcher_joined_stats = pitcher_joined_stats.fillna(0)
        pitcher_joined_stats.to_csv(PITCHER_JOINED_STATS, index = False)
        print("Done.")

    ## join hitter fg and spotrac data
    if os.path.exists(HITTER_TRAINING_DATA):
        print("Hitter training data found. Loading...")
        hitter_training_data = pd.read_csv(HITTER_TRAINING_DATA)
        print("Done.")
    else:
        print("Hitter training data not found. Generating...")
        hitter_training_data = pd.merge(spotrac_paired_arb_data,
                                        hitter_joined_stats,
                                        on = ["year", "fName", "lName"],
                                        how = "inner")
        hitter_training_data = hitter_training_data[["year", "fName", "lName",
                                                     "yos_by", "level_by", "auValue_by",
                                                     "WAR", "WAR_m1", "WAR_m2",
                                                     "auValue_ay"]]
        hitter_training_data.to_csv(HITTER_TRAINING_DATA, index = False)
        print("Done.")

    ## join pitcher fg and spotrac data
    if os.path.exists(PITCHER_TRAINING_DATA):
        print("Hitter training data found. Loading...")
        pitcher_training_data = pd.read_csv(PITCHER_TRAINING_DATA)
        print("Done.")
    else:
        print("Hitter training data not found. Generating...")
        pitcher_training_data = pd.merge(spotrac_paired_arb_data,
                                        pitcher_joined_stats,
                                        on = ["year", "fName", "lName"],
                                        how = "inner")
        pitcher_training_data = pitcher_training_data[["year", "fName", "lName",
                                                     "yos_by", "level_by", "auValue_by",
                                                     "WAR", "WAR_m1", "WAR_m2",
                                                     "auValue_ay"]]
        pitcher_training_data.to_csv(PITCHER_TRAINING_DATA, index = False)
        print("Done.")

    ### TRAIN MODEL AND MAKE ARB PREDICTIONS ###

    ## train hitter model
    if os.path.exists(HITTER_MODEL):
        print("Hitter model found. Loading...")
        hitter_nn_model = ArbNN(input_vars=5, output_vars=1)
        hitter_nn_model.load_state_dict(torch.load(HITTER_MODEL))
        print("Done.")
    else:
        print("Hitter model not found. Training...")
        hitter_nn_model = nn_model_train(hitter_training_data, "../npl_code/arb_data/hitter-nn")
        torch.save(hitter_nn_model.state_dict(), HITTER_MODEL)
        print("Done.")

    ## train pitcher model
    if os.path.exists(PITCHER_MODEL):
        print("Pitcher model found. Loading...")
        pitcher_nn_model = ArbNN(input_vars=5, output_vars=1)
        pitcher_nn_model.load_state_dict(torch.load(PITCHER_MODEL))
        print("Done.")
    else:
        print("Pitcher model not found. Training...")
        pitcher_nn_model = nn_model_train(pitcher_training_data, "../npl_code/arb_data/pitcher-nn")
        torch.save(pitcher_nn_model.state_dict(), PITCHER_MODEL)
        print("Done.")

    ## hitter predictions
    print("Predicting hitters...")
    arb_hitters = arb_players[~arb_players.pos.isin(["RHP", "LHP"])]
    arb_hitters = arb_hitters[["fName", "lName", "mlbid", "auValue_by", "yos_by"]]
    arb_hitters = pd.merge(arb_hitters,
                           hitter_joined_stats[hitter_joined_stats.year == 2025],
                           on = ["fName", "lName"],
                           how = "inner")
    # predict
    hitter_arb_predict = arb_hitters[["auValue_by", "yos_by", "WAR", "WAR_m1", "WAR_m2"]]
    hitter_arb_predict = hitter_arb_predict.astype("float32")
    hitter_arb_predict = torch.tensor(hitter_arb_predict.values, dtype=torch.float32)
    hitter_predicted = hitter_nn_model(hitter_arb_predict).detach().numpy()
    # re-map and convert
    arb_hitters["auValue_pred"] = hitter_predicted
    arb_hitters["salary_pred"] = arb_hitters["auValue_pred"] * (cur_mean - PREV_NPL_MIN) + PREV_NPL_MIN
    print("Done.")

    ## pitcher predictions
    print("Predicting pitchers...")
    arb_pitchers = arb_players[arb_players.pos.isin(["RHP", "LHP"])]
    arb_pitchers = arb_pitchers[["fName", "lName", "mlbid", "auValue_by", "yos_by"]]
    arb_pitchers = pd.merge(arb_pitchers,
                            pitcher_joined_stats[pitcher_joined_stats.year == 2025],
                            on = ["fName", "lName"],
                            how = "inner")
    # predict
    pitcher_arb_predict = arb_pitchers[["auValue_by", "yos_by", "WAR", "WAR_m1", "WAR_m2"]]
    pitcher_arb_predict = pitcher_arb_predict.astype("float32")
    pitcher_arb_predict = torch.tensor(pitcher_arb_predict.values, dtype=torch.float32)
    pitcher_predicted = pitcher_nn_model(pitcher_arb_predict).detach().numpy()
    # re-map and convert
    arb_pitchers["auValue_pred"] = pitcher_predicted
    arb_pitchers["salary_pred"] = arb_pitchers["auValue_pred"] * (cur_mean - PREV_NPL_MIN) + PREV_NPL_MIN
    print("Done.")

    ### PROCESS DATA FOR OUTPUT ###

    ## add back to new contracts
    for i, row in new_contracts.iterrows():
        if math.isnan(row.iloc[11]): # no 2027 contract previously assigned
            if str(row.mlbid) in arb_hitters.mlbid.tolist():
                player_idx = arb_hitters.index[arb_hitters.mlbid == row.mlbid].tolist()[0]
                new_contracts.at[i, NEW_YEAR_TXT] = arb_hitters.salary_pred[player_idx]
            elif str(row.mlbid) in arb_pitchers.mlbid.tolist():
                player_idx = arb_pitchers.index[arb_pitchers.mlbid == row.mlbid].tolist()[0]
                new_contracts.at[i, NEW_YEAR_TXT] = arb_pitchers.salary_pred[player_idx]

    ### output
    new_contracts.to_csv(NEW_CONTRACT_FILE, index = False)

if __name__ == "__main__":
    main()