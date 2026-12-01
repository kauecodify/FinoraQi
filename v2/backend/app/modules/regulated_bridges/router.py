from __future__ import annotations

import json
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.deps import CurrentUser, DbSession, get_current_user
from app.db.models import utcnow
from app.db.session import get_db
from app.modules.audit_cvm.ledger import append_entry
from app.modules.audit_cvm.pld_kyc import monitor_pld
from app.modules.audit_cvm.regulatory_export import build_dossier
from app.modules.cashpool.money import q2
from app.modules.cashpool.sweep import CollateralLockError, assert_withdrawal_allowed, collateral_reserve
from app.modules.cashpool.totalized import _refresh_segment_pool, collateral_proof, get_rate_config
from app.modules.whitelabel.models import IsolatedAccount, WhitelabelTenant
from app.modules.whitelabel.service import TenantNotFound, get_tenant

from .bacen_baas_bridge import get_baas_adapter, verify_webhook_signature
from .cvm_custodian_bridge import get_cvm_custodian_adapter
from .models import BaasAccountMapping, CustodianSyncLog

router = APIRouter(prefix="/regulated", tags=["regulated-bridges"])

cvm = APIRouter(prefix="/cvm", tags=["regulated-bridges"], dependencies=[Depends(get_current_user)])
bacen = APIRouter(prefix="/bacen", tags=["regulated-bridges"])


class TenantRef(BaseModel):
    tenant_slug: str | None = None


class SettlementIn(BaseModel):
    tenant_slug: str
    document_id: str = Field(min_length=5, max_length=24)
    amount: Decimal = Field(gt=0, decimal_places=2, max_digits=18)
    channel: str = Field(default="pix", max_length=16)
    purpose: str = Field(min_length=2, max_length=120)


def _tenants(db: Session, slug: str | None) -> list[WhitelabelTenant]:
    stmt = select(WhitelabelTenant).where(WhitelabelTenant.is_active.is_(True)).order_by(WhitelabelTenant.segment, WhitelabelTenant.slug)
    if slug:
        stmt = stmt.where(WhitelabelTenant.slug == slug)
    tenants = list(db.scalars(stmt).all())
    if slug and not tenants:
        raise TenantNotFound(f"whitelabel '{slug}' não encontrado")
    return tenants


def _log(db: Session, tenant_slug: str, provider: str, kind: str, result: dict, correlation: str | None = None) -> CustodianSyncLog:
    log = CustodianSyncLog(
        tenant_slug=tenant_slug,
        provider=provider,
        kind=kind,
        correlation_id=correlation,
        status=str(result.get("status", "pending")),
        receipt_hash=result.get("receipt_hash") or result.get("custody_receipt_hash") or result.get("protocol"),
        details=result,
    )
    db.add(log)
    db.flush()
    return log


def _cvm_nav(db: Session, tenant: WhitelabelTenant) -> dict:
    proof = collateral_proof(db, tenant.slug)
    rate = get_rate_config(db)
    return {
        "tenant": tenant.slug,
        "segment": tenant.segment,
        "subclasse_segregada": f"SC-{tenant.slug}",
        "nav_total": proof["totals"]["tvl"],
        "reserve_50": proof["totals"]["reserve_50"],
        "free_liquidity": proof["totals"]["free_liquidity"],
        "accounts": len(proof["accounts"]),
        "rate_index": {"selic": str(rate.selic_rate), "cdi": str(rate.cdi_rate), "base": 252},
        "positions": proof["accounts"],
        "mathematically_valid": proof["valid"],
    }


@cvm.post("/sync-nav")
def sync_nav(payload: TenantRef, db: DbSession, user: CurrentUser):
    tenants = _tenants(db, payload.tenant_slug)
    adapter = get_cvm_custodian_adapter()
    results = []
    for tenant in tenants:
        nav = _cvm_nav(db, tenant)
        response = adapter.sync_nav(nav)
        log = _log(db, tenant.slug, adapter.name, "nav_sync", response)
        results.append({"tenant": tenant.slug, "nav_total": nav["nav_total"], **response, "log_id": log.id})
    db.commit()
    return {"provider": adapter.name, "synced": len(results), "results": results}


