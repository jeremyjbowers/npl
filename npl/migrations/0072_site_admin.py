from django.db import migrations


def grant(apps, schema_editor):
    from npl.directors import grant_site_admins

    _, missing = grant_site_admins()
    if missing:
        print("No login account yet for: " + ", ".join(missing))


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0071_roster_reload_job"),
    ]

    operations = [
        migrations.RunPython(grant, migrations.RunPython.noop),
    ]
