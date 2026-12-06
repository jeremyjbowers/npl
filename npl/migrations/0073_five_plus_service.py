from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0072_site_admin"),
    ]

    operations = [
        migrations.AddField(
            model_name="player",
            name="five_plus_service",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Five or more years of service (5.000). He will not accept an outright "
                    "assignment. The flag stays set if he is released and repurchased."
                ),
            ),
        ),
    ]