@cvm.post("/verify-collateral")
def verify_collateral(payload: TenantRef, db: DbSession, user: CurrentUser):
    tenants = _tenants(db, payload.tenant_slug)
    adapter = get_cvm_custodian_adapter()
    results = []
    for tenant in tenants:
        proof = collateral_proof(db, tenant.slug)
        response = adapter.verify_collateral(proof)
        log = _log(db, tenant.slug, adapter.name, "collateral_verify", response)
        results.append(
            {
                "tenant": tenant.slug,
                "tvl": proof["totals"]["tvl"],
                "reserve_50": proof["totals"]["reserve_50"],
                "free_liquidity": proof["totals"]["free_liquidity"],
                "mathematically_valid": proof["valid"],
                **response,
                "log_id": log.id,
            }
        )
    db.commit()
    return {"provider": adapter.name, "verified": len(results), "results": results}


@cvm.get("/regulatory-dossier")
def regulatory_dossier(db: DbSession, user: CurrentUser, tenant_slug: str | None = None):
    tenants = _tenants(db, tenant_slug)
    adapter = get_cvm_custodian_adapter()
    dossier = build_dossier(db, tenant_slug)
    response = adapter.receive_dossier(dossier)
    for tenant in tenants:
        _log(db, tenant.slug, adapter.name, "dossier", response)
    db.commit()
    return {"provider": adapter.name, **response, **dossier}


@bacen.post("/escrow-accounts/provision", dependencies=[Depends(get_current_user)])
def provision_escrow(payload: TenantRef, db: DbSession, user: CurrentUser):
    tenants = _tenants(db, payload.tenant_slug)
    adapter = get_baas_adapter()
    accounts = []
    for tenant in tenants:
        provisioned = adapter.provision_escrow({"slug": tenant.slug, "id": tenant.id, "name": tenant.name})
        mapping = db.scalar(
            select(BaasAccountMapping).where(BaasAccountMapping.tenant_slug == tenant.slug, BaasAccountMapping.provider == adapter.name)
        )
        if mapping is None:
            mapping = BaasAccountMapping(tenant_slug=tenant.slug, provider=adapter.name)
            db.add(mapping)
        mapping.ispb = provisioned.get("ispb", "00000000")
        mapping.agency = provisioned.get("agency", "0001")
        mapping.account_number = provisioned.get("account_number", f"FNQ{tenant.id:06d}")
        mapping.pix_key = provisioned.get("pix_key", f"escrow.{tenant.slug}@finoraqi.sandbox")
        mapping.status = provisioned.get("status", "active")
        accounts.append({k: getattr(mapping, k) for k in ("tenant_slug", "ispb", "agency", "account_number", "pix_key", "status")})
    db.commit()
    return {"provider": adapter.name, "provisioned": len(accounts), "accounts": accounts}


