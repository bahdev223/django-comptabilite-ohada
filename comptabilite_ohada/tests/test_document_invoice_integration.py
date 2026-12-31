from decimal import Decimal
from types import ModuleType, SimpleNamespace
import sys
from unittest.mock import Mock

from django.dispatch import Signal
from django.test import TestCase

from comptabilite_ohada.integrations.django_comptes import connect


class InvoiceMovementIntegrationTest(TestCase):
    def setUp(self):
        self.mouvement_valide = Signal()
        self.mouvement_annule = Signal()
        self.mouvement_annulation_en_cours = Signal()
        self.transfert_effectue = Signal()

        comptes = ModuleType("comptes")
        signals = ModuleType("comptes.signals")
        mouvement = ModuleType("comptes.signals.mouvement")
        mouvement.mouvement_valide = self.mouvement_valide
        mouvement.mouvement_annule = self.mouvement_annule
        mouvement.mouvement_annulation_en_cours = self.mouvement_annulation_en_cours
        mouvement.transfert_effectue = self.transfert_effectue
        comptes.signals = signals
        signals.mouvement = mouvement
        self._old_modules = {
            key: sys.modules.get(key)
            for key in ("comptes", "comptes.signals", "comptes.signals.mouvement")
        }
        sys.modules["comptes"] = comptes
        sys.modules["comptes.signals"] = signals
        sys.modules["comptes.signals.mouvement"] = mouvement
        self.addCleanup(self._restore_modules)

        from comptabilite_ohada.services.ecriture_service import EcritureService
        self.vente = Mock()
        self.regularisation = Mock()
        self.transfert = Mock()
        self._old_vente = EcritureService.creer_ecriture_vente
        self._old_regularisation = EcritureService.creer_ecriture_regularisation
        self._old_transfert = EcritureService.creer_ecriture_transfert
        EcritureService.creer_ecriture_vente = self.vente
        EcritureService.creer_ecriture_regularisation = self.regularisation
        EcritureService.creer_ecriture_transfert = self.transfert
        self.addCleanup(self._restore_service)

        connect()

    def _restore_modules(self):
        for key, value in self._old_modules.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value

    def _restore_service(self):
        from comptabilite_ohada.services.ecriture_service import EcritureService
        EcritureService.creer_ecriture_vente = self._old_vente
        EcritureService.creer_ecriture_regularisation = self._old_regularisation
        EcritureService.creer_ecriture_transfert = self._old_transfert

    def test_invoice_receipt_is_not_booked_as_new_sales_revenue(self):
        movement = SimpleNamespace(
            source_system="saheldigital_documents",
            source_type="invoice",
            entreprise_id="company-1",
            source_id="invoice-001",
            pk=1001,
        )
        self.mouvement_valide.send(
            sender=object, instance=movement, nature="ENCAISSEMENT",
            montant=Decimal("25000"), user=None,
        )
        self.vente.assert_not_called()

    def test_generic_receipt_keeps_existing_default_behavior(self):
        movement = SimpleNamespace(
            source_system="",
            source_type="",
            compte=SimpleNamespace(compte_comptable_code="5711"),
            libelle="Vente comptoir",
        )
        self.mouvement_valide.send(
            sender=object, instance=movement, nature="ENCAISSEMENT",
            montant=Decimal("25000"), user=None,
        )
        self.vente.assert_called_once_with(
            compte_caisse_code="5711",
            montant=Decimal("25000"),
            libelle="Vente comptoir",
            compte_produit_code="706",
            user=None,
        )

    def test_document_payment_reversal_is_posted_on_pre_commit_signal(self):
        from datetime import datetime, timezone
        from unittest.mock import patch

        from comptabilite_ohada.models import EcritureComptable
        from comptabilite_ohada.services.documents_service import (
            ComptabilisationDocumentService,
        )

        movement = SimpleNamespace(
            source_system="saheldigital_documents",
            source_type="invoice",
            entreprise_id="company-1",
            source_id="invoice-001",
            source_reference="FAC-001",
            reference="PAY-001",
            libelle="Règlement facture FAC-001",
            pk=1003,
            montant=Decimal("25000.00"),
            date=datetime(2026, 12, 30, tzinfo=timezone.utc),
            compte=SimpleNamespace(
                compte_comptable_code="5711",
                devise_id="XOF",
            ),
        )
        reversal = SimpleNamespace(
            pk=2003,
            date=datetime(2026, 12, 30, tzinfo=timezone.utc),
        )

        with (
            patch.object(
                EcritureComptable.objects,
                "filter",
                return_value=SimpleNamespace(exists=lambda: True),
            ),
            patch.object(
                ComptabilisationDocumentService,
                "comptabiliser_annulation_reglement",
            ) as post_reversal,
        ):
            self.mouvement_annulation_en_cours.send(
                sender=object,
                instance=movement,
                annulation=reversal,
                user=None,
            )

        post_reversal.assert_called_once_with(
            entreprise_id="company-1",
            reversal_id="2003",
            payment_id="1003",
            invoice_reference="FAC-001",
            date_ecriture=reversal.date.date(),
            devise="XOF",
            montant=Decimal("25000.00"),
            compte_tresorerie_code="5711",
            user=None,
        )

    def test_invoice_receipt_cancellation_does_not_create_wrong_reversal(self):
        movement = SimpleNamespace(
            source_system="saheldigital_documents",
            source_type="invoice",
            entreprise_id="company-1",
            source_id="invoice-001",
            pk=1002,
        )
        self.mouvement_annule.send(
            sender=object, instance=movement, annulation=object(), user=None,
        )
        self.regularisation.assert_not_called()
