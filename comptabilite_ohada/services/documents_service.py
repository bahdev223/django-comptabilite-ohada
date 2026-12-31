"""Idempotent posting of commercial documents into the SYSCOHADA ledger."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction

from comptabilite_ohada.models import (
    CompteComptable,
    ConfigurationDocumentsComptables,
    EcritureComptable,
    ExerciceComptable,
    JournalComptable,
)
from comptabilite_ohada.services.ecriture_service import EcritureService


CENT = Decimal("0.01")


class ComptabilisationDocumentService:
    """Post invoices from an external document engine; never owns document data."""

    @staticmethod
    def _money(value):
        return Decimal(str(value or "0")).quantize(CENT, rounding=ROUND_HALF_UP)

    @staticmethod
    def _account(code, entreprise_id):
        account = CompteComptable.objects.filter(
            entreprise_id=entreprise_id, code=str(code), actif=True, est_mouvement=True
        ).first()
        if account is None:
            raise ValidationError(
                f"Compte SYSCOHADA {code!s} introuvable ou non mouvementable "
                f"pour l'entreprise {entreprise_id}."
            )
        return account

    @staticmethod
    def _journal(code, entreprise_id):
        journal = JournalComptable.objects.filter(
            entreprise_id=entreprise_id, code=code, actif=True
        ).first()
        if journal is None:
            raise ValidationError(
                f"Journal des ventes {code} introuvable pour l'entreprise {entreprise_id}."
            )
        return journal

    @staticmethod
    def _exercice(operation_date, entreprise_id):
        exercice = ExerciceComptable.objects.filter(
            entreprise_id=entreprise_id,
            date_debut__lte=operation_date,
            date_fin__gte=operation_date,
            cloture=False,
        ).first()
        if exercice is None:
            raise ValidationError(
                f"Aucun exercice ouvert ne couvre la date {operation_date} "
                f"pour l'entreprise {entreprise_id}."
            )
        return exercice

    @staticmethod
    def _source_reference(company_key, invoice_id):
        digest = sha256(f"{company_key}:invoice:{invoice_id}".encode("utf-8")).hexdigest()[:32]
        return f"SDD-FAC-{digest}"

    @staticmethod
    def _assert_same_existing(existing, expected_lines, operation_date, libelle):
        actual = sorted(
            (line.compte.code, Decimal(line.debit), Decimal(line.credit))
            for line in existing.lignes.select_related("compte").all()
        )
        expected = sorted(
            (line["compte"].code, Decimal(line["debit"]), Decimal(line["credit"]))
            for line in expected_lines
        )
        if actual != expected or existing.date_ecriture != operation_date or existing.libelle != libelle:
            raise ValidationError(
                "Une écriture existe déjà pour cette source, mais son contenu est différent. "
                "Aucune seconde écriture n'a été créée."
            )

    @classmethod
    @transaction.atomic
    def comptabiliser_facture(
        cls, *, entreprise_id: str, invoice_id: str, reference: str,
        date_ecriture: date, devise: str, montant_ttc: Decimal,
        lignes: list[dict], user=None,
    ) -> EcritureComptable:
        entreprise_id = str(entreprise_id or "").strip()
        if not entreprise_id:
            raise ValidationError("L'identifiant de l'entreprise est obligatoire.")
        if not invoice_id or not reference:
            raise ValidationError("L'identifiant et la référence de facture sont obligatoires.")
        if not isinstance(lignes, list) or not lignes:
            raise ValidationError("La facture doit contenir au moins une ligne comptabilisable.")

        config = ConfigurationDocumentsComptables.objects.select_for_update().filter(
            entreprise_id=entreprise_id, actif=True
        ).first()
        if config is None:
            raise ValidationError(
                f"Aucune configuration comptable documentaire active pour l'entreprise {entreprise_id}."
            )
        if config.devise != devise:
            raise ValidationError(
                f"Devise facture ({devise}) différente de la devise configurée ({config.devise})."
            )

        client_account = cls._account(config.compte_client_code, entreprise_id)
        journal = cls._journal(config.journal_ventes_code, entreprise_id)
        exercice = cls._exercice(date_ecriture, entreprise_id)

        expected_lines = [{
            "compte": client_account,
            "debit": cls._money(montant_ttc),
            "credit": Decimal("0.00"),
            "libelle": f"Client - facture {reference}",
        }]
        total_ht = Decimal("0.00")
        total_tva = Decimal("0.00")

        for position, item in enumerate(lignes, start=1):
            if not isinstance(item, dict):
                raise ValidationError(f"Ligne {position} invalide.")
            ht = cls._money(item.get("net_excluding_tax"))
            tva = cls._money(item.get("tax"))
            if ht < 0 or tva < 0:
                raise ValidationError(f"Ligne {position} : les montants ne peuvent pas être négatifs.")
            line_type = str(item.get("line_type", "")).strip()
            metadata = item.get("metadata") or {}
            if not isinstance(metadata, dict):
                raise ValidationError(f"Métadonnées invalides à la ligne {position}.")
            product_key = str(metadata.get("product_key", "")).strip()
            product_code = (
                config.comptes_produits.get(product_key)
                or config.comptes_produits.get(line_type)
                or config.compte_produit_defaut_code
            )
            product_account = cls._account(product_code, entreprise_id)
            if ht:
                expected_lines.append({
                    "compte": product_account, "debit": Decimal("0.00"),
                    "credit": ht, "libelle": str(item.get("designation") or reference)[:200],
                })
            if tva:
                tax_code = str(item.get("tax_code", "")).strip()
                tax_rate = cls._money(item.get("tax_rate", 0))
                tax_account_code = (
                    config.comptes_tva.get(tax_code) if tax_code else None
                ) or config.comptes_tva.get(str(tax_rate))
                if not tax_account_code:
                    raise ValidationError(
                        f"Ligne {position} : aucun compte de TVA configuré "
                        f"pour le code {tax_code or '(vide)'} et le taux {tax_rate}."
                    )
                tax_account = cls._account(tax_account_code, entreprise_id)
                expected_lines.append({
                    "compte": tax_account, "debit": Decimal("0.00"),
                    "credit": tva, "libelle": f"TVA {reference}"[:200],
                })
            total_ht += ht
            total_tva += tva

        total_ttc = cls._money(montant_ttc)
        if cls._money(total_ht + total_tva) != total_ttc:
            raise ValidationError(
                f"Ventilation facture incohérente : HT {total_ht} + TVA {total_tva} "
                f"ne correspond pas au TTC {total_ttc}."
            )
        if total_ttc <= 0:
            raise ValidationError("Une facture de montant nul ou négatif ne peut pas être comptabilisée.")

        debit = sum((line["debit"] for line in expected_lines), Decimal("0.00"))
        credit = sum((line["credit"] for line in expected_lines), Decimal("0.00"))
        if debit != credit:
            raise ValidationError(
                f"Écriture déséquilibrée : débit {debit}, crédit {credit}."
            )

        operation_reference = cls._source_reference(entreprise_id, invoice_id)
        libelle = f"Facture client {reference}"
        existing = EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=operation_reference
        ).first()
        if existing is not None:
            cls._assert_same_existing(existing, expected_lines, date_ecriture, libelle)
            return existing

        return EcritureService.creer_ecriture(
            reference=operation_reference,
            date_ecriture=date_ecriture,
            libelle=libelle,
            journal=journal,
            lignes=expected_lines,
            exercice=exercice,
            user=user,
            entreprise_id=entreprise_id,
            piece=reference[:50],
        )


    @classmethod
    @transaction.atomic
    def comptabiliser_facture_fournisseur(
        cls, *, entreprise_id: str, invoice_id: str, reference: str,
        date_ecriture: date, devise: str, montant_ttc: Decimal,
        lignes: list[dict], user=None,
    ) -> EcritureComptable:
        """Débit achats/stock/immobilisations et TVA déductible ; crédit fournisseur."""
        entreprise_id = str(entreprise_id or "").strip()
        if not entreprise_id or not invoice_id or not reference:
            raise ValidationError("Entreprise, identifiant et référence de facture fournisseur obligatoires.")
        if not isinstance(lignes, list) or not lignes:
            raise ValidationError("La facture fournisseur doit contenir des lignes détaillées.")
        config = ConfigurationDocumentsComptables.objects.select_for_update().filter(
            entreprise_id=entreprise_id, actif=True
        ).first()
        if config is None:
            raise ValidationError(
                f"Aucune configuration documentaire active pour l'entreprise {entreprise_id}."
            )
        if config.devise != devise:
            raise ValidationError("La devise de la facture fournisseur ne correspond pas à la configuration.")
        if not config.compte_fournisseur_code:
            raise ValidationError("Le compte fournisseur collectif doit être configuré.")
        supplier = cls._account(config.compte_fournisseur_code, entreprise_id)
        journal = cls._journal(config.journal_achats_code, entreprise_id)
        exercise = cls._exercice(date_ecriture, entreprise_id)
        expected = [{
            "compte": supplier, "debit": Decimal("0.00"),
            "credit": cls._money(montant_ttc),
            "libelle": f"Fournisseur - facture {reference}"[:200],
        }]
        total_net = Decimal("0.00")
        total_tax = Decimal("0.00")
        for position, item in enumerate(lignes, start=1):
            if not isinstance(item, dict):
                raise ValidationError(f"Ligne fournisseur {position} invalide.")
            nature = str(item.get("accounting_nature", "")).strip().lower()
            key = str(item.get("accounting_key", "")).strip()
            net = cls._money(item.get("net_amount"))
            tax = cls._money(item.get("tax_amount"))
            if nature not in {"stock", "charge", "immobilisation"}:
                raise ValidationError(f"Ligne {position} : nature comptable fournisseur inconnue.")
            if net < 0 or tax < 0:
                raise ValidationError(f"Ligne {position} : montant négatif interdit.")
            mapping = config.comptes_achats or {}
            account_code = ((mapping.get(f"{nature}:{key}") if key else None)
                            or mapping.get(nature))
            if net and not account_code:
                raise ValidationError(
                    f"Ligne {position} : aucun compte d'achat configuré pour {nature}"
                    + (f" / {key}" if key else "") + "."
                )
            if net:
                account = cls._account(account_code, entreprise_id)
                expected.append({
                    "compte": account, "debit": net, "credit": Decimal("0.00"),
                    "libelle": str(item.get("designation") or reference)[:200],
                })
            if tax:
                tax_code = str(item.get("tax_code", "")).strip()
                rate = cls._money(item.get("tax_rate", 0))
                tax_deductible = item.get("tax_deductible", True)
                if not isinstance(tax_deductible, bool):
                    raise ValidationError(f"Ligne {position} : tax_deductible doit être un booléen.")
                if tax_deductible:
                    tax_mapping = config.comptes_tva_deductible or {}
                    tax_account_code = ((tax_mapping.get(tax_code) if tax_code else None)
                                        or tax_mapping.get(str(rate)))
                    if not tax_account_code:
                        raise ValidationError(
                            f"Ligne {position} : aucun compte de TVA déductible configuré "
                            f"pour le code {tax_code or '(vide)'} et le taux {rate}."
                        )
                    tax_account = cls._account(tax_account_code, entreprise_id)
                    expected.append({
                        "compte": tax_account, "debit": tax, "credit": Decimal("0.00"),
                        "libelle": f"TVA déductible {reference}"[:200],
                    })
                else:
                    # La TVA non récupérable augmente le coût de la nature d’achat.
                    if not net:
                        raise ValidationError(
                            f"Ligne {position} : un montant HT est requis pour imputer la TVA non déductible."
                        )
                    expected.append({
                        "compte": account, "debit": tax, "credit": Decimal("0.00"),
                        "libelle": f"TVA non déductible - {item.get('designation') or reference}"[:200],
                    })
            total_net += net
            total_tax += tax
        total_ttc = cls._money(montant_ttc)
        if cls._money(total_net + total_tax) != total_ttc:
            raise ValidationError("La ventilation HT/TVA fournisseur ne correspond pas au TTC.")
        if total_ttc <= 0:
            raise ValidationError("Une facture fournisseur nulle ou négative ne peut pas être comptabilisée.")
        debit = sum((line["debit"] for line in expected), Decimal("0.00"))
        credit = sum((line["credit"] for line in expected), Decimal("0.00"))
        if debit != credit:
            raise ValidationError(f"Écriture fournisseur déséquilibrée : débit {debit}, crédit {credit}.")
        digest = sha256(
            f"{entreprise_id}:supplier-invoice:{invoice_id}".encode("utf-8")
        ).hexdigest()[:32]
        operation_reference = f"SDD-ACH-{digest}"
        libelle = f"Facture fournisseur {reference}"
        existing = EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=operation_reference
        ).first()
        if existing is not None:
            cls._assert_same_existing(existing, expected, date_ecriture, libelle)
            return existing
        return EcritureService.creer_ecriture(
            reference=operation_reference, date_ecriture=date_ecriture,
            libelle=libelle, journal=journal, lignes=expected,
            exercice=exercise, user=user, entreprise_id=entreprise_id,
            piece=reference[:50],
        )

    @classmethod
    @transaction.atomic
    def contrepasser_facture_fournisseur(
        cls, *, entreprise_id: str, invoice_id: str, reference: str,
        date_ecriture: date, user=None,
    ) -> EcritureComptable:
        """Contre-passe l'écriture fournisseur d'origine sans la supprimer."""
        entreprise_id = str(entreprise_id or "").strip()
        if not entreprise_id or not invoice_id or not reference:
            raise ValidationError("Entreprise, facture fournisseur et référence sont obligatoires.")
        digest = sha256(
            f"{entreprise_id}:supplier-invoice:{invoice_id}".encode("utf-8")
        ).hexdigest()[:32]
        original_reference = f"SDD-ACH-{digest}"
        original = EcritureComptable.objects.select_for_update().filter(
            entreprise_id=entreprise_id, reference=original_reference
        ).prefetch_related("lignes").first()
        if original is None:
            raise ValidationError(
                "Écriture fournisseur d'origine introuvable : contrepassation impossible."
            )
        reversal_digest = sha256(
            f"{entreprise_id}:supplier-invoice-reversal:{invoice_id}".encode("utf-8")
        ).hexdigest()[:32]
        reversal_reference = f"SDD-ANF-{reversal_digest}"
        existing = EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=reversal_reference
        ).first()
        if existing is not None:
            return existing

        exercise = cls._exercice(date_ecriture, entreprise_id)
        original_lines = list(original.lignes.select_related("compte").all())
        if not original_lines:
            raise ValidationError("L'écriture fournisseur d'origine ne contient aucune ligne.")
        reversal_lines = [
            {
                "compte": line.compte,
                "debit": Decimal(line.credit),
                "credit": Decimal(line.debit),
                "libelle": f"Contrepassation facture fournisseur {reference}"[:200],
            }
            for line in original_lines
        ]
        return EcritureService.creer_ecriture(
            reference=reversal_reference,
            date_ecriture=date_ecriture,
            libelle=f"Annulation facture fournisseur {reference}"[:255],
            journal=original.journal,
            lignes=reversal_lines,
            exercice=exercise,
            user=user,
            entreprise_id=entreprise_id,
            piece=reference[:50],
        )

    @classmethod
    @transaction.atomic
    def comptabiliser_reglement(
        cls, *, entreprise_id: str, payment_id: str, invoice_id: str,
        invoice_reference: str, date_ecriture: date, devise: str,
        montant: Decimal, compte_tresorerie_code: str, user=None,
    ) -> EcritureComptable:
        """Debit treasury / credit customer for an already-created cash movement."""
        entreprise_id = str(entreprise_id or "").strip()
        if not entreprise_id or not payment_id or not invoice_id:
            raise ValidationError("Entreprise, mouvement et facture sont obligatoires.")
        amount = cls._money(montant)
        if amount <= 0:
            raise ValidationError("Le règlement doit être strictement positif.")
        invoice_reference_key = cls._source_reference(entreprise_id, invoice_id)
        if not EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=invoice_reference_key
        ).exists():
            raise ValidationError(
                "Le règlement ne peut pas être comptabilisé avant l'écriture de la facture source."
            )
        config = ConfigurationDocumentsComptables.objects.select_for_update().filter(
            entreprise_id=entreprise_id, actif=True
        ).first()
        if config is None:
            raise ValidationError(f"Aucune configuration documentaire active pour {entreprise_id}.")
        if config.devise != devise:
            raise ValidationError("La devise du règlement ne correspond pas à la configuration comptable.")
        treasury = cls._account(compte_tresorerie_code, entreprise_id)
        customer = cls._account(config.compte_client_code, entreprise_id)
        journal = cls._journal(config.journal_reglements_code, entreprise_id)
        exercise = cls._exercice(date_ecriture, entreprise_id)
        lines = [
            {"compte": treasury, "debit": amount, "credit": Decimal("0.00"),
             "libelle": f"Encaissement facture {invoice_reference}"[:200]},
            {"compte": customer, "debit": Decimal("0.00"), "credit": amount,
             "libelle": f"Règlement facture {invoice_reference}"[:200]},
        ]
        digest = sha256(f"{entreprise_id}:payment:{payment_id}".encode("utf-8")).hexdigest()[:32]
        operation_reference = f"SDD-REG-{digest}"
        libelle = f"Règlement facture {invoice_reference}"
        existing = EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=operation_reference
        ).first()
        if existing is not None:
            cls._assert_same_existing(existing, lines, date_ecriture, libelle)
            return existing
        return EcritureService.creer_ecriture(
            reference=operation_reference, date_ecriture=date_ecriture,
            libelle=libelle, journal=journal, lignes=lines,
            exercice=exercise, user=user, entreprise_id=entreprise_id,
            piece=invoice_reference[:50],
        )

    @classmethod
    @transaction.atomic
    def comptabiliser_avoir(
        cls, *, entreprise_id: str, credit_note_id: str, invoice_id: str,
        reference: str, date_ecriture: date, devise: str, montant_ttc: Decimal,
        lignes: list[dict], user=None,
    ) -> EcritureComptable:
        """Debit sales/tax and credit customer for an issued credit note."""
        entreprise_id = str(entreprise_id or "").strip()
        if not entreprise_id or not credit_note_id or not invoice_id or not reference:
            raise ValidationError("Entreprise, facture source, identifiant et référence d'avoir sont obligatoires.")
        invoice_reference_key = cls._source_reference(entreprise_id, invoice_id)
        if not EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=invoice_reference_key
        ).exists():
            raise ValidationError(
                "L'avoir ne peut pas être comptabilisé avant l'écriture de sa facture source."
            )
        config = ConfigurationDocumentsComptables.objects.select_for_update().filter(
            entreprise_id=entreprise_id, actif=True
        ).first()
        if config is None:
            raise ValidationError(f"Aucune configuration documentaire active pour {entreprise_id}.")
        if config.devise != devise:
            raise ValidationError("La devise de l'avoir ne correspond pas à la configuration comptable.")
        customer = cls._account(config.compte_client_code, entreprise_id)
        journal = cls._journal(config.journal_ventes_code, entreprise_id)
        exercise = cls._exercice(date_ecriture, entreprise_id)
        amount = cls._money(montant_ttc)
        if amount <= 0 or not lignes:
            raise ValidationError("L'avoir doit avoir un montant positif et des lignes.")

        expected = [{
            "compte": customer, "debit": Decimal("0.00"), "credit": amount,
            "libelle": f"Avoir client {reference}"[:200],
        }]
        total_ht = Decimal("0.00")
        total_tax = Decimal("0.00")
        for position, item in enumerate(lignes, start=1):
            metadata = item.get("metadata") or {}
            if not isinstance(metadata, dict):
                raise ValidationError(f"Métadonnées invalides à la ligne {position}.")
            line_type = str(item.get("line_type", "")).strip()
            product_key = str(metadata.get("product_key", "")).strip()
            product_code = (
                config.comptes_produits.get(product_key)
                or config.comptes_produits.get(line_type)
                or config.compte_produit_defaut_code
            )
            product = cls._account(product_code, entreprise_id)
            ht = cls._money(item.get("net_excluding_tax"))
            tax = cls._money(item.get("tax"))
            if ht < 0 or tax < 0:
                raise ValidationError(f"Montant négatif à la ligne {position}.")
            if ht:
                expected.append({
                    "compte": product, "debit": ht, "credit": Decimal("0.00"),
                    "libelle": f"Avoir {reference}"[:200],
                })
            if tax:
                tax_code = str(item.get("tax_code", "")).strip()
                rate = cls._money(item.get("tax_rate", 0))
                tax_code_account = (
                    config.comptes_tva.get(tax_code) if tax_code else None
                ) or config.comptes_tva.get(str(rate))
                if not tax_code_account:
                    raise ValidationError(
                        f"Aucun compte de TVA configuré pour l'avoir, ligne {position}."
                    )
                tax_account = cls._account(tax_code_account, entreprise_id)
                expected.append({
                    "compte": tax_account, "debit": tax, "credit": Decimal("0.00"),
                    "libelle": f"TVA avoir {reference}"[:200],
                })
            total_ht += ht
            total_tax += tax
        if cls._money(total_ht + total_tax) != amount:
            raise ValidationError("La ventilation HT/TVA de l'avoir ne correspond pas à son TTC.")

        digest = sha256(f"{entreprise_id}:credit-note:{credit_note_id}".encode("utf-8")).hexdigest()[:32]
        operation_reference = f"SDD-AV-{digest}"
        libelle = f"Avoir client {reference}"
        existing = EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=operation_reference
        ).first()
        if existing is not None:
            cls._assert_same_existing(existing, expected, date_ecriture, libelle)
            return existing
        return EcritureService.creer_ecriture(
            reference=operation_reference, date_ecriture=date_ecriture,
            libelle=libelle, journal=journal, lignes=expected,
            exercice=exercise, user=user, entreprise_id=entreprise_id,
            piece=reference[:50],
        )


    @classmethod
    @transaction.atomic
    def comptabiliser_annulation_reglement(
        cls, *, entreprise_id: str, reversal_id: str, payment_id: str,
        invoice_reference: str,
        date_ecriture: date, devise: str, montant: Decimal,
        compte_tresorerie_code: str, user=None,
    ) -> EcritureComptable:
        """Reverse a previously posted invoice settlement, never the invoice sale."""
        entreprise_id = str(entreprise_id or "").strip()
        amount = cls._money(montant)
        if not entreprise_id or not reversal_id or not payment_id or amount <= 0:
            raise ValidationError("Entreprise, règlement source, annulation et montant positif sont obligatoires.")
        payment_digest = sha256(
            f"{entreprise_id}:payment:{payment_id}".encode("utf-8")
        ).hexdigest()[:32]
        payment_reference = f"SDD-REG-{payment_digest}"
        if not EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=payment_reference
        ).exists():
            raise ValidationError(
                "L'annulation ne peut pas être comptabilisée sans écriture de règlement source."
            )
        config = ConfigurationDocumentsComptables.objects.select_for_update().filter(
            entreprise_id=entreprise_id, actif=True
        ).first()
        if config is None:
            raise ValidationError(f"Aucune configuration documentaire active pour {entreprise_id}.")
        if config.devise != devise:
            raise ValidationError("La devise de l'annulation ne correspond pas à la configuration comptable.")
        treasury = cls._account(compte_tresorerie_code, entreprise_id)
        customer = cls._account(config.compte_client_code, entreprise_id)
        journal = cls._journal(config.journal_reglements_code, entreprise_id)
        exercise = cls._exercice(date_ecriture, entreprise_id)
        lines = [
            {"compte": customer, "debit": amount, "credit": Decimal("0.00"),
             "libelle": f"Annulation règlement {invoice_reference}"[:200]},
            {"compte": treasury, "debit": Decimal("0.00"), "credit": amount,
             "libelle": f"Annulation règlement {invoice_reference}"[:200]},
        ]
        digest = sha256(f"{entreprise_id}:payment-reversal:{reversal_id}".encode("utf-8")).hexdigest()[:32]
        operation_reference = f"SDD-ANR-{digest}"
        libelle = f"Annulation règlement facture {invoice_reference}"
        existing = EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=operation_reference
        ).first()
        if existing is not None:
            cls._assert_same_existing(existing, lines, date_ecriture, libelle)
            return existing
        return EcritureService.creer_ecriture(
            reference=operation_reference, date_ecriture=date_ecriture,
            libelle=libelle, journal=journal, lignes=lines,
            exercice=exercise, user=user, entreprise_id=entreprise_id,
            piece=invoice_reference[:50],
        )

    @classmethod
    @transaction.atomic
    def comptabiliser_avoir_fournisseur(
        cls, *, entreprise_id: str, credit_note_id: str, invoice_id: str,
        reference: str, date_ecriture: date, devise: str, montant_ttc: Decimal,
        lignes: list[dict], user=None,
    ) -> EcritureComptable:
        """Debit supplier and credit the original purchase/VAT allocations."""
        entreprise_id = str(entreprise_id or "").strip()
        if not entreprise_id or not credit_note_id or not invoice_id or not reference:
            raise ValidationError("Entreprise, facture source et référence d'avoir sont obligatoires.")
        invoice_digest = sha256(
            f"{entreprise_id}:supplier-invoice:{invoice_id}".encode("utf-8")
        ).hexdigest()[:32]
        invoice_reference = f"SDD-ACH-{invoice_digest}"
        if not EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=invoice_reference
        ).exists():
            raise ValidationError("L'avoir ne peut pas être comptabilisé avant la facture fournisseur d'origine.")

        config = ConfigurationDocumentsComptables.objects.select_for_update().filter(
            entreprise_id=entreprise_id, actif=True
        ).first()
        if config is None:
            raise ValidationError(f"Aucune configuration documentaire active pour {entreprise_id}.")
        if config.devise != devise:
            raise ValidationError("La devise de l'avoir ne correspond pas à la configuration comptable.")
        if not config.compte_fournisseur_code:
            raise ValidationError("Le compte fournisseur collectif doit être configuré.")
        supplier = cls._account(config.compte_fournisseur_code, entreprise_id)
        journal = cls._journal(config.journal_achats_code, entreprise_id)
        exercise = cls._exercice(date_ecriture, entreprise_id)
        amount = cls._money(montant_ttc)
        if amount <= 0 or not lignes:
            raise ValidationError("L'avoir fournisseur doit avoir un montant positif et des lignes.")

        expected = [{
            "compte": supplier, "debit": amount, "credit": Decimal("0.00"),
            "libelle": f"Avoir fournisseur {reference}"[:200],
        }]
        total_net = Decimal("0.00")
        total_tax = Decimal("0.00")
        for position, item in enumerate(lignes, start=1):
            if not isinstance(item, dict):
                raise ValidationError(f"Ligne d'avoir fournisseur {position} invalide.")
            nature = str(item.get("accounting_nature") or "").strip().lower()
            key = str(item.get("accounting_key") or "").strip()
            net = cls._money(item.get("net_amount"))
            tax = cls._money(item.get("tax_amount"))
            deductible = item.get("tax_deductible", True)
            if nature not in {"stock", "charge", "immobilisation"}:
                raise ValidationError(f"Ligne {position} : nature comptable fournisseur inconnue.")
            if net < 0 or tax < 0 or not isinstance(deductible, bool):
                raise ValidationError(f"Ligne {position} : montants ou déductibilité invalides.")
            mapping = config.comptes_achats or {}
            account_code = ((mapping.get(f"{nature}:{key}") if key else None)
                            or mapping.get(nature))
            if not account_code and (net or (tax and not deductible)):
                raise ValidationError(
                    f"Ligne {position} : aucun compte d'achat configuré pour {nature}"
                    + (f" / {key}" if key else "") + "."
                )
            purchase_account = cls._account(account_code, entreprise_id) if account_code else None
            if net:
                expected.append({
                    "compte": purchase_account, "debit": Decimal("0.00"), "credit": net,
                    "libelle": f"Avoir {reference} - {item.get('designation') or nature}"[:200],
                })
            if tax:
                if deductible:
                    tax_code = str(item.get("tax_code") or "").strip()
                    rate = cls._money(item.get("tax_rate", 0))
                    tax_mapping = config.comptes_tva_deductible or {}
                    tax_account_code = ((tax_mapping.get(tax_code) if tax_code else None)
                                        or tax_mapping.get(str(rate)))
                    if not tax_account_code:
                        raise ValidationError(
                            f"Ligne {position} : aucun compte de TVA déductible configuré pour l'avoir."
                        )
                    tax_account = cls._account(tax_account_code, entreprise_id)
                    expected.append({
                        "compte": tax_account, "debit": Decimal("0.00"), "credit": tax,
                        "libelle": f"TVA déductible - avoir {reference}"[:200],
                    })
                else:
                    if purchase_account is None:
                        raise ValidationError(f"Ligne {position} : compte d'achat requis pour la TVA non déductible.")
                    expected.append({
                        "compte": purchase_account, "debit": Decimal("0.00"), "credit": tax,
                        "libelle": f"TVA non déductible - avoir {reference}"[:200],
                    })
            total_net += net
            total_tax += tax

        if cls._money(total_net + total_tax) != amount:
            raise ValidationError("La ventilation HT/TVA de l'avoir ne correspond pas à son TTC.")
        digest = sha256(
            f"{entreprise_id}:supplier-credit-note:{credit_note_id}".encode("utf-8")
        ).hexdigest()[:32]
        operation_reference = f"SDD-AVA-{digest}"
        libelle = f"Avoir fournisseur {reference}"
        existing = EcritureComptable.objects.filter(
            entreprise_id=entreprise_id, reference=operation_reference
        ).first()
        if existing is not None:
            cls._assert_same_existing(existing, expected, date_ecriture, libelle)
            return existing
        return EcritureService.creer_ecriture(
            reference=operation_reference, date_ecriture=date_ecriture,
            libelle=libelle, journal=journal, lignes=expected,
            exercice=exercise, user=user, entreprise_id=entreprise_id,
            piece=reference[:50],
        )
