from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0073_five_plus_service"),
    ]

    operations = [
        migrations.AddField(
            model_name="contractyear",
            name="declined",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "The club filed a decline for this club, player, or vesting option. "
                    "The salary figure stays as written."
                ),
            ),
        ),
    ]
