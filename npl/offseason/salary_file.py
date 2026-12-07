"""Read the once-a-year arbitration salary file.

``scripts/lukas/generate_salaries.py`` trains the net and writes
``data/lukas/npl_2027_salaries.csv``. This module only reads that CSV.
Nothing here imports PyTorch, scikit-learn, or plotnine. The hourly
roster reload does not call it.
"""

import csv
from pathlib import Path

from npl import models

SALARY_FILE = Path(__file__).resolve().parents[2] / "data" / "lukas" / "npl_2027_salaries.csv"
# One training run, for this season. A later year needs its own file.
SALARY_FILE_YEAR = 2027

COLUMNS = (
    "mlb_id",
    "name",
    "team",
    "position",
    "service",
    "roster_status",
    "salary_2026",
    "sheet_2027",
    "projected_2027",
    "salary_class",
    "source",
)


def _blank_int(text):
    text = (text or "").strip()
    if not text:
        return None
    return int(text)


def read_salaries(path=None):
    """Rows from the salary file. Blank money cells are None."""
    path = Path(path) if path else SALARY_FILE
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise ValueError(f"{path} is missing the salary columns.")
        rows = []
        for raw in reader:
            rows.append(
                {
                    "mlb_id": raw["mlb_id"].strip(),
                    "name": raw["name"].strip(),
                    "team": raw["team"].strip(),
                    "position": raw["position"].strip(),
                    "service": raw["service"].strip(),
                    "roster_status": raw["roster_status"].strip(),
                    "salary_2026": _blank_int(raw["salary_2026"]),
                    "sheet_2027": _blank_int(raw["sheet_2027"]),
                    "projected_2027": _blank_int(raw["projected_2027"]),
                    "salary_class": raw["salary_class"].strip(),
                    "source": raw["source"].strip(),
                }
            )
    return rows


def apply_salaries(rows, year, *, overwrite=True):
    """Write projected amounts onto contract years. Blank projections are skipped.

    ``overwrite`` replaces a year that is already stored. The one-time load
    does that. Turnover passes False so a second run, and a salary already
    posted on the contract, stay as they are.
    """
    classes = {key for key, _label in models.ContractYear.SALARY_CLASSES}
    written = 0
    missing_player = 0
    missing_contract = 0
    skipped = 0
    left = 0
    for row in rows:
        amount = row["projected_2027"]
        klass = row["salary_class"] or "guaranteed"
        if amount is None or klass not in classes:
            skipped += 1
            continue
        try:
            player = models.Player.objects.get(mlb_id=row["mlb_id"])
        except models.Player.DoesNotExist:
            missing_player += 1
            continue
        contract = player.contract
        if contract is None:
            contract = models.Contract.objects.filter(player=player).order_by("id").first()
        if contract is None:
            missing_contract += 1
            continue
        current = models.ContractYear.objects.filter(contract=contract, year=year).order_by("id").first()
        if current is None:
            models.ContractYear.objects.create(
                contract=contract,
                year=year,
                amount=amount,
                salary_class=klass,
            )
            written += 1
        elif overwrite:
            current.amount = amount
            current.salary_class = klass
            current.save(update_fields=["amount", "salary_class"])
            written += 1
        else:
            left += 1
    return {
        "written": written,
        "missing_player": missing_player,
        "missing_contract": missing_contract,
        "skipped": skipped,
        "left": left,
    }
