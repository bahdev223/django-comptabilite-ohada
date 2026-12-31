"""
Intégration avec django-comptes.

Les mouvements financiers ordinaires sont traduits en écritures comptables
selon les règles historiques du module. Les règlements issus d'une facture
commerciale sont exclus de cette règle générique : ils doivent être
comptabilisés comme règlement client (débit trésorerie / crédit 411), et
jamais comme une nouvelle vente au compte 706.
"""

from hashlib import sha256

from django.dispatch import receiver


def _is_document_invoice_movement(instance):
    return (
        getattr(instance, "source_system", "") == "saheldigital_documents"
        and getattr(instance, "source_type", "") == "invoice"
    )


def connect():
    """Connecte les handlers aux signaux de django-comptes."""
    try:
        from comptes.signals.mouvement import (
            mouvement_valide, mouvement_annule, mouvement_annulation_en_cours,
            transfert_effectue,
        )
    except ImportError:
        return

    from comptabilite_ohada.services.ecriture_service import EcritureService

    @receiver(
        mouvement_valide,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.mouvement_valide",
    )
    def on_mouvement_valide(sender, instance, nature, montant, user, **kwargs):
        """Comptabilise les mouvements génériques, sans requalifier un règlement de facture en vente."""
        if _is_document_invoice_movement(instance):
            # Le règlement solde le compte client : il ne crée jamais un
            # second produit. Le service documentaire utilise une référence
            # déterministe liée au mouvement pour garantir l'idempotence.
            from comptabilite_ohada.services.documents_service import (
                ComptabilisationDocumentService,
            )
            from comptabilite_ohada.models import EcritureComptable
            invoice_entry_reference = (
                ComptabilisationDocumentService._source_reference(
                    instance.entreprise_id, instance.source_id
                )
            )
            if not EcritureComptable.objects.filter(
                entreprise_id=instance.entreprise_id,
                reference=invoice_entry_reference,
            ).exists():
                # Facture non encore comptabilisée (intégration documentaire
                # désactivée ou configuration absente) : ne pas créer un
                # règlement isolé qui fausserait le compte client.
                return
            compte = instance.compte
            if not compte.compte_comptable_code:
                raise ValueError(
                    f"Le compte financier {compte.pk} ne possède pas de code SYSCOHADA."
                )
            ComptabilisationDocumentService.comptabiliser_reglement(
                entreprise_id=instance.entreprise_id,
                payment_id=str(instance.pk),
                invoice_id=instance.source_id,
                invoice_reference=instance.source_reference or instance.reference or instance.libelle,
                date_ecriture=instance.date.date(),
                devise=compte.devise_id,
                montant=instance.montant,
                compte_tresorerie_code=compte.compte_comptable_code,
                user=user,
            )
            return

        compte = instance.compte
        compte_code = compte.compte_comptable_code or "571"

        if nature in ("ENCAISSEMENT", "TRANSFERT"):
            EcritureService.creer_ecriture_vente(
                compte_caisse_code=compte_code,
                montant=montant,
                libelle=instance.libelle,
                compte_produit_code="706",
                user=user,
            )
        elif nature == "DECAISSEMENT":
            EcritureService.creer_ecriture_charge(
                compte_caisse_code=compte_code,
                montant=montant,
                libelle=instance.libelle,
                compte_charge_code="658",
                user=user,
            )

    @receiver(
        transfert_effectue,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.transfert_effectue",
    )
    def on_transfert_effectue(sender, instance, source, destination, montant, user, **kwargs):
        """À chaque transfert comptes → comptes, créer l'écriture de virement."""
        source_code = source.compte_comptable_code or "571"
        dest_code = destination.compte_comptable_code or "571"

        EcritureService.creer_ecriture_transfert(
            compte_source_code=source_code,
            compte_dest_code=dest_code,
            montant=montant,
            libelle=instance.notes or f"Virement {source.nom} → {destination.nom}",
            user=user,
        )

    @receiver(
        mouvement_annulation_en_cours,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.mouvement_annulation_en_cours",
    )
    def on_mouvement_annulation_en_cours(sender, instance, annulation, user, **kwargs):
        """Poste la contrepassation avant validation de l'annulation financière."""
        if not _is_document_invoice_movement(instance):
            return

        from comptabilite_ohada.models import EcritureComptable
        from comptabilite_ohada.services.documents_service import (
            ComptabilisationDocumentService,
        )
        payment_digest = sha256(
            f"{instance.entreprise_id}:payment:{instance.pk}".encode("utf-8")
        ).hexdigest()[:32]
        payment_reference = f"SDD-REG-{payment_digest}"
        if not EcritureComptable.objects.filter(
            entreprise_id=instance.entreprise_id,
            reference=payment_reference,
        ).exists():
            # No settlement entry exists, so there is nothing to reverse.
            return

        compte = instance.compte
        if not compte.compte_comptable_code:
            raise ValueError(
                f"Le compte financier {compte.pk} ne possède pas de code SYSCOHADA."
            )
        ComptabilisationDocumentService.comptabiliser_annulation_reglement(
            entreprise_id=instance.entreprise_id,
            reversal_id=str(annulation.pk),
            payment_id=str(instance.pk),
            invoice_reference=instance.source_reference or instance.reference or instance.libelle,
            date_ecriture=annulation.date.date(),
            devise=compte.devise_id,
            montant=instance.montant,
            compte_tresorerie_code=compte.compte_comptable_code,
            user=user,
        )

    @receiver(
        mouvement_annule,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.mouvement_annule",
    )
    def on_mouvement_annule(sender, instance, annulation, user, **kwargs):
        """Traite les annulations génériques après validation financière."""
        if _is_document_invoice_movement(instance):
            # Document settlement reversals were posted by the synchronous
            # pre-commit handler above. Never post a second counter-entry here.
            return

        compte = instance.compte
        compte_code = compte.compte_comptable_code or "571"
        EcritureService.creer_ecriture_regularisation(
            montant=instance.montant,
            libelle=f"Annulation {instance.reference or instance.libelle}",
            compte_debit_code=compte_code,
            compte_credit_code=compte_code,
            user=user,
        )
