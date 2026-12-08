from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('autobot_api', '0011_summary_replaced_tokens'),
    ]

    operations = [
        migrations.AddField(
            model_name='message',
            name='mode',
            field=models.CharField(blank=True, choices=[('research', 'Research'), ('generation', 'Generation'), ('execution', 'Execution')], max_length=16),
        ),
        migrations.AddField(
            model_name='message',
            name='result_tokens',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
