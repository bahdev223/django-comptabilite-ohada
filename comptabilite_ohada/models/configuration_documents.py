from django.core.exceptions import ValidationError
from django.db import models


class ConfigurationDocumentsComptables(models.Model):
    """Mapping explicite des documents commerciaux vers le plan SYSCOHADA."""

    entreprise_id = models.CharField(max_length=255, unique=True, db_index=True)
    devise = models.CharField(max_length=10, default="XOF")
    journal_ventes_code = models.CharField(max_length=10, default="VN")
    journal_reglements_code = models.CharField(max_length=10, default="TR")
    compte_client_code = models.CharField(max_length=20)
    compte_produit_defaut_code = models.CharField(max_length=20)
    # Paramètres fournisseurs, facultatifs tant que ce flux n’est pas activé.
    journal_achats_code = models.CharField(max_length=10, default="AC")
    compte_fournisseur_code = models.CharField(max_length=20, blank=True, default="")
    # Mapping JSON explicite : line_type ou product_key -> compte produit.
    comptes_produits = models.JSONField(default=dict, blank=True)
    # Mapping JSON explicite : tax_code ou taux (ex. "18.00") -> compte TVA.
    comptes_tva = models.JSONField(default=dict, blank=True)
    # Clés : nature ou nature:accounting_key ; valeurs : codes du plan de l’entreprise.
    comptes_achats = models.JSONField(default=dict, blank=True)
    # Clés : code TVA ou taux ; valeurs : comptes de TVA déductible.
    comptes_tva_deductible = models.JSONField(default=dict, blank=True)
    actif = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuration comptable des documents"
        verbose_name_plural = "Configurations comptables des documents"

    def clean(self):
        if not self.entreprise_id.strip():
            raise ValidationError({"entreprise_id": "L'identifiant entreprise est obligatoire."})
        if not self.compte_client_code.strip():
            raise ValidationError({"compte_client_code": "Le compte client est obligatoire."})
        if not self.compte_produit_defaut_code.strip():
            raise ValidationError({"compte_produit_defaut_code": "Le compte produit par défaut est obligatoire."})
        if not isinstance(self.comptes_produits, dict):
            raise ValidationError({"comptes_produits": "Un objet de correspondance est attendu."})
        if not isinstance(self.comptes_tva, dict):
            raise ValidationError({"comptes_tva": "Un objet de correspondance est attendu."})
        if not isinstance(self.comptes_achats, dict):
            raise ValidationError({"comptes_achats": "Un objet de correspondance est attendu."})
        if not isinstance(self.comptes_tva_deductible, dict):
            raise ValidationError({"comptes_tva_deductible": "Un objet de correspondance est attendu."})
