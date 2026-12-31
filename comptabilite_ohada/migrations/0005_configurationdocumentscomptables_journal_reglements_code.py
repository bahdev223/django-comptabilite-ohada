from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("comptabilite_ohada", "0004_configurationdocumentscomptables"),
    ]

    operations = [
        migrations.AddField(
            model_name="configurationdocumentscomptables",
            name="journal_reglements_code",
            field=models.CharField(default="TR", max_length=10),
        ),
    ]
