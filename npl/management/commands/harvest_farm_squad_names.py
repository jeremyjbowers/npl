"""Copy Triple-A, Double-A, and Single-A squad names off the roster tabs.

Reads only those section headers. Does not load players, salaries, cash,
or club membership. Without --confirm, prints the names and writes nothing.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from npl import models, utils
from npl.farm_squads import (
    apply_farm_squad_names,
    csv_path_for_tab,
    grid_from_csv,
    names_from_grid,
    tabs_for_team,
)


class Command(BaseCommand):
    help = (
        "Read each club tab's Triple-A, Double-A, and Single-A squad names "
        "and store them on the club. Arguments: --confirm, --from-dir, --overwrite. "
        "Without --confirm, nothing is written. Only those three names are saved. "
        "A name already stored, including one edited in admin, is left alone "
        "unless --overwrite is passed."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Write the names onto each club. Omit to print the list only.",
        )
        parser.add_argument(
            "--from-dir",
            dest="from_dir",
            help="Read local CSV copies of the club tabs instead of the live workbook.",
        )
        parser.add_argument(
            "--overwrite",
            action="store_true",
            help="Replace squad names already stored on the club.",
        )

    def handle(self, *args, **options):
        confirm = options["confirm"]
        from_dir = options.get("from_dir")
        overwrite = options["overwrite"]
        found = 0
        missing = 0
        written = 0

        for team in models.Team.objects.filter(active=True).order_by("full_name"):
            tab, grid = self._grid_for(team, from_dir)
            label = team.short_name or team.full_name or str(team.pk)
            if grid is None:
                missing += 1
                self.stdout.write(f"{label}: no roster tab found.")
                continue
            names = names_from_grid(grid)
            parts = []
            absent = []
            for key, title in (
                ("triple_a", "AAA"),
                ("double_a", "AA"),
                ("single_a", "A"),
            ):
                value = names.get(key)
                if value:
                    parts.append(f"{title} {value}")
                    found += 1
                else:
                    absent.append(title)
                    missing += 1
            line = f"{label} ({tab}): " + ("; ".join(parts) if parts else "no squad names")
            if absent:
                line += f". Missing: {', '.join(absent)}"
            self.stdout.write(line)
            if confirm:
                changed = apply_farm_squad_names(team, names, overwrite=overwrite)
                if changed:
                    written += 1

        if confirm:
            self.stdout.write(f"Wrote names for {written} clubs.")
        else:
            self.stdout.write("Pass --confirm to store these names.")
        self.stdout.write(f"Names found: {found}. Missing names: {missing}.")

    def _grid_for(self, team, from_dir):
        last_tab = None
        for tab in tabs_for_team(team):
            last_tab = tab
            grid = self._read_tab(tab, from_dir)
            if grid:
                return tab, grid
        return last_tab, None

    def _read_tab(self, tab, from_dir):
        if from_dir:
            path = csv_path_for_tab(from_dir, tab)
            if path is None:
                return None
            return grid_from_csv(path)
        try:
            # Column B holds the section headers. Nothing else is needed.
            return utils.get_sheet(
                settings.ROSTER_SHEET_ID, f"{tab}!B:B", value_cutoff=None
            )
        except Exception as exc:
            raise CommandError(f"Could not read {tab}: {exc}") from exc
