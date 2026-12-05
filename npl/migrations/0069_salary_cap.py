# The league salary cap is one whole-dollar figure for a season.

from django.db import migrations, models


# Known caps only. 2027 is $186.9 million, stored as 186900000 dollars.
SALARY_CAPS = (
    (2026, 182_462_308),
    (2027, 186_900_000),
)


def seed_salary_caps(apps, schema_editor):
    SalaryCap = apps.get_model("npl", "SalaryCap")
    Season = apps.get_model("npl", "Season")
    for year, amount in SALARY_CAPS:
        SalaryCap.objects.update_or_create(season=year, defaults={"amount": amount})
        Season.objects.filter(year=year).update(salary_cap=amount)


def unseed_salary_caps(apps, schema_editor):
    SalaryCap = apps.get_model("npl", "SalaryCap")
    SalaryCap.objects.filter(season__in=[year for year, _amount in SALARY_CAPS]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0068_merge_0067_scheduled_jobs_0067_sim_ratings_and_usage"),
    ]

    operations = [
        migrations.CreateModel(
            name="SalaryCap",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("active", models.BooleanField(default=True)),
                ("created", models.DateTimeField(auto_now_add=True, null=True)),
                ("last_modified", models.DateTimeField(auto_now=True, null=True)),
                (
                    "season",
                    models.IntegerField(
                        help_text="Season year. One cap covers that whole season.",
                        unique=True,
                    ),
                ),
                (
                    "amount",
                    models.IntegerField(help_text="Salary cap in whole dollars."),
                ),
            ],
            options={
                "verbose_name": "salary cap",
                "verbose_name_plural": "salary caps",
                "ordering": ["-season"],
            },
        ),
        migrations.RunPython(seed_salary_caps, unseed_salary_caps),
    ]
