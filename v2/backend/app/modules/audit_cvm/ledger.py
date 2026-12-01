import hashlib
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import utcnow
from app.modules.cashpool.money import q2

from .models import ImmutableAuditLedger


def compute_entry_hash(
    previous_hash: str,
    timestamp_utc: datetime,
    tenant_id: str,
    segment: str,
    operation_type: str,
    amount: Decimal,
    balance_after: Decimal,
    actor_id: str,
) -> str:
    canonical = "|".join(
        [
            previous_hash or "",
            timestamp_utc.isoformat(),
            tenant_id,
            segment,
            operation_type,
            format(q2(amount), ".2f"),
            format(q2(balance_after), ".2f"),
            actor_id or "system",
        ]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def append_entry(
    db: Session,
    *,
    tenant_id: str,
    segment: str,
    operation_type: str,
    amount: Decimal,
    balance_after: Decimal,
    actor_id: str = "system",
    payload: dict | None = None,
) -> ImmutableAuditLedger:
    previous = db.scalar(
        select(ImmutableAuditLedger).where(ImmutableAuditLedger.tenant_id == tenant_id).order_by(ImmutableAuditLedger.id.desc()).limit(1)
    )
    timestamp = utcnow()
    entry = ImmutableAuditLedger(
        tenant_id=tenant_id,
        segment=segment,
        operation_type=operation_type,
        amount=q2(amount),
        balance_after=q2(balance_after),
        actor_id=actor_id or "system",
        previous_hash=previous.entry_hash if previous else "",
        timestamp_utc=timestamp,
        payload=payload or {},
    )
    entry.entry_hash = compute_entry_hash(
        entry.previous_hash, timestamp, tenant_id, segment, operation_type, entry.amount, entry.balance_after, entry.actor_id
    )
    db.add(entry)
    db.flush()
    return entry


def verify_ledger_chain(db: Session, tenant_id: str) -> dict:
    entries = db.scalars(
        select(ImmutableAuditLedger).where(ImmutableAuditLedger.tenant_id == tenant_id).order_by(ImmutableAuditLedger.id)
    ).all()
    previous = ""
    for entry in entries:
        expected = compute_entry_hash(
            previous,
            entry.timestamp_utc,
            entry.tenant_id,
            entry.segment,
            entry.operation_type,
            entry.amount,
            entry.balance_after,
            entry.actor_id,
        )
        if entry.previous_hash != previous or entry.entry_hash != expected:
            return {
                "tenant_id": tenant_id,
                "segment": entry.segment,
                "valid": False,
                "entries": len(entries),
                "first_invalid_id": entry.id,
                "reason": "hash divergente ou elo quebrado no livro-razão imutável",
            }
        previous = entry.entry_hash
    return {"tenant_id": tenant_id, "valid": True, "entries": len(entries), "head": previous, "reason": None}
