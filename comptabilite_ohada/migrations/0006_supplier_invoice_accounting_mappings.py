from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("comptabilite_ohada", "0005_configurationdocumentscomptables_journal_reglements_code"),
    ]

    operations = [
        migrations.AddField(
            model_name="configurationdocumentscomptables",
            name="journal_achats_code",
            field=models.CharField(default="AC", max_length=10),
        ),
        migrations.AddField(
            model_name="configurationdocumentscomptables",
            name="compte_fournisseur_code",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="configurationdocumentscomptables",
            name="comptes_achats",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="configurationdocumentscomptables",
            name="comptes_tva_deductible",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
