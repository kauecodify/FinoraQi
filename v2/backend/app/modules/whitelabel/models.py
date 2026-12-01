from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.models import utcnow
from app.modules.cashpool.models import JSONType, Money


class WhitelabelTenant(Base):
    __tablename__ = "whitelabel_tenants"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    segment: Mapped[str] = mapped_column(String(3), index=True, nullable=False)
    theme: Mapped[dict] = mapped_column(JSONType, default=dict)
    admin_fee_bps: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=Decimal("0"))
    spread_bps: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=Decimal("0"))
    retail_limit: Mapped[Decimal] = mapped_column(Money, default=Decimal("100000"))
    compliance_config: Mapped[dict] = mapped_column(JSONType, default=dict)
    meta: Mapped[dict] = mapped_column(JSONType, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    accounts: Mapped[list["IsolatedAccount"]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan", order_by="IsolatedAccount.id"
    )


class IsolatedAccount(Base):
    __tablename__ = "isolated_accounts"
    __table_args__ = (UniqueConstraint("tenant_slug", "document_id", name="uq_isolated_tenant_document"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_slug: Mapped[str] = mapped_column(ForeignKey("whitelabel_tenants.slug", ondelete="CASCADE"), index=True, nullable=False)
    account_number: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    holder_name: Mapped[str] = mapped_column(String(120), nullable=False)
    document_id: Mapped[str] = mapped_column(String(24), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="BRL", nullable=False)
    balance: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    reserve: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    accrued_yield: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    tenant: Mapped[WhitelabelTenant] = relationship(back_populates="accounts")


class SegmentPool(Base):
    __tablename__ = "segment_pools"

    id: Mapped[int] = mapped_column(primary_key=True)
    segment: Mapped[str] = mapped_column(String(3), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    total_balance: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    reserve_balance: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    free_liquidity: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    accrued_yield: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
