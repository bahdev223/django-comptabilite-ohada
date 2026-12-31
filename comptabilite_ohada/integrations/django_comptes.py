"""
Intégration avec django-comptes.

Les mouvements financiers ordinaires sont traduits en écritures comptables
selon les règles historiques du module. Les règlements issus d'une facture
commerciale sont exclus de cette règle générique : ils doivent être
comptabilisés comme règlement client (débit trésorerie / crédit 411), et
jamais comme une nouvelle vente au compte 706.
"""

from datetime import date
from hashlib import sha256

from django.conf import settings
from django.core.exceptions import ValidationError
from django.dispatch import receiver


def _is_document_invoice_movement(instance):
    return (
        getattr(instance, "source_system", "") == "saheldigital_documents"
        and getattr(instance, "source_type", "") == "invoice"
    )


def _is_treasury_engagement_movement(instance):
    return getattr(instance, "source_type", "") == "engagement_tresorerie"


def connect():
    """Connecte les handlers aux signaux de django-comptes."""
    try:
        from comptes.signals.mouvement import (
            mouvement_valide, mouvement_annule, mouvement_annulation_en_cours,
            transfert_effectue,
        )
        from comptes.signals.tresorerie import (
            facture_client_emise, facture_fournisseur_recue, facture_fournisseur_annulee,
            facture_fournisseur_avoir_recu, transaction_realisee_en_cours,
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
        if _is_treasury_engagement_movement(instance):
            return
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
        facture_client_emise,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.facture_client_emise",
    )
    def on_facture_client_emise(sender, payload, engagement, **kwargs):
        """Comptabilise la facture client émise depuis le module de facturation."""
        data = payload.get("data") or {}
        from comptabilite_ohada.services.documents_service import (
            ComptabilisationDocumentService,
        )
        operation_date = date.fromisoformat(data["date_emission"])
        ComptabilisationDocumentService.comptabiliser_facture(
            entreprise_id=engagement.entreprise_id,
            invoice_id=engagement.source_id,
            reference=engagement.source_reference,
            date_ecriture=operation_date,
            devise=engagement.devise,
            montant_ttc=data.get("montant_ttc", engagement.montant_total),
            lignes=data.get("lignes") or [],
            user=None,
        )

    @receiver(
        facture_fournisseur_recue,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.facture_fournisseur_recue",
    )
    def on_facture_fournisseur_recue(sender, payload, engagement, **kwargs):
        """Comptabilise la dette fournisseur à partir des lignes détaillées reçues."""
        data = payload.get("data") or {}
        from comptabilite_ohada.services.documents_service import (
            ComptabilisationDocumentService,
        )
        operation_date = date.fromisoformat(data["issued_at"])
        ComptabilisationDocumentService.comptabiliser_facture_fournisseur(
            entreprise_id=engagement.entreprise_id,
            invoice_id=str(data["invoice_id"]),
            reference=str(data.get("invoice_number") or engagement.source_reference),
            date_ecriture=operation_date,
            devise=str(data.get("currency") or engagement.devise),
            montant_ttc=data.get("total_amount", engagement.montant_total),
            lignes=data.get("lines") or [],
            user=None,
        )

    @receiver(
        facture_fournisseur_annulee,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.facture_fournisseur_annulee",
    )
    def on_facture_fournisseur_annulee(
        sender, payload, engagement, date_annulation, raison, **kwargs
    ):
        """Contre-passe la dette fournisseur après validation de l'annulation trésorerie."""
        data = payload.get("data") or {}
        from comptabilite_ohada.services.documents_service import (
            ComptabilisationDocumentService,
        )
        ComptabilisationDocumentService.contrepasser_facture_fournisseur(
            entreprise_id=engagement.entreprise_id,
            invoice_id=str(data["invoice_id"]),
            reference=str(data.get("invoice_number") or engagement.source_reference),
            date_ecriture=date_annulation,
            user=None,
        )

    @receiver(
        facture_fournisseur_avoir_recu,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.facture_fournisseur_avoir_recu",
    )
    def on_facture_fournisseur_avoir_recu(
        sender, payload, engagement, credit_note_id, date_avoir, **kwargs
    ):
        """Comptabilise un avoir fournisseur en réduction des achats et de la dette."""
        data = payload.get("data") or {}
        from comptabilite_ohada.services.documents_service import (
            ComptabilisationDocumentService,
        )
        ComptabilisationDocumentService.comptabiliser_avoir_fournisseur(
            entreprise_id=engagement.entreprise_id,
            credit_note_id=str(credit_note_id),
            invoice_id=str(data["invoice_id"]),
            reference=str(data.get("credit_note_number") or credit_note_id),
            date_ecriture=date_avoir,
            devise=str(data.get("currency") or engagement.devise),
            montant_ttc=data["total_amount"],
            lignes=data.get("lines") or [],
            user=None,
        )

    @receiver(
        transaction_realisee_en_cours,
        weak=False,
        dispatch_uid="comptabilite_ohada.django_comptes.transaction_realisee_en_cours",
    )
    def on_transaction_realisee_en_cours(
        sender, payload, mouvement, engagement, echeance, **kwargs
    ):
        """Poste le règlement avec une imputation SYSCOHADA explicitement configurée."""
        from comptabilite_ohada.models import (
            CompteComptable, EcritureComptable, ExerciceComptable, JournalComptable,
        )
        from comptabilite_ohada.services.ecriture_service import EcritureService

        data = payload.get("data") or {}
        entreprise_id = str(payload.get("entreprise_id") or "")
        config = (getattr(settings, "COMPTABILITE_OHADA", {}) or {}).get("TRESORERIE", {})
        operation_date = date.fromisoformat(data["date_valeur"]) if data.get("date_valeur") else mouvement.date.date()
        if not entreprise_id:
            raise ValidationError("Entreprise absente de l'événement de trésorerie.")

        treasury_code = mouvement.compte.compte_comptable_code
        if not treasury_code:
            raise ValidationError("Le compte financier doit être associé à un compte SYSCOHADA.")

        if (
            engagement.facture_emise
            and engagement.source_system in ("saheldigital_documents", "saheldigital-facturation")
            and engagement.source_type == "invoice"
            and engagement.sens == "ENTREE"
        ):
            from comptabilite_ohada.services.documents_service import (
                ComptabilisationDocumentService,
            )
            ComptabilisationDocumentService.comptabiliser_reglement(
                entreprise_id=entreprise_id,
                payment_id=str(mouvement.pk),
                invoice_id=engagement.source_id,
                invoice_reference=engagement.source_reference or mouvement.reference or mouvement.libelle,
                date_ecriture=operation_date,
                devise=engagement.devise,
                montant=mouvement.montant,
                compte_tresorerie_code=treasury_code,
                user=mouvement.created_by,
            )
            return

        advances = config.get("AVANCES", {})
        if not engagement.facture_emise and data.get("nature_reglement") == "ACOMPTE":
            counterparty_code = (
                advances.get("CLIENTS") if engagement.sens == "ENTREE"
                else advances.get("FOURNISSEURS")
            )
            if not counterparty_code:
                raise ValidationError(
                    "Configurez TRESORERIE.AVANCES pour les acomptes clients et fournisseurs."
                )
            journal_code = config.get("JOURNAL_BANQUE", "BQ")
        else:
            mappings = config.get("MAPPINGS", {})
            category_code = engagement.categorie.code if engagement.categorie_id else ""
            mapping_key = ":".join(filter(None, [
                engagement.source_system, engagement.source_type, category_code,
            ]))
            source_mapping_key = ":".join(filter(None, [
                engagement.source_system, engagement.source_type,
            ]))
            mapping = (
                mappings.get(mapping_key)
                or mappings.get(source_mapping_key)
                or mappings.get(category_code)
            )
            if not mapping or not mapping.get("COMPTE_CONTREPARTIE"):
                raise ValidationError(
                    f"Aucune imputation SYSCOHADA configurée pour le flux {mapping_key or 'sans catégorie'}."
                )
            counterparty_code = mapping["COMPTE_CONTREPARTIE"]
            journal_code = mapping.get("JOURNAL", config.get("JOURNAL_BANQUE", "BQ"))

        treasury = CompteComptable.objects.filter(
            entreprise_id=entreprise_id, code=treasury_code,
            actif=True, est_mouvement=True,
        ).first()
        counterparty = CompteComptable.objects.filter(
            entreprise_id=entreprise_id, code=str(counterparty_code),
            actif=True, est_mouvement=True,
        ).first()
        journal = JournalComptable.objects.filter(
            entreprise_id=entreprise_id, code=journal_code, actif=True,
        ).first()
        exercise = ExerciceComptable.objects.filter(
            entreprise_id=entreprise_id,
            date_debut__lte=operation_date,
            date_fin__gte=operation_date,
            cloture=False,
        ).first()
        if not treasury or not counterparty or not journal or not exercise:
            raise ValidationError(
                "Configuration comptable incomplète : compte de trésorerie, contrepartie, "
                "journal ou exercice ouvert introuvable."
            )

        amount = mouvement.montant
        if engagement.sens == "ENTREE":
            lines = [
                {"compte": treasury, "debit": amount, "credit": 0, "libelle": mouvement.libelle},
                {"compte": counterparty, "debit": 0, "credit": amount, "libelle": mouvement.libelle},
            ]
        else:
            lines = [
                {"compte": counterparty, "debit": amount, "credit": 0, "libelle": mouvement.libelle},
                {"compte": treasury, "debit": 0, "credit": amount, "libelle": mouvement.libelle},
            ]
        reference = f"TRE-{str(mouvement.pk).replace('-', '')[:32]}"
        existing = EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=reference
        ).first()
        if existing:
            return
        EcritureService.creer_ecriture(
            reference=reference,
            date_ecriture=operation_date,
            libelle=mouvement.libelle,
            journal=journal,
            lignes=lines,
            exercice=exercise,
            user=mouvement.created_by,
            entreprise_id=entreprise_id,
            piece=(engagement.source_reference or mouvement.reference or "")[:50],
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
        if _is_treasury_engagement_movement(instance):
            from comptabilite_ohada.models import EcritureComptable, ExerciceComptable
            from comptabilite_ohada.services.ecriture_service import EcritureService

            # Les règlements de factures Sɔngɔsɛbɛn sont comptabilisés sous
            # SDD-REG-* (débit trésorerie / crédit 411), pas sous TRE-*.
            # La source du mouvement reste un engagement de trésorerie :
            # il faut donc traiter ce cas avant la contrepassation générique.
            if instance.source_system == "saheldigital-facturation":
                from comptabilite_ohada.services.documents_service import (
                    ComptabilisationDocumentService,
                )
                payment_digest = sha256(
                    f"{instance.entreprise_id}:payment:{instance.pk}".encode("utf-8")
                ).hexdigest()[:32]
                payment_reference = f"SDD-REG-{payment_digest}"
                if EcritureComptable.objects.filter(
                    entreprise_id=instance.entreprise_id,
                    reference=payment_reference,
                ).exists():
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
                return

            original_reference = f"TRE-{str(instance.pk).replace('-', '')[:32]}"
            original = EcritureComptable.objects.filter(
                entreprise_id=instance.entreprise_id,
                reference=original_reference,
            ).prefetch_related("lignes").first()
            if original is None:
                return
            reversal_reference = f"TRE-REV-{str(annulation.pk).replace('-', '')[:29]}"
            if EcritureComptable.objects.filter(
                entreprise_id=instance.entreprise_id,
                reference=reversal_reference,
            ).exists():
                return
            reversal_lines = [
                {
                    "compte": line.compte,
                    "debit": line.credit,
                    "credit": line.debit,
                    "libelle": f"Contrepassation - {line.libelle or original.libelle}"[:200],
                }
                for line in original.lignes.select_related("compte").all()
            ]
            exercise = ExerciceComptable.objects.filter(
                entreprise_id=instance.entreprise_id,
                date_debut__lte=annulation.date.date(),
                date_fin__gte=annulation.date.date(),
                cloture=False,
            ).first()
            if exercise is None:
                raise ValidationError("Aucun exercice ouvert pour contrepasser le règlement.")
            EcritureService.creer_ecriture(
                reference=reversal_reference,
                date_ecriture=annulation.date.date(),
                libelle=f"Annulation - {original.libelle}"[:255],
                journal=original.journal,
                lignes=reversal_lines,
                exercice=exercise,
                user=user,
                entreprise_id=instance.entreprise_id,
                piece=(instance.source_reference or instance.reference or "")[:50],
            )
            return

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
        if _is_document_invoice_movement(instance) or _is_treasury_engagement_movement(instance):
            # Les contrepassations sont publiées par le handler synchrone.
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
