"""PLD/FT (COAF), KYC/KYB e Suitability (Resoluções CVM 50 e CVM 30)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import utcnow
from app.modules.cashpool.money import d, q2

from .models import ComplianceAlert, ImmutableAuditLedger


class RegulatoryBlock(ValueError):
    pass


LARGE_AMOUNT_THRESHOLD = Decimal("100000")
SMURF_MIN_OPS = 4
SMURF_MAX_TICKET = Decimal("20000")
SMURF_MIN_TOTAL = Decimal("60000")
ATYPICAL_MIN_PRIOR = 3
ATYPICAL_FACTOR = Decimal("5")
ADEQUATE_PROFILES = ("adequado", "sofisticado")


def only_digits(value: str | None) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def is_valid_cpf(value: str | None) -> bool:
    digits = only_digits(value)
    if len(digits) != 11 or digits == digits[0] * 11:
        return False
    first = (sum(int(d) * w for d, w in zip(digits[:9], range(10, 1, -1), strict=False)) * 10 % 11) % 10
    second = (sum(int(d) * w for d, w in zip(digits[:10], range(11, 1, -1), strict=False)) * 10 % 11) % 10
    return digits.endswith(f"{first}{second}")


def is_valid_cnpj(value: str | None) -> bool:
    digits = only_digits(value)
    if len(digits) != 14 or digits == digits[0] * 14:
        return False
    weights = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    first = sum(int(d) * w for d, w in zip(digits[:12], weights, strict=False)) % 11
    first = "0" if first < 2 else str(11 - first)
    second = sum(int(d) * w for d, w in zip(digits[:12] + first, [6] + weights, strict=False)) % 11
    second = "0" if second < 2 else str(11 - second)
    return digits == digits[:12] + first + second


def expected_document(segment: str) -> str:
    return "CPF" if segment == "B2C" else "CNPJ"


def document_is_valid(document_id: str | None, segment: str) -> bool:
    if segment == "B2C":
        return is_valid_cpf(document_id)
    return is_valid_cnpj(document_id)


def check_suitability(segment: str, amount, profile: str | None, retail_limit) -> list[str]:
    if segment != "B2C":
        return []
    if d(amount) <= d(retail_limit):
        return []
    if (profile or "").strip().lower() in ADEQUATE_PROFILES:
        return []
    return [
        "suitability (CVM 30): aporte acima do limite de varejo de "
        f"{q2(retail_limit)} exige perfil de investidor adequado ou sofisticado"
    ]


def _raise_alert(db: Session, tenant, alert_type: str, severity: str, message: str, reference: dict) -> None:
    db.add(
        ComplianceAlert(
            tenant_id=tenant.slug,
            segment=tenant.segment,
            alert_type=alert_type,
            severity=severity,
            message=message[:255],
            reference=reference,
        )
    )


def monitor_pld(
    db: Session,
    *,
    tenant,
    account,
    amount,
    declared_backing,
    holder_name: str,
    pep: bool = False,
) -> list[str]:
    """Cria ComplianceAlerts (COAF) sem bloquear a operação; bloqueios estruturais ficam em segments/pld_kyc."""
    alerts: list[str] = []
    value = d(amount)
    reference = {"holder": holder_name, "document": account.document_id, "amount": str(q2(value))}
    if pep:
        alerts.append("PLD_PEP")
        _raise_alert(db, tenant, "PLD_PEP", "high", "operacao envolvendo Pessoa Politicamente Exposta (PEP)", reference)
    if value > LARGE_AMOUNT_THRESHOLD and d(declared_backing) < value:
        alerts.append("PLD_LARGE_UNBACKED")
        _raise_alert(
            db,
            tenant,
            "PLD_LARGE_UNBACKED",
            "high",
            f"aporte de {q2(value)} acima de R$ 100.000,00 com lastro declarado de {q2(declared_backing)}",
            reference,
        )
    cutoff = utcnow() - timedelta(hours=24)
    prior = db.scalars(
        select(ImmutableAuditLedger)
        .where(
            ImmutableAuditLedger.tenant_id == tenant.slug,
            ImmutableAuditLedger.operation_type == "DEPOSIT",
            ImmutableAuditLedger.actor_id == account.document_id,
            ImmutableAuditLedger.timestamp_utc >= cutoff,
        )
        .order_by(ImmutableAuditLedger.id)
    ).all()
    if amount_tickets_smurfing(prior, value):
        alerts.append("PLD_SMURFING")
        _raise_alert(
            db,
            tenant,
            "PLD_SMURFING",
            "high",
            "possivel fracionamento (smurfing): operacoes repetidas abaixo de R$ 20.000,00 somando mais de R$ 60.000,00 em 24h",
            reference,
        )
    if len(prior) >= ATYPICAL_MIN_PRIOR:
        average = sum((d(e.amount) for e in prior), Decimal("0")) / len(prior)
        if value > ATYPICAL_FACTOR * average:
            alerts.append("PLD_ATYPICAL")
            _raise_alert(
                db,
                tenant,
                "PLD_ATYPICAL",
                "medium",
                f"valor {q2(value)} atipico frente a media historica de {q2(average)} do titular",
                reference,
            )
    return alerts


def amount_tickets_smurfing(prior: list[ImmutableAuditLedger], current: Decimal) -> bool:
    tickets = [d(e.amount) for e in prior] + [current]
    if len(tickets) < SMURF_MIN_OPS:
        return False
    if any(t >= SMURF_MAX_TICKET for t in tickets):
        return False
    return sum(tickets, Decimal("0")) > SMURF_MIN_TOTAL
