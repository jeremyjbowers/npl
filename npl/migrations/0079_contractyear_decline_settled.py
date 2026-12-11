from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0078_playerstatseason_mlb_roster_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="contractyear",
            name="decline_settled",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Roster and cap for this declined option have been applied. "
                    "A second pass does not credit the cap again."
                ),
            ),
        ),
        migrations.AlterField(
            model_name="contractyear",
            name="declined",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "The club filed a decline for this club, player, or vesting option. "
                    "The salary figure stays as written. It does not count as his salary."
                ),
            ),
        ),
    ]
