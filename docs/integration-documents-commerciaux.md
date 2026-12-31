# Intégration des documents commerciaux

## Configuration par entreprise

Créer une instance `ConfigurationDocumentsComptables` pour chaque entreprise qui active la comptabilisation des documents :

- `entreprise_id` : identifiant partagé avec l'application commerciale ;
- `devise` : devise des factures ;
- `journal_ventes_code` : journal de vente existant ;
- `journal_reglements_code` : journal de trésorerie/règlements existant ;
- `compte_client_code` : compte collectif ou sous-compte client ;
- `compte_produit_defaut_code` : compte de produit par défaut ;
- `comptes_produits` : correspondance facultative par clé de produit ou type de ligne ;
- `comptes_tva` : correspondance obligatoire pour chaque code/taux de TVA effectivement utilisé.

Exemple de configuration (les codes doivent être validés dans le plan de l'entreprise) :

```python
ConfigurationDocumentsComptables.objects.create(
    entreprise_id="sahel-001",
    devise="XOF",
    journal_ventes_code="VN",
    journal_reglements_code="TR",
    compte_client_code="411",
    compte_produit_defaut_code="706",
    comptes_produits={
        "classic.product": "701",
        "classic.service": "706",
    },
    comptes_tva={
        "TVA18": "4431",
        "18.00": "4431",
    },
)
```

## Services exposés

### Facture émise

`ComptabilisationDocumentService.comptabiliser_facture(...)`

- Débit compte client pour le TTC.
- Crédit comptes produits pour les montants HT ventilés.
- Crédit comptes de TVA configurés pour les montants de taxe.
- Refuse une ventilation HT + TVA différente du TTC.
- Refuse un exercice fermé ou ne couvrant pas la date.
- Utilise une référence source déterministe par entreprise et facture.

### Facture fournisseur reçue

`ComptabilisationDocumentService.comptabiliser_facture_fournisseur(...)`

- Débit des comptes d'achats/stock/immobilisations selon la nature et la clé de chaque ligne.
- Débit du compte de TVA déductible configuré pour chaque code ou taux lorsque `tax_deductible=true`. Si `tax_deductible=false`, la TVA non récupérable augmente le coût du compte associé à la nature de la ligne.
- Crédit du compte fournisseur pour le TTC.
- Utilise le journal d'achats et une référence source idempotente propres à l'entreprise.
- Refuse une ventilation HT + TVA différente du TTC, un mapping manquant, un exercice fermé ou un compte absent.

Configuration complémentaire dans `ConfigurationDocumentsComptables` :

- `journal_achats_code` : journal d'achats existant.
- `compte_fournisseur_code` : compte collectif fournisseur configuré dans le plan de l'entreprise.
- `comptes_achats` : mapping explicite par nature (`stock`, `charge`, `immobilisation`) ou par `nature:accounting_key`.
- `comptes_tva_deductible` : mapping explicite par code TVA ou taux, utilisé uniquement pour les lignes avec TVA récupérable.

Exemple indicatif — les codes sont à valider dans le plan comptable de l'entreprise :

```python
config.journal_achats_code = "AC"
config.compte_fournisseur_code = "401"
config.comptes_achats = {
    "stock:matiere-premiere": "<compte-stock-configure>",
    "charge": "<compte-charge-configure>",
    "immobilisation": "<compte-immobilisation-configure>",
}
config.comptes_tva_deductible = {
    "TVA18": "<compte-tva-deductible-configure>",
    "18.00": "<compte-tva-deductible-configure>",
}
config.save()
```

Le connecteur écoute `facture_fournisseur_recue`, signal publié par `django-comptes` après réception de l'événement `supplier_invoice.received` provenant de `django-achats`. Une répétition du webhook est traitée de manière idempotente ; si le contenu comptable diffère pour la même facture source, le service refuse de créer une deuxième écriture.

### Règlement de facture

`ComptabilisationDocumentService.comptabiliser_reglement(...)`

- Débit compte SYSCOHADA lié au compte financier.
- Crédit compte client configuré.
- Utilise l'identifiant du mouvement financier comme clé source.
- Ne crédite jamais un compte de produit.

Le handler `django-comptes` appelle ce service uniquement pour un mouvement dont la source est `saheldigital_documents / invoice`, et uniquement si l'écriture de facture correspondante existe déjà.

### Règlement d'une facture fournisseur

Le mouvement de règlement issu de l'engagement fournisseur reste traité par le handler de trésorerie générique, avec un mapping explicite dans `COMPTABILITE_OHADA["TRESORERIE"]["MAPPINGS"]`. Pour la source `django-achats:supplier_invoice`, la contrepartie doit être le compte fournisseur configuré dans le plan de l'entreprise (compte collectif ou sous-compte tiers), et le journal doit être un journal de trésorerie approprié. Le mouvement produit alors un débit fournisseur et un crédit du compte financier. Il ne doit pas être imputé une seconde fois en charge ou en stock : ces montants ont déjà été constatés à la réception de la facture.

### Avoir

`ComptabilisationDocumentService.comptabiliser_avoir(...)`

- Débit comptes produits et TVA selon les lignes de l'avoir.
- Crédit compte client pour le TTC.
- Référence source déterministe par entreprise et avoir.

L'imputation de l'avoir sur une facture est une affectation commerciale ; elle ne crée pas une deuxième écriture. Le remboursement effectif, lorsqu'il existe, doit être un décaissement séparé.

## Limites explicites

- Les comptes et journaux doivent être créés et configurés avant activation.
- Le service ne crée pas de compte SYSCOHADA automatiquement.
- Le service ne devine pas le régime TVA.
- La date d'écriture est la date économique fournie par le document ou le mouvement.
- Les écritures source sont idempotentes : une répétition identique retourne l'écriture existante ; une répétition avec contenu différent est refusée.
- Les écritures sont validées via le service central de partie double.
- La configuration actuelle est un mapping explicite par entreprise ; le lettrage client et la ventilation analytique ne sont pas encore couverts.


### Annulation d'un règlement

`ComptabilisationDocumentService.comptabiliser_annulation_reglement(...)`

Lorsqu'un mouvement financier de règlement de facture est annulé, le handler inverse uniquement l'écriture de règlement qui avait été postée :

- Débit compte client.
- Crédit compte de trésorerie.

L'écriture de vente initiale reste intacte. La référence de l'annulation est déterministe et propre au mouvement d'annulation.


## Contrôles renforcés

Les recherches de comptes, journaux et exercices sont strictement limitées à `entreprise_id`. Aucun compte, journal ou exercice global (identifiant vide) n'est repris automatiquement pour une entreprise : les objets comptables doivent être provisionnés dans le périmètre de cette entreprise.

Un règlement exige que l'écriture de sa facture source existe déjà. Un avoir exige également l'écriture de la facture d'origine. Une annulation de règlement exige l'écriture du règlement initial. Ces préconditions empêchent de créer des écritures isolées qui déséquilibreraient les comptes tiers.

Les dates de règlement et d'annulation sont lues depuis le champ `date` du modèle `MouvementCompte` de `django-comptes`.
