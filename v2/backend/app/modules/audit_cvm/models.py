from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models import utcnow
from app.modules.cashpool.models import JSONType, Money


class ImmutableAuditLedger(Base):
    __tablename__ = "immutable_audit_ledger"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    segment: Mapped[str] = mapped_column(String(3), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(Money, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    previous_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    timestamp_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ComplianceAlert(Base):
    __tablename__ = "compliance_alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    segment: Mapped[str] = mapped_column(String(3), nullable=False)
    alert_type: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(String(10), default="medium", nullable=False)
    message: Mapped[str] = mapped_column(String(255), nullable=False)
    reference: Mapped[dict] = mapped_column(JSONType, default=dict)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RateIndexConfig(Base):
    __tablename__ = "rate_index_configs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, default="default", nullable=False)
    selic_rate: Mapped[Decimal] = mapped_column(Numeric(8, 4), default=Decimal("10.7500"), nullable=False)
    cdi_rate: Mapped[Decimal] = mapped_column(Numeric(8, 4), default=Decimal("10.4000"), nullable=False)
    weight_selic: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=Decimal("0.5000"), nullable=False)
    weight_cdi: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=Decimal("0.5000"), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
