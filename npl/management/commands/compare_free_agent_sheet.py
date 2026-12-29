"""Read-only: who the site's free-agent pool adds or drops against the sheet's Free Agents tab."""

from django.core.management.base import BaseCommand
from django.db.models import Q

from npl import free_agent_pool, free_agents, models


def _reason(player, debuted_ids, recent_ids):
    if player is None:
        return "not in the site's players"
    if player.is_owned:
        return f"owned ({player.team.short_name if player.team else 'no club'})"
    if player.roster_retired:
        return "marked retired"
    if player.mlb_id not in debuted_ids:
        return "has not debuted in MLB"
    if player.mlb_id not in recent_ids:
        return "no stat line in the last three seasons"
    return "other"


class Command(BaseCommand):
    help = (
        "Read-only. Compare the site's free-agent pool with the league sheet's Free Agents tab: "
        "players the site adds, players it drops (with the reason), and sheet players with no "
        "MLB line in the last completed season. Changes nothing. --names caps the names printed per group."
    )

    def add_arguments(self, parser):
        parser.add_argument("--names", type=int, default=400, help="Most names to print per group.")

    def handle(self, *args, **options):
        limit = options["names"]
        sheet = free_agents.load_free_agent_sheet()
        if sheet["error"]:
            self.stderr.write(sheet["error"])
            return
        pool_of = {}
        for section in sheet["sections"]:
            for row in section["players"]:
                if row["mlb_id"]:
                    pool_of.setdefault(row["mlb_id"], section["title"])
        site = {p.mlb_id: p for p in free_agent_pool.free_agent_players()}
        last = free_agent_pool.last_completed_season()

        sheet_players = {
            p.mlb_id: p
            for start in range(0, len(pool_of), 1000)
            for p in models.Player.objects.filter(mlb_id__in=list(pool_of)[start : start + 1000]).select_related("team")
        }
        mlb_lines = free_agent_pool._mlb_lines()
        debuted_ids = set(
            models.Player.objects.filter(mlb_id__in=list(sheet_players))
            .filter(
                Q(fg_is_mlb40man=True)
                | Q(has_appeared_in_majors=True)
                | Q(service_time__gt=0)
                | Q(mlb_debut_date__isnull=False)
                | Q(mlb_id__in=mlb_lines.values("player_id"))
            )
            .values_list("mlb_id", flat=True)
        )
        recent_ids = set(
            free_agent_pool._real_lines(
                models.PlayerStatSeason.objects.filter(
                    season__gte=last - free_agent_pool.RECENT_SEASONS + 1, season__lte=last
                )
            ).values_list("player_id", flat=True)
        )
        last_mlb_ids = set(mlb_lines.filter(season=last).values_list("player_id", flat=True))

        self.stdout.write(f"Site pool: {len(site)}. Sheet players with an MLB#: {len(pool_of)}.")

        added = sorted((p for i, p in site.items() if i not in pool_of), key=lambda p: (p.last_name or "", p.name))
        self.stdout.write(f"\nADDED by the site (not on the sheet): {len(added)}")
        for p in added[:limit]:
            self.stdout.write(f"  {p.name} ({p.mlb_id}, {p.mlb_org or '-'}, MLS {p.mls_time or '-'})")

        dropped = {}
        for mlb_id, title in pool_of.items():
            if mlb_id in site:
                continue
            reason = _reason(sheet_players.get(mlb_id), debuted_ids, recent_ids)
            dropped.setdefault(title, {}).setdefault(reason, []).append(mlb_id)
        self.stdout.write("\nDROPPED by the site, by sheet pool and reason:")
        for title, reasons in dropped.items():
            for reason, ids in sorted(reasons.items()):
                self.stdout.write(f"  {title} | {reason}: {len(ids)}")
                if title.startswith("PREVIOUS") and reason in ("not in the site's players", "has not debuted in MLB"):
                    continue
                for mlb_id in ids[:limit]:
                    p = sheet_players.get(mlb_id)
                    self.stdout.write(f"    {p.name if p else '?'} ({mlb_id})")

        kept_no_line = sorted(
            (p for i, p in site.items() if i in pool_of and i not in last_mlb_ids),
            key=lambda p: (p.last_name or "", p.name),
        )
        self.stdout.write(f"\nKEPT but no MLB line in {last}: {len(kept_no_line)}")
        for p in kept_no_line[:limit]:
            self.stdout.write(f"  {p.name} ({p.mlb_id}) [{pool_of[p.mlb_id]}]")
