"""Provisiona 30 Whitelabels (10 B2B, 10 B2C, 10 B2G) com contas isoladas, lastro de 50% e posições demo.

Execução manual: cd v2/backend && python -m app.db.seed_whitelabels
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import utcnow
from app.modules.audit_cvm.ledger import append_entry
from app.modules.audit_cvm.models import RateIndexConfig
from app.modules.cashpool.sweep import collateral_reserve
from app.modules.cashpool.totalized import _refresh_segment_pool
from app.modules.whitelabel.models import IsolatedAccount, WhitelabelTenant

SEGMENT_PALETTES = {
    "B2B": [("#2B3A67", "#4A6BFF"), ("#1F2B4D", "#7C9CFF"), ("#23375F", "#2DCC80"), ("#2B3A67", "#FF8C42")],
    "B2C": [("#4A6BFF", "#2DCC80"), ("#3D55CC", "#FF8C42"), ("#4A6BFF", "#B08CFF"), ("#2F49B8", "#8CE0B0")],
    "B2G": [("#1E5C48", "#2DCC80"), ("#2B3A67", "#2DCC80"), ("#14532D", "#8CE0B0"), ("#264D3F", "#7CE0A8")],
}

BRANDS: dict[str, list[tuple[str, str]]] = {
    "B2B": [
        ("aurora-corp", "Aurora Capital Corp"),
        ("vetor-log", "Vetor Logística"),
        ("nexus-industrial", "Nexus Industrial"),
        ("delta-mineracao", "Delta Mineração"),
        ("orbita-agro", "Órbita Agronegócios"),
        ("helix-saude", "Helix Saúde"),
        ("quantum-varejo", "Quantum Varejo"),
        ("meridian-energia", "Meridian Energia"),
        ("atlas-construtora", "Atlas Construtora"),
        ("pilar-alimentos", "Pilar Alimentos"),
    ],
    "B2C": [
        ("finora-pop", "Finora_Pop"),
        ("pulse-invest", "Pulse Invest"),
        ("viva-renda", "Viva Renda"),
        ("nuvem-pay", "Nuvem Pay"),
        ("semente-invest", "Semente Invest"),
        ("lumen-wealth", "Lumen Wealth"),
        ("mare-digital", "Maré Digital"),
        ("terra-credi", "Terra Credi"),
        ("sol-alfa", "Sol Alfa"),
        ("zenite-cash", "Zênite Cash"),
    ],
    "B2G": [
        ("pm-aguas-claras", "Prefeitura de Águas Claras"),
        ("pm-serra-verde", "Prefeitura de Serra Verde"),
        ("ses-sp", "Secretaria Estadual de Saúde SP"),
        ("see-mg", "Secretaria de Educação MG"),
        ("mp-pr", "Ministério Público PR"),
        ("ufl-litoral", "Universidade Federal do Litoral"),
        ("hce-estadual", "Hospital das Clínicas Estadual"),
        ("aut-san-go", "Autarquia de Saneamento GO"),
        ("detran-ne", "DETRAN Regional NE"),
        ("cmc-porto-aurora", "Câmara Municipal de Porto Aurora"),
    ],
}

BALANCE_RULES = {
    "B2B": (Decimal("250000"), Decimal("37500")),
    "B2C": (Decimal("80000"), Decimal("15000")),
    "B2G": (Decimal("150000"), Decimal("22000")),
}


def _demo_cnpj(index: int) -> str:
    base = f"{index + 1:08d}0001"
    weights = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    first = sum(int(d) * w for d, w in zip(base, weights, strict=False)) % 11
    first = "0" if first < 2 else str(11 - first)
    second = sum(int(d) * w for d, w in zip(base + first, [6] + weights, strict=False)) % 11
    second = "0" if second < 2 else str(11 - second)
    return base + first + second


def _demo_cpf(index: int) -> str:
    base = f"{index + 1:09d}"
    first = (sum(int(d) * w for d, w in zip(base, range(10, 1, -1), strict=False)) * 10 % 11) % 10
    second = (sum(int(d) * w for d, w in zip(base + str(first), range(11, 1, -1), strict=False)) * 10 % 11) % 10
    return base + str(first) + str(second)


def _logo_svg(initials: str, primary: str, accent: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" width="48" height="48">'
        f'<rect width="48" height="48" rx="12" fill="{primary}"/>'
        f'<path d="M10 30 L24 10 L38 30" fill="none" stroke="{accent}" stroke-width="4" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
        f'<circle cx="24" cy="26" r="4.5" fill="{accent}"/>'
        f'<text x="24" y="42" font-family="Inter, sans-serif" font-size="7" fill="#FFFFFF" text-anchor="middle">{initials}</text></svg>'
    )


def _demo_members(slug: str, segment: str) -> list[dict]:
    return [
        {"entity_id": f"{slug} header", "account_id": f"{slug}-HDR", "role": "header"},
        {"entity_id": f"{slug} unidade 1", "account_id": f"{slug}-U1", "role": "participant"},
        {"entity_id": f"{slug} unidade 2", "account_id": f"{slug}-U2", "role": "participant"},
    ]


def _ensure_rate_config(db: Session) -> None:
    if db.scalar(select(RateIndexConfig).where(RateIndexConfig.name == "default")) is None:
        db.add(RateIndexConfig(name="default", updated_by="seed"))
        db.flush()


def seed_whitelabels(db: Session) -> dict:
    created = 0
    settings = get_settings()
    _ensure_rate_config(db)
    for segment, brands in BRANDS.items():
        palettes = SEGMENT_PALETTES[segment]
        for index, (slug, name) in enumerate(brands):
            if db.scalar(select(WhitelabelTenant).where(WhitelabelTenant.slug == slug)) is not None:
                continue
            primary, accent = palettes[index % len(palettes)]
            tenant = WhitelabelTenant(
                slug=slug,
                name=name,
                segment=segment,
                theme={
                    "css_variables": {
                        "--brand-primary": primary,
                        "--brand-accent": accent,
                        "--brand-grad": f"linear-gradient(135deg, {primary}, {accent})",
                        "--brand-surface": primary,
                    },
                    "logo_svg": _logo_svg(slug[:2].upper(), primary, accent),
                },
                admin_fee_bps=Decimal("20") if segment == "B2B" else Decimal("35"),
                spread_bps=Decimal("12") if segment == "B2B" else Decimal("25"),
                retail_limit=Decimal("100000") if segment == "B2C" else Decimal("1000000000"),
                compliance_config={
                    "requires_document": "CPF" if segment == "B2C" else "CNPJ",
                    "requires_empenho": segment == "B2G",
                    "netting_mode": "multilateral" if segment == "B2B" else "none",
                    "sovereign_index_only": segment == "B2G",
                },
                meta={"demo_members": _demo_members(slug, segment)},
            )
            db.add(tenant)
            db.flush()

            base, step = BALANCE_RULES[segment]
            balance = base + step * index + Decimal("0.37")
            account = IsolatedAccount(
                tenant_slug=slug,
                account_number=f"{slug}-0001",
                holder_name=name,
                document_id=_demo_cpf(index) if segment == "B2C" else _demo_cnpj(index),
                currency="BRL",
                balance=balance,
                reserve=collateral_reserve(balance),
                accrued_yield=Decimal("0"),
            )
            db.add(account)
            db.flush()
            append_entry(
                db,
                tenant_id=slug,
                segment=segment,
                operation_type="SEED_INITIAL_BALANCE",
                amount=balance,
                balance_after=balance,
                actor_id="seed",
                payload={"account": account.account_number, "demo": True},
            )
            models_dir = Path(settings.models_dir) / segment / slug
            models_dir.mkdir(parents=True, exist_ok=True)
            created += 1
    for segment in BRANDS:
        _refresh_segment_pool(db, segment)
    db.commit()
    total = len(db.scalars(select(WhitelabelTenant)).all())
    return {"created": created, "total": total, "seeded_at": utcnow().isoformat()}


def run() -> dict:
    from app.db.session import SessionLocal, init_db

    init_db()
    with SessionLocal() as db:
        result = seed_whitelabels(db)
    print(f"seed_whitelabels: {result}")
    return result


if __name__ == "__main__":
    run()