@bacen.post("/settlement/execute", dependencies=[Depends(get_current_user)])
def execute_settlement(payload: SettlementIn, db: DbSession, user: CurrentUser):
    tenant = get_tenant(db, payload.tenant_slug)
    document = "".join(ch for ch in payload.document_id if ch.isdigit())
    account = db.scalar(select(IsolatedAccount).where(IsolatedAccount.tenant_slug == tenant.slug, IsolatedAccount.document_id == document))
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conta isolada não encontrada para o documento informado")
    try:
        assert_withdrawal_allowed(account.balance, payload.amount)
    except CollateralLockError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc

    adapter = get_baas_adapter()
    mapping = db.scalar(
        select(BaasAccountMapping).where(BaasAccountMapping.tenant_slug == tenant.slug, BaasAccountMapping.provider == adapter.name)
    )
    if mapping is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "conta escrow BaaS não provisionada para este whitelabel")

    alerts = monitor_pld(
        db,
        tenant=tenant,
        account=account,
        amount=payload.amount,
        declared_backing=payload.amount,
        holder_name=account.holder_name,
    )
    response = adapter.execute_settlement(
        {
            "tenant": tenant.slug,
            "account": mapping.account_number,
            "ispb": mapping.ispb,
            "amount": str(payload.amount),
            "channel": payload.channel,
            "purpose": payload.purpose,
        }
    )

    account.balance -= payload.amount
    account.reserve = collateral_reserve(account.balance)
    append_entry(
        db,
        tenant_id=tenant.slug,
        segment=tenant.segment,
        operation_type="SETTLEMENT_EXECUTED",
        amount=payload.amount,
        balance_after=account.balance,
        actor_id=str(user.id),
        payload={"provider_ref": response.get("provider_ref"), "channel": response.get("channel"), "purpose": payload.purpose},
    )
    mapping.last_settlement_at = utcnow()
    _refresh_segment_pool(db, tenant.segment)
    db.commit()
    return {
        "tenant": tenant.slug,
        "amount": str(payload.amount),
        "channel": response.get("channel"),
        "provider": response.get("provider"),
        "provider_ref": response.get("provider_ref"),
        "status": response.get("status"),
        "balance": str(account.balance),
        "reserve_50": str(account.reserve),
        "free_liquidity": str(q2(account.balance - account.reserve)),
        "alerts": alerts,
    }


@bacen.post("/reconcile", dependencies=[Depends(get_current_user)])
def reconcile(payload: TenantRef, db: DbSession, user: CurrentUser):
    tenants = _tenants(db, payload.tenant_slug)
    adapter = get_baas_adapter()
    results, divergences = [], []
    for tenant in tenants:
        mappings = db.scalars(select(BaasAccountMapping).where(BaasAccountMapping.tenant_slug == tenant.slug)).all()
        internal_total = db.scalar(
            select(func.coalesce(func.sum(IsolatedAccount.balance), 0)).where(IsolatedAccount.tenant_slug == tenant.slug)
        )
        expected = Decimal(str(internal_total))
        for mapping in mappings:
            statement = adapter.get_statement(
                {"ispb": mapping.ispb, "account_number": mapping.account_number, "internal_balance": str(expected)}
            )
            reported = Decimal(str(statement.get("balance", "0")))
            diff = (expected - reported).quantize(Decimal("0.01"))
            entry = {
                "tenant": tenant.slug,
                "account": mapping.account_number,
                "internal_balance": str(expected),
                "provider_balance": str(reported),
                "difference": str(diff),
                "matched": diff == 0,
            }
            results.append(entry)
            if diff != 0:
                divergences.append(entry)
    return {
        "provider": adapter.name,
        "reconciled": len(results),
        "matched": not divergences,
        "divergences": divergences,
        "results": results[:100],
    }


@bacen.post("/webhooks/settlement")
async def settlement_webhook(request: Request, db: Session = Depends(get_db)):
    body = await request.body()
    signature = request.headers.get("X-Finora-Signature", "")
    if not verify_webhook_signature(get_settings().baas_webhook_secret, body, signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "assinatura HMAC-SHA256 inválida")
    try:
        event = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "payload JSON inválido") from exc
    db.add(
        CustodianSyncLog(
            tenant_slug=str(event.get("tenant", "unknown")),
            provider=str(event.get("provider", get_settings().bacen_baas_provider)),
            kind="baas_webhook",
            correlation_id=event.get("provider_ref"),
            status="confirmed",
            receipt_hash=event.get("provider_ref"),
            details=event,
        )
    )
    db.commit()
    return {"status": "accepted", "event_type": event.get("type"), "provider_ref": event.get("provider_ref")}


router.include_router(cvm)
router.include_router(bacen)
