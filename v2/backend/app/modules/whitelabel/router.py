from fastapi import APIRouter, HTTPException, status

from app.core.deps import DbSession

from .service import TenantNotFound, registry, theme

router = APIRouter(prefix="/whitelabel", tags=["whitelabel"])


@router.get("/registry")
def get_registry(db: DbSession):
    return registry(db)


@router.get("/{slug}/theme")
def get_theme(slug: str, db: DbSession):
    try:
        return theme(db, slug)
    except TenantNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
