from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('autobot_api', '0010_summary_cost_and_model_limits'),
    ]

    operations = [
        migrations.AddField(
            model_name='summary',
            name='replaced_tokens',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
