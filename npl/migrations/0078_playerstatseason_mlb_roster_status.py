from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("npl", "0077_transactionproposal_deny_note"),
    ]

    operations = [
        migrations.AddField(
            model_name="playerstatseason",
            name="current_mlb_roster_status",
            field=models.CharField(
                blank=True,
                default="",
                help_text="MLB depth-chart roster status from ULMG. The player roster line prefers this over the FanGraphs roster status.",
                max_length=255,
            ),
        ),
    ]
