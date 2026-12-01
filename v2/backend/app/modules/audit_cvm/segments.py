"""Compliance estrutural por segmento: B2B, B2C e B2G (Lei 14.133 / TCU-TCE)."""

from __future__ import annotations

from decimal import Decimal

from app.modules.cashpool.money import d

from .pld_kyc import document_is_valid

IOF_THRESHOLD_BRL = Decimal("30000")


class SegmentRules:
    segment = ""

    def validate_deposit(
        self,
        *,
        amount,
        document_id: str | None,
        empenho_number: str | None = None,
        dotacao_orcamentaria: str | None = None,
    ) -> list[str]:
        return []

    def flags(self, *, amount) -> list[str]:
        return []


class B2BRules(SegmentRules):
    segment = "B2B"

    def validate_deposit(self, *, amount, document_id, empenho_number=None, dotacao_orcamentaria=None) -> list[str]:
        if not document_is_valid(document_id, self.segment):
            return ["CNPJ inválido para operação B2B (validação estrutural obrigatória)"]
        return []

    def flags(self, *, amount) -> list[str]:
        flags = ["transfer_pricing_doc", "netting_multilateral"]
        if d(amount) > IOF_THRESHOLD_BRL:
            flags.append("iof_0.38pct")
        return flags


class B2CRules(SegmentRules):
    segment = "B2C"

    def validate_deposit(self, *, amount, document_id, empenho_number=None, dotacao_orcamentaria=None) -> list[str]:
        if not document_is_valid(document_id, self.segment):
            return ["CPF inválido para operação B2C (validação estrutural obrigatória)"]
        return []

    def flags(self, *, amount) -> list[str]:
        return ["liquidez_d1", "come_cotas_regressivo_estimado"]


class B2GRules(SegmentRules):
    segment = "B2G"

    def validate_deposit(self, *, amount, document_id, empenho_number=None, dotacao_orcamentaria=None) -> list[str]:
        errors: list[str] = []
        if not document_is_valid(document_id, self.segment):
            errors.append("CNPJ de ente público inválido para operação B2G")
        if not (empenho_number or "").strip():
            errors.append("operações B2G exigem Número de Empenho (Lei 14.133/2021)")
        if not (dotacao_orcamentaria or "").strip():
            errors.append("operações B2G exigem Dotação Orçamentária (TCU/TCE)")
        return errors

    def flags(self, *, amount) -> list[str]:
        return ["lei_14_133", "tcu_baixo_risco_selic_cdi_soberano"]


RULES: dict[str, SegmentRules] = {"B2B": B2BRules(), "B2C": B2CRules(), "B2G": B2GRules()}


def get_rules(segment: str) -> SegmentRules:
    return RULES.get(segment, SegmentRules())
