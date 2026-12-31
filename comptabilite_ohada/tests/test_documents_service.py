import datetime as dt
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from comptabilite_ohada.models import (
    CompteComptable,
    ConfigurationDocumentsComptables,
    EcritureComptable,
    ExerciceComptable,
    JournalComptable,
)
from comptabilite_ohada.services.documents_service import ComptabilisationDocumentService


class ComptabilisationDocumentServiceTest(TestCase):
    def setUp(self):
        self.company = "sahel-001"
        self.date = dt.date(2026, 12, 31)
        self.client_account = self._account("411", "Clients", "ACTIF", "DEBIT")
        self.product_account = self._account("706", "Prestations", "PRODUIT", "CREDIT")
        self.tax_account = self._account("4431", "TVA facturée", "PASSIF", "CREDIT")
        self.journal = JournalComptable.objects.create(
            entreprise_id=self.company, code="VN",
            libelle="Ventes", type_journal="VENTES",
        )
        self.exercise = ExerciceComptable.objects.create(
            entreprise_id=self.company, code="2026",
            date_debut=dt.date(2026, 1, 1), date_fin=dt.date(2026, 12, 31),
            cloture=False,
        )
        self.config = ConfigurationDocumentsComptables.objects.create(
            entreprise_id=self.company, devise="XOF",
            journal_ventes_code="VN", compte_client_code="411",
            compte_produit_defaut_code="706",
            comptes_tva={"18.00": "4431"},
        )

    def _account(self, code, label, nature, sens):
        return CompteComptable.objects.create(
            entreprise_id=self.company, code=code, libelle=label,
            nature=nature, sens=sens, niveau=3, est_mouvement=True,
        )

    def _post(self):
        return ComptabilisationDocumentService.comptabiliser_facture(
            entreprise_id=self.company,
            invoice_id="invoice-001",
            reference="FAC-2026-001",
            date_ecriture=self.date,
            devise="XOF",
            montant_ttc=Decimal("118000"),
            lignes=[{
                "line_type": "classic.service",
                "designation": "Prestation informatique",
                "net_excluding_tax": "100000",
                "tax": "18000",
                "tax_rate": "18",
                "metadata": {},
            }],
        )

    def test_posts_balanced_invoice_entry(self):
        entry = self._post()
        self.assertTrue(entry.validee)
        self.assertEqual(entry.entreprise_id, self.company)
        self.assertEqual(entry.total_debit, Decimal("118000"))
        self.assertEqual(entry.total_credit, Decimal("118000"))
        lines = list(entry.lignes.select_related("compte").order_by("compte__code"))
        self.assertEqual(
            [(line.compte.code, line.debit, line.credit) for line in lines],
            [
                ("411", Decimal("118000.00"), Decimal("0.00")),
                ("4431", Decimal("0.00"), Decimal("18000.00")),
                ("706", Decimal("0.00"), Decimal("100000.00")),
            ],
        )

    def test_repeated_invoice_returns_same_entry(self):
        first = self._post()
        second = self._post()
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(EcritureComptable.objects.count(), 1)

    def test_tax_without_mapping_is_rejected(self):
        self.config.comptes_tva = {}
        self.config.save(update_fields=["comptes_tva"])
        with self.assertRaises(ValidationError):
            self._post()
        self.assertEqual(EcritureComptable.objects.count(), 0)

    def test_missing_open_exercise_is_rejected(self):
        self.exercise.cloture = True
        self.exercise.save(update_fields=["cloture"])
        with self.assertRaises(ValidationError):
            self._post()
        self.assertEqual(EcritureComptable.objects.count(), 0)

    def test_invoice_totals_must_match_line_breakdown(self):
        with self.assertRaises(ValidationError):
            ComptabilisationDocumentService.comptabiliser_facture(
                entreprise_id=self.company,
                invoice_id="invoice-002",
                reference="FAC-2026-002",
                date_ecriture=self.date,
                devise="XOF",
                montant_ttc=Decimal("119000"),
                lignes=[{
                    "line_type": "classic.service",
                    "designation": "Prestation",
                    "net_excluding_tax": "100000",
                    "tax": "18000",
                    "tax_rate": "18",
                    "metadata": {},
                }],
            )
        self.assertEqual(EcritureComptable.objects.count(), 0)
