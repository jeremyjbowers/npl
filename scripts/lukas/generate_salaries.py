"""Train Lukas's arbitration net once and write the salary file.

Run from the repo root with the training libraries installed in the local
environment. This is not a site command and not a scheduled job. The site
reads data/lukas/npl_2027_salaries.csv and does not import PyTorch.

    MPLBACKEND=Agg .venv/bin/python scripts/lukas/generate_salaries.py

The roster tabs are the public workbook. Service is the MLS already on those
tabs. His service-time pull is not in this repo, so this does not recompute
days. A year after 2027 on the tab is a signed deal and is kept. Everyone
else is priced with his pre-arbitration schedule or the net. The net is
joined to FanGraphs on the MLB id. The tab stores names as last, first.
"""

import csv
import os
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlretrieve

os.environ.setdefault("MPLBACKEND", "Agg")
os.environ["CUDA_VISIBLE_DEVICES"] = ""

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lukas"))

import numpy as np
import pandas as pd
import torch

import npl_arb

SHEET = "1On6uRXLRQ3pzl2FHYRgWKCedsCdl6UNbNaSF6pwlGiw"
TABS = [
    "Cheddar #1",
    "Valkyries #2",
    "Speedsters #3",
    "Perwar #4",
    "DockHounds #5",
    "King #6",
    "Kodiaks #7",
    "Rats #8",
    "Bears #9",
    "TOOTBLANs #10",
    "Orphans #11",
    "Ducksnorts #12",
    "GmbH #13",
    "Hitmen #14",
    "Tobacconists #15",
    "Quails #16",
    "Calling #17",
    "Bulldog #18",
    "Ropes #19",
    "Starks #20",
    "Guys #21",
    "McFlys #22",
    "Bosses #23",
    "Villagers #24",
]
SECTIONS = (
    "7-DAY INJURED LIST",
    "56-DAY INJURED LIST",
    "END OF SEASON INJURED LIST",
    "RESTRICTED LIST",
    "TRIPLE-A",
    "DOUBLE-A",
    "SINGLE-A",
    "ON OPTION",
    "ASSIGNED OUTRIGHT",
    "FOREIGN",
    "RETIRED",
    "NON-ROSTER",
    "ACTIVE ROSTER",
)
PREV_MIN = npl_arb.PREV_NPL_MIN
NEW_MIN = npl_arb.NEW_NPL_MIN
OUT = ROOT / "data" / "lukas" / "npl_2027_salaries.csv"


