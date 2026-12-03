# Additive: one nullable JSON column, no backfill, no lock-heavy rewrite.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('autobot_api', '0008_message_intent'),
    ]

    operations = [
        migrations.AddField(
            model_name='message',
            name='mentions',
            field=models.JSONField(blank=True, null=True),
        ),
    ]
