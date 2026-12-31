# Generated for explicit commercial-document accounting mappings.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("comptabilite_ohada", "0003_alter_comptecomptable_categorie"),
    ]

    operations = [
        migrations.CreateModel(
            name="ConfigurationDocumentsComptables",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("entreprise_id", models.CharField(db_index=True, max_length=255, unique=True)),
                ("devise", models.CharField(default="XOF", max_length=10)),
                ("journal_ventes_code", models.CharField(default="VN", max_length=10)),
                ("compte_client_code", models.CharField(max_length=20)),
                ("compte_produit_defaut_code", models.CharField(max_length=20)),
                ("comptes_produits", models.JSONField(blank=True, default=dict)),
                ("comptes_tva", models.JSONField(blank=True, default=dict)),
                ("actif", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "Configuration comptable des documents",
                "verbose_name_plural": "Configurations comptables des documents",
            },
        ),
    ]
