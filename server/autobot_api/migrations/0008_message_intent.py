# Additive: one nullable column, no backfill, no lock-heavy rewrite.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('autobot_api', '0007_docchunk_sagecode_source'),
    ]

    operations = [
        migrations.AddField(
            model_name='message',
            name='intent',
            field=models.CharField(blank=True, max_length=40, null=True),
        ),
    ]
