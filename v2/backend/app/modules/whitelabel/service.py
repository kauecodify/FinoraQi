from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import WhitelabelTenant

SEGMENTS = ("B2B", "B2C", "B2G")


class TenantNotFound(LookupError):
    pass


def get_tenant(db: Session, slug: str) -> WhitelabelTenant:
    tenant = db.scalar(select(WhitelabelTenant).where(WhitelabelTenant.slug == slug))
    if tenant is None:
        raise TenantNotFound(f"whitelabel '{slug}' não encontrado")
    return tenant


def registry(db: Session) -> dict:
    tenants = db.scalars(select(WhitelabelTenant).order_by(WhitelabelTenant.segment, WhitelabelTenant.slug)).all()
    by_segment: dict[str, list[dict]] = {segment: [] for segment in SEGMENTS}
    for t in tenants:
        by_segment.setdefault(t.segment, []).append(
            {
                "slug": t.slug,
                "name": t.name,
                "segment": t.segment,
                "admin_fee_bps": t.admin_fee_bps,
                "spread_bps": t.spread_bps,
                "is_active": t.is_active,
            }
        )
    return {"total": len(tenants), "by_segment": by_segment}


def theme(db: Session, slug: str) -> dict:
    t = get_tenant(db, slug)
    data = t.theme or {}
    return {
        "slug": t.slug,
        "name": t.name,
        "segment": t.segment,
        "css_variables": data.get("css_variables", {}),
        "logo_svg": data.get("logo_svg", ""),
        "fees": {"admin_fee_bps": t.admin_fee_bps, "spread_bps": t.spread_bps},
        "compliance": {
            "retail_limit": t.retail_limit,
            **(t.compliance_config or {}),
        },
        "models_dir": f"<MODELS_DIR>/{t.segment}/{t.slug}",
    }
