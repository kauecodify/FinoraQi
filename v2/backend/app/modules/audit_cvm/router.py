from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.core.deps import DbSession
from app.modules.audit_cvm.regulatory_export import build_dossier
from app.modules.whitelabel.service import TenantNotFound, get_tenant

from .ledger import verify_ledger_chain
from .models import ComplianceAlert

router = APIRouter(prefix="/audit", tags=["audit-cvm"])


@router.get("/verify-chain/{tenant_slug}")
def verify_chain(tenant_slug: str, db: DbSession):
    try:
        get_tenant(db, tenant_slug)
    except TenantNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return verify_ledger_chain(db, tenant_slug)


@router.get("/alerts")
def alerts(db: DbSession, tenant_slug: str | None = None, limit: int = 100):
    stmt = select(ComplianceAlert).order_by(ComplianceAlert.id.desc()).limit(min(limit, 500))
    if tenant_slug:
        stmt = stmt.where(ComplianceAlert.tenant_id == tenant_slug)
    rows = db.scalars(stmt).all()
    return {
        "total": len(rows),
        "alerts": [
            {
                "id": a.id,
                "tenant": a.tenant_id,
                "segment": a.segment,
                "type": a.alert_type,
                "severity": a.severity,
                "message": a.message,
                "resolved": a.resolved,
                "created_at": a.created_at.isoformat(),
            }
            for a in rows
        ],
    }


@router.get("/regulatory-dossier")
def regulatory_dossier(db: DbSession, tenant_slug: str | None = None):
    if tenant_slug:
        try:
            get_tenant(db, tenant_slug)
        except TenantNotFound as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return build_dossier(db, tenant_slug)
