# The league's qualifying offer salary is one whole-dollar figure per season,
# set by directors the same way as the salary cap.

from django.db import migrations, models


def copy_season_figures(apps, schema_editor):
    """Keep any QO salary already typed on a season row."""
    Season = apps.get_model("npl", "Season")
    QualifyingOfferAmount = apps.get_model("npl", "QualifyingOfferAmount")
    for year, amount in Season.objects.exclude(qo_salary__isnull=True).values_list("year", "qo_salary"):
        if year is not None:
            QualifyingOfferAmount.objects.get_or_create(season=year, defaults={"amount": amount})


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0083_draftpick_rule4_slots"),
    ]

    operations = [
        migrations.CreateModel(
            name="QualifyingOfferAmount",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("active", models.BooleanField(default=True)),
                ("created", models.DateTimeField(auto_now_add=True, null=True)),
                ("last_modified", models.DateTimeField(auto_now=True, null=True)),
                (
                    "season",
                    models.IntegerField(
                        help_text="Season year the one-year qualifying offer covers. The 2026-27 offseason offers are for 2027.",
                        unique=True,
                    ),
                ),
                ("amount", models.IntegerField(help_text="Qualifying offer salary in whole dollars.")),
            ],
            options={
                "verbose_name": "qualifying offer amount",
                "verbose_name_plural": "qualifying offer amounts",
                "ordering": ["-season"],
            },
        ),
        migrations.RunPython(copy_season_figures, migrations.RunPython.noop),
    ]
