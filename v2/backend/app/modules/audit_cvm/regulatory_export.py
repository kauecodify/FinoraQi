"""Dossiê regulatório CVM/BACEN: JSON assinado (SHA-256) + CSV padronizado."""

from __future__ import annotations

import csv
import hashlib
import io
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.cashpool.totalized import collateral_proof, get_rate_config, summary
from app.modules.whitelabel.models import WhitelabelTenant

from .ledger import verify_ledger_chain
from .models import ComplianceAlert

DOSSIER_VERSION = "1.0"


def build_dossier(db: Session, tenant_slug: str | None = None) -> dict:
    stmt = select(WhitelabelTenant).order_by(WhitelabelTenant.segment, WhitelabelTenant.slug)
    if tenant_slug:
        stmt = stmt.where(WhitelabelTenant.slug == tenant_slug)
    tenants = db.scalars(stmt).all()

    tenant_blocks = []
    for tenant in tenants:
        proof = collateral_proof(db, tenant.slug)
        alerts = db.scalars(select(ComplianceAlert).where(ComplianceAlert.tenant_id == tenant.slug).order_by(ComplianceAlert.id)).all()
        tenant_blocks.append(
            {
                "slug": tenant.slug,
                "name": tenant.name,
                "segment": tenant.segment,
                "admin_fee_bps": str(tenant.admin_fee_bps),
                "nav_closing": proof["totals"],
                "collateral_reconciliation": {
                    "reserve_pct": "0.50",
                    "reserve_retained": proof["totals"]["reserve_50"],
                    "free_liquidity": proof["totals"]["free_liquidity"],
                    "mathematically_valid": proof["valid"],
                },
                "ledger_chain_proof": verify_ledger_chain(db, tenant.slug),
                "pld_coaf_alerts": [
                    {
                        "id": a.id,
                        "type": a.alert_type,
                        "severity": a.severity,
                        "message": a.message,
                        "created_at": a.created_at.isoformat(),
                        "resolved": a.resolved,
                    }
                    for a in alerts
                ],
                "accounts": proof["accounts"],
            }
        )

    rate = get_rate_config(db)
    payload = {
        "dossier_version": DOSSIER_VERSION,
        "generated_at": summary(db)["generated_at"],
        "rate_index": rate_payload(rate),
        "tenants": tenant_blocks,
    }
    checksum = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()
    return {
        "dossier_version": DOSSIER_VERSION,
        "checksum_algorithm": "SHA-256",
        "checksum": checksum,
        "payload": payload,
        "csv": dossier_csv(tenant_blocks),
    }


def rate_payload(rate) -> dict:
    return {
        "name": rate.name,
        "selic_rate": str(rate.selic_rate),
        "cdi_rate": str(rate.cdi_rate),
        "weight_selic": str(rate.weight_selic),
        "weight_cdi": str(rate.weight_cdi),
    }


def dossier_csv(tenant_blocks: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        ["record_type", "tenant_slug", "segment", "account", "holder", "balance", "reserve_50", "free_liquidity", "accrued_yield"]
    )
    for block in tenant_blocks:
        for account in block["accounts"]:
            writer.writerow(
                [
                    "position",
                    block["slug"],
                    block["segment"],
                    account["account_number"],
                    account["holder"],
                    account["balance"],
                    account["reserve_50"],
                    account["free_liquidity"],
                    account["accrued_yield"],
                ]
            )
        for alert in block["pld_coaf_alerts"]:
            writer.writerow(["pld_alert", block["slug"], block["segment"], alert["type"], alert["severity"], alert["message"], "", "", ""])
    return buffer.getvalue()
