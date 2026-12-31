# django-comptabilite-ohada

Paquet Django pour la comptabilité OHADA/SYSCOHADA en partie double.

## Fonctionnalités

- Plan comptable SYSCOHADA (classes 1 à 8)
- Écritures comptables en partie double avec validation
- Journaux auxiliaires (Ventes, Achats, Trésorerie, Banque, Caisse, OD, etc.)
- Balance générale, Grand livre
- Bilan et Compte de résultat
- Gestion des exercices comptables (ouverture, clôture, réouverture)
- Immobilisations et amortissements (linéaire, dégressif)
- Rapprochement bancaire
- Multi-société
- Export CSV
- API REST complète (DRF)
- Intégration signal-based avec django-comptes
- Moteur de règles comptables

## Installation

```bash
pip install django-comptabilite-ohada
```

Ou depuis GitHub :
```bash
pip install git+https://github.com/bahdev223/django-comptabilite-ohada.git
```

## Configuration

```python
# settings.py
INSTALLED_APPS = [
    ...
    'comptabilite_ohada',
]

COMPTABILITE_OHADA = {
    'API_ENABLED': True,
    'COMPTES_INTEGRATION_ENABLED': True,
    'DEVISE_PAR_DEFAUT': 'XAF',
    'AUTO_CREATE_JOURNAUX': True,
    'AUTO_CREATE_EXERCICE': True,
}
```

### Migrations

```bash
python manage.py migrate comptabilite_ohada
```

### Charger le plan comptable SYSCOHADA

```bash
python manage.py charger_plan_comptable
```

## Utilisation

### URLs

```python
from django.urls import include, path

urlpatterns = [
    path('comptabilite/', include('comptabilite_ohada.urls')),
]
```

### API REST

- `GET /api/comptabilite/comptes/` — Liste des comptes
- `POST /api/comptabilite/ecritures/` — Créer une écriture
- `GET /api/comptabilite/ecritures/balance/` — Balance
- `GET /api/comptabilite/ecritures/grand_livre/` — Grand livre
- `GET /api/comptabilite/ecritures/bilan/` — Bilan
- `GET /api/comptabilite/ecritures/compte_resultat/` — Compte de résultat
- `POST /api/comptabilite/ecritures/<id>/valider/` — Valider une écriture
- `POST /api/comptabilite/exercices/<id>/cloturer/` — Clôturer un exercice

## Intégration avec django-comptes

Quand un mouvement est créé dans django-comptes, `django-comptabilite-ohada` crée automatiquement les écritures comptables correspondantes via les signaux Django.

Activation dans les settings :
```python
COMPTABILITE_OHADA = {
    'COMPTES_INTEGRATION_ENABLED': True,
}
```

## Licence

MIT


### Règlements provenant d'une facture commerciale

Les mouvements émis avec :

- `source_system="saheldigital_documents"`
- `source_type="invoice"`

ne sont volontairement pas transformés par le handler générique en vente au compte 706. Un règlement de facture n'est pas une nouvelle vente : la vente doit être comptabilisée à l'émission de la facture, puis le règlement doit solder le compte client.

Le connecteur documentaire doit donc fournir les comptes de tiers, de produits et de TVA nécessaires à l'écriture d'émission, puis le compte client et le compte de trésorerie nécessaires à l'écriture de règlement. Tant que cette configuration n'est pas fournie, le moteur préfère ne pas créer d'écriture erronée plutôt que d'inventer une imputation.

Les handlers de signaux sont enregistrés avec `weak=False` et des identifiants stables afin de rester connectés après l'initialisation de l'application.

## Intégration des engagements de trésorerie

Les règlements liés à un `EngagementTresorerie` sont reçus via le signal synchrone `transaction_realisee_en_cours`. Ils ne passent pas par le handler générique vente/charge : le moteur doit disposer d'une imputation explicite et validée, faute de quoi le règlement est annulé.

Configuration minimale dans `settings.py` :

```python
COMPTABILITE_OHADA = {
    "COMPTES_INTEGRATION_ENABLED": True,
    "TRESORERIE": {
        "AVANCES": {
            "CLIENTS": "4191",
            "FOURNISSEURS": "4091",
        },
        "JOURNAL_BANQUE": "BQ",
        "MAPPINGS": {
            # clé précise : source_system:source_type:code_categorie
            "paie:bulletin:CAT_SALAIRES": {
                "COMPTE_CONTREPARTIE": "421",
                "JOURNAL": "PA",
            },
            # ou code catégorie seul si la règle est réellement non ambiguë
            "CAT_LOYER": {
                "COMPTE_CONTREPARTIE": "613",
                "JOURNAL": "BQ",
            },
        },
    },
}
```

Les codes ci-dessus sont des exemples de configuration, pas des imputations universelles. Ils doivent correspondre aux comptes mouvementables et journaux configurés pour chaque entreprise. Une facture client déjà comptabilisée via `saheldigital_documents` est réglée par le service documentaire existant (débit trésorerie / crédit client). Les règlements fournisseurs déjà facturés doivent être mappés explicitement vers le compte fournisseur, jamais vers une charge une seconde fois.

L'annulation d'un règlement d'engagement contre-passe l'écriture d'origine dans la transaction d'annulation financière.
