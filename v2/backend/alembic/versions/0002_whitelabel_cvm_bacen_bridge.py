"""whitelabel, cvm audit e pontes reguladas bacen

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-30 19:55:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
MONEY = sa.Numeric(precision=20, scale=4)


def upgrade() -> None:
    op.create_table(
        "whitelabel_tenants",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("segment", sa.String(length=3), nullable=False),
        sa.Column("theme", JSON_VARIANT, nullable=True),
        sa.Column("admin_fee_bps", sa.Numeric(precision=8, scale=2), nullable=True),
        sa.Column("spread_bps", sa.Numeric(precision=8, scale=2), nullable=True),
        sa.Column("retail_limit", MONEY, nullable=True),
        sa.Column("compliance_config", JSON_VARIANT, nullable=True),
        sa.Column("meta", JSON_VARIANT, nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    with op.batch_alter_table("whitelabel_tenants", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_whitelabel_tenants_slug"), ["slug"], unique=False)
        batch_op.create_index(batch_op.f("ix_whitelabel_tenants_segment"), ["segment"], unique=False)

    op.create_table(
        "isolated_accounts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_slug", sa.String(length=64), nullable=False),
        sa.Column("account_number", sa.String(length=64), nullable=False),
        sa.Column("holder_name", sa.String(length=120), nullable=False),
        sa.Column("document_id", sa.String(length=24), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("balance", MONEY, nullable=True),
        sa.Column("reserve", MONEY, nullable=True),
        sa.Column("accrued_yield", MONEY, nullable=True),
        sa.Column("status", sa.String(length=16), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["tenant_slug"], ["whitelabel_tenants.slug"], name="fk_isolated_tenant_slug", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_slug", "document_id", name="uq_isolated_tenant_document"),
        sa.UniqueConstraint("account_number"),
    )
    with op.batch_alter_table("isolated_accounts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_isolated_accounts_tenant_slug"), ["tenant_slug"], unique=False)

    op.create_table(
        "segment_pools",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("segment", sa.String(length=3), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("total_balance", MONEY, nullable=True),
        sa.Column("reserve_balance", MONEY, nullable=True),
        sa.Column("free_liquidity", MONEY, nullable=True),
        sa.Column("accrued_yield", MONEY, nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("segment"),
    )

    op.create_table(
        "immutable_audit_ledger",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("segment", sa.String(length=3), nullable=False),
        sa.Column("operation_type", sa.String(length=32), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("balance_after", MONEY, nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=False),
        sa.Column("previous_hash", sa.String(length=64), nullable=False),
        sa.Column("entry_hash", sa.String(length=64), nullable=False),
        sa.Column("timestamp_utc", sa.DateTime(), nullable=False),
        sa.Column("payload", JSON_VARIANT, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("immutable_audit_ledger", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_immutable_audit_ledger_tenant_id"), ["tenant_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_immutable_audit_ledger_entry_hash"), ["entry_hash"], unique=False)

    op.create_table(
        "compliance_alerts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("segment", sa.String(length=3), nullable=False),
        sa.Column("alert_type", sa.String(length=40), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("message", sa.String(length=255), nullable=False),
        sa.Column("reference", JSON_VARIANT, nullable=True),
        sa.Column("resolved", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("compliance_alerts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_compliance_alerts_tenant_id"), ["tenant_id"], unique=False)

    op.create_table(
        "rate_index_configs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("selic_rate", sa.Numeric(precision=8, scale=4), nullable=False),
        sa.Column("cdi_rate", sa.Numeric(precision=8, scale=4), nullable=False),
        sa.Column("weight_selic", sa.Numeric(precision=6, scale=4), nullable=False),
        sa.Column("weight_cdi", sa.Numeric(precision=6, scale=4), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "custodian_sync_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_slug", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("receipt_hash", sa.String(length=64), nullable=True),
        sa.Column("details", JSON_VARIANT, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("custodian_sync_logs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_custodian_sync_logs_tenant_slug"), ["tenant_slug"], unique=False)
        batch_op.create_index(batch_op.f("ix_custodian_sync_logs_correlation_id"), ["correlation_id"], unique=False)

    op.create_table(
        "baas_account_mappings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_slug", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("ispb", sa.String(length=8), nullable=False),
        sa.Column("agency", sa.String(length=8), nullable=False),
        sa.Column("account_number", sa.String(length=32), nullable=False),
        sa.Column("pix_key", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("last_settlement_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["tenant_slug"], ["whitelabel_tenants.slug"], name="fk_baas_tenant_slug", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_slug", "provider", name="uq_baas_tenant_provider"),
    )
    with op.batch_alter_table("baas_account_mappings", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_baas_account_mappings_tenant_slug"), ["tenant_slug"], unique=False)


def downgrade() -> None:
    op.drop_table("baas_account_mappings")
    op.drop_table("custodian_sync_logs")
    op.drop_table("rate_index_configs")
    op.drop_table("compliance_alerts")
    op.drop_table("immutable_audit_ledger")
    op.drop_table("segment_pools")
    op.drop_table("isolated_accounts")
    op.drop_table("whitelabel_tenants")