def _dollars(amount):
    return int(Decimal(str(amount)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def pre_arb(prior, service, outright, non_roster, super_two):
    if prior is None:
        return NEW_MIN
    if super_two is not None and service < super_two and (outright or non_roster):
        return max(prior, NEW_MIN)
    if service < 1:
        return max(_dollars(Decimal(prior) * Decimal("1.05")), NEW_MIN)
    if service < 2:
        return max(_dollars(Decimal(prior) * Decimal("1.10")), NEW_MIN)
    if super_two is not None and service < super_two:
        return max(_dollars(Decimal(prior) * Decimal("1.15")), NEW_MIN)
    return None


def salary_class(service):
    if service < 1:
        return "pre_arb_0"
    if service < 2:
        return "pre_arb_1"
    if service < 6:
        return "pre_arb_2"
    return "arbitration"


def section_of(row):
    for cell in row:
        text = cell.strip().upper()
        if not text:
            continue
        for title in SECTIONS:
            if text == title or text.startswith(title + " "):
                return title
        return None
    return None


def money(text):
    text = (text or "").strip().replace("$", "").replace(",", "")
    if not text or text in {"-", "QO"} or not text[0].isdigit():
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value == float("inf"):
        return None
    return int(round(value))


def service_of(text):
    text = (text or "").strip().replace(",", "")
    if not text or text in {"-", "QO"}:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value >= 100:
        return None
    return value


def year_columns(rows):
    """The player header is the row that names 2026 and 2027 together.

    Summary rows above it name one year each. Those are not salary columns.
    """
    for row in rows:
        found = {}
        for index, cell in enumerate(row):
            text = cell.strip()
            if len(text) == 4 and text.isdigit() and text.startswith("20"):
                found[int(text)] = index
        if 2026 in found and 2027 in found:
            return found
    return {}


def load_tab(path, team):
    with path.open(newline="") as handle:
        rows = list(csv.reader(handle))
    years = year_columns(rows)
    players = []
    section = "ACTIVE ROSTER"
    for row in rows:
        found = section_of(row)
        if found:
            section = found
            continue
        if len(row) < 7:
            continue
        name = row[1].strip()
        mlb_id = row[3].strip() if len(row) > 3 else ""
        if "," not in name or not mlb_id.isdigit():
            continue
        service = service_of(row[6] if len(row) > 6 else "")
        if service is None:
            continue
        salaries = {year: money(row[index]) if index < len(row) else None for year, index in years.items()}
        players.append(
            {
                "mlb_id": mlb_id,
                "name": name,
                "team": team,
                "position": row[4].strip() if len(row) > 4 else "",
                "service": service,
                "roster_status": section,
                "salary_2026": salaries.get(2026),
                "sheet_2027": salaries.get(2027),
                "later_year": any(salaries.get(year) is not None for year in years if year >= 2028),
            }
        )
    return players


def download_tabs():
    folder = Path("/tmp/npl-sheets")
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for team in TABS:
        dest = folder / (team.replace(" ", "_").replace("#", "") + ".csv")
        if not dest.exists() or dest.stat().st_size < 1000:
            url = (
                "https://docs.google.com/spreadsheets/d/"
                + SHEET
                + "/gviz/tq?tqx=out:csv&sheet="
                + quote(team)
            )
            urlretrieve(url, dest)
        paths.append((team, dest))
    return paths


def build_training():
    paired = pd.read_csv(npl_arb.SPOTRAC_PAIRED_FILE)
    hitters = _joined(npl_arb.fg_load(npl_arb.HITTER_STATS))
    pitchers = _joined(npl_arb.fg_load(npl_arb.PITCHER_STATS))
    hitter_train = _training(paired, hitters)
    pitcher_train = _training(paired, pitchers)
    return hitters, pitchers, hitter_train, pitcher_train


def _joined(stats):
    start = npl_arb.SPOTRAC_START
    end = npl_arb.SPOTRAC_END
    prior = stats[stats.year > start].copy()
    prior["year"] = prior["year"] + 1
    two_back = stats.copy()
    two_back["year"] = two_back["year"] + 2
    joined = pd.merge(prior, two_back, on=["year", "fName", "lName"], how="outer", suffixes=["_m1", "_m2"])
    joined = joined[joined.year <= end].fillna(0)
    current = stats[stats.year > start + 1]
    joined = pd.merge(current, joined, on=["year", "fName", "lName"], how="outer").fillna(0)
    return joined


def _training(paired, joined):
    frame = pd.merge(paired, joined, on=["year", "fName", "lName"], how="inner")
    return frame[
        ["year", "fName", "lName", "yos_by", "level_by", "auValue_by", "WAR", "WAR_m1", "WAR_m2", "auValue_ay"]
    ]


def train(frame, prefix):
    torch.manual_seed(0)
    np.random.seed(0)
    original = npl_arb.train_test_split

    def seeded(*args, **kwargs):
        kwargs.setdefault("random_state", 0)
        return original(*args, **kwargs)

    npl_arb.train_test_split = seeded
    try:
        return npl_arb.nn_model_train(frame, prefix)
    finally:
        npl_arb.train_test_split = original


def _seasons(path):
    raw = pd.read_csv(path)
    raw = raw.dropna(subset=["MLBAMID"])
    raw["mlb_id"] = raw["MLBAMID"].astype(int).astype(str)
    raw["year"] = raw["Season"].astype(int)
    raw["WAR"] = pd.to_numeric(raw["WAR"], errors="coerce").fillna(0.0)
    return raw.groupby(["year", "mlb_id"], as_index=False)["WAR"].sum()


def _joined_by_id(stats):
    """Same year shift as his name join, keyed by MLB id.

    A 2024 season becomes the prior year on the 2025 row. A 2023 season
    becomes two years back. Missing WAR is zero.
    """
    start = npl_arb.SPOTRAC_START
    end = npl_arb.SPOTRAC_END
    prior = stats[stats.year > start].copy()
    prior["year"] = prior["year"] + 1
    two_back = stats.copy()
    two_back["year"] = two_back["year"] + 2
    joined = pd.merge(prior, two_back, on=["year", "mlb_id"], how="outer", suffixes=["_m1", "_m2"])
    joined = joined[joined.year <= end]
    current = stats[stats.year > start + 1]
    joined = pd.merge(current, joined, on=["year", "mlb_id"], how="outer")
    for column in ("WAR", "WAR_m1", "WAR_m2"):
        joined[column] = joined[column].fillna(0.0)
    return joined


def score(model, players, joined, mean_salary):
    if not players:
        return {}
    frame = pd.DataFrame(players)
    year = joined[joined.year == 2025].drop_duplicates(["mlb_id"])
    merged = pd.merge(frame, year, on="mlb_id", how="inner")
    if merged.empty:
        return {}
    features = merged[["auValue_by", "yos_by", "WAR", "WAR_m1", "WAR_m2"]].astype("float32")
    tensor = torch.tensor(features.values, dtype=torch.float32)
    model.eval()
    with torch.no_grad():
        predicted = model(tensor).detach().numpy().reshape(-1)
    salaries = predicted * (mean_salary - PREV_MIN) + PREV_MIN
    return {mlb_id: _dollars(amount) for mlb_id, amount in zip(merged["mlb_id"], salaries)}


def main():
    print("Building training data...")
    _hitters, _pitchers, hitter_train, pitcher_train = build_training()
    print(f"Hitter rows {len(hitter_train)}, pitcher rows {len(pitcher_train)}")
    plots = Path("/tmp/npl-arb-plots")
    plots.mkdir(parents=True, exist_ok=True)
    print("Training hitters...")
    hitter_model = train(hitter_train, str(plots / "hitter-nn"))
    print("Training pitchers...")
    pitcher_model = train(pitcher_train, str(plots / "pitcher-nn"))

    players = []
    for team, path in download_tabs():
        found = load_tab(path, team)
        print(f"{team}: {len(found)} players")
        players.extend(found)
    by_id = {}
    for player in players:
        by_id.setdefault(player["mlb_id"], player)
    players = list(by_id.values())

    salaries = [player["salary_2026"] for player in players if player["salary_2026"] is not None]
    mean_salary = round(sum(salaries) / len(salaries), 0) if salaries else PREV_MIN
    figures = [player["service"] for player in players]
    band = sorted(figure for figure in figures if 2 <= figure < 3)
    super_two = band[min(int(len(band) * 78 / 100), len(band) - 1)] if band else None
    print(f"2026 mean ${mean_salary:,.0f}, Super Two {super_two}")

    arb_hitters = []
    arb_pitchers = []
    for player in players:
        if player["later_year"] and player["sheet_2027"] is not None:
            continue
        if player["service"] >= 6:
            continue
        amount = pre_arb(
            player["salary_2026"],
            player["service"],
            player["roster_status"] == "ASSIGNED OUTRIGHT",
            player["roster_status"] == "NON-ROSTER",
            super_two,
        )
        if amount is not None:
            continue
        prior = player["salary_2026"] if player["salary_2026"] is not None else PREV_MIN
        row = {
            "mlb_id": player["mlb_id"],
            "auValue_by": (prior - PREV_MIN) / (mean_salary - PREV_MIN),
            "yos_by": player["service"],
        }
        if player["position"] in {"RHP", "LHP"}:
            arb_pitchers.append(row)
        else:
            arb_hitters.append(row)

    hitter_pay = score(hitter_model, arb_hitters, _joined_by_id(_seasons(npl_arb.HITTER_STATS)), mean_salary)
    pitcher_pay = score(pitcher_model, arb_pitchers, _joined_by_id(_seasons(npl_arb.PITCHER_STATS)), mean_salary)
    modeled = {**hitter_pay, **pitcher_pay}

    rows = []
    for player in sorted(players, key=lambda item: (item["team"], item["name"])):
        service = player["service"]
        outright = player["roster_status"] == "ASSIGNED OUTRIGHT"
        non_roster = player["roster_status"] == "NON-ROSTER"
        if player["later_year"] and player["sheet_2027"] is not None:
            projected = player["sheet_2027"]
            source = "signed"
            klass = "guaranteed"
        elif service >= 6 and player["sheet_2027"] is not None:
            projected = player["sheet_2027"]
            source = "signed"
            klass = "guaranteed"
        elif service >= 6:
            projected = None
            source = "free_agent"
            klass = ""
        else:
            amount = pre_arb(player["salary_2026"], service, outright, non_roster, super_two)
            if amount is not None:
                projected = amount
                source = "minimum" if player["salary_2026"] is None else "pre_arb"
                klass = salary_class(service)
            elif player["mlb_id"] in modeled:
                projected = max(modeled[player["mlb_id"]], NEW_MIN)
                source = "arbitration"
                klass = "arbitration"
            elif player["sheet_2027"] is not None:
                projected = player["sheet_2027"]
                source = "sheet"
                klass = "arbitration"
            else:
                projected = None
                source = "unmatched"
                klass = "arbitration"
        rows.append(
            {
                "mlb_id": player["mlb_id"],
                "name": player["name"],
                "team": player["team"],
                "position": player["position"],
                "service": f"{service:.3f}",
                "roster_status": player["roster_status"],
                "salary_2026": "" if player["salary_2026"] is None else player["salary_2026"],
                "sheet_2027": "" if player["sheet_2027"] is None else player["sheet_2027"],
                "projected_2027": "" if projected is None else projected,
                "salary_class": klass,
                "source": source,
            }
        )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    counts = {}
    for row in rows:
        counts[row["source"]] = counts.get(row["source"], 0) + 1
    print(f"Wrote {OUT} ({len(rows)} players) {counts}")


if __name__ == "__main__":
    main()
