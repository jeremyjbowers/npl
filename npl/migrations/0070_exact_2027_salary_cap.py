# 0069 stored 2027 as the rounded $186.9 million. The exact cap is $186,928,269.
# Databases that already ran that seed need this correction. A fresh install
# gets the exact figure from 0069, and this update leaves that row as it is.

from django.db import migrations


ROUNDED_2027_CAP = 186_900_000
EXACT_2027_CAP = 186_928_269


def set_exact_2027_cap(apps, schema_editor):
    SalaryCap = apps.get_model("npl", "SalaryCap")
    Season = apps.get_model("npl", "Season")
    SalaryCap.objects.filter(season=2027, amount=ROUNDED_2027_CAP).update(amount=EXACT_2027_CAP)
    # The seed also copied the cap onto the season. Leave a sheet-loaded
    # figure alone unless it is still the rounded amount.
    Season.objects.filter(year=2027, salary_cap=ROUNDED_2027_CAP).update(salary_cap=EXACT_2027_CAP)


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0069_salary_cap"),
    ]

    operations = [
        # No reverse. 0069 now seeds the exact figure, so putting the rounded
        # amount back would be wrong on a database created from these files.
        migrations.RunPython(set_exact_2027_cap, migrations.RunPython.noop),
    ]
