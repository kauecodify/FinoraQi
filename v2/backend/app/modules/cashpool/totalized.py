"""Infraestrutura Totalizada Multi-Whitelabel: aporte segregado, lastro de 50% e rendimento SELIC+CDI (base 252)."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import CurrentUser, DbSession
from app.db.models import utcnow
from app.modules.audit_cvm.ledger import append_entry, verify_ledger_chain
from app.modules.audit_cvm.models import RateIndexConfig
from app.modules.audit_cvm.pld_kyc import RegulatoryBlock, check_suitability, monitor_pld, only_digits
from app.modules.audit_cvm.segments import get_rules
from app.modules.cashpool.money import q2
from app.modules.cashpool.sweep import CollateralLockError, assert_withdrawal_allowed, available_balance, collateral_reserve
from app.modules.cashpool.yield_alloc import daily_yield, index_daily_factor
from app.modules.whitelabel.models import IsolatedAccount, SegmentPool, WhitelabelTenant
from app.modules.whitelabel.service import TenantNotFound, get_tenant

SEGMENT_NAMES = {"B2B": "B2B Corporativo", "B2C": "B2C Varejo", "B2G": "B2G Governamental"}
SEED_ENTRY_TYPE = "SEED_INITIAL_BALANCE"


class DepositIn(BaseModel):
    tenant_slug: str
    holder_name: str = Field(min_length=2, max_length=120)
    document_id: str = Field(min_length=5, max_length=24)
    amount: Decimal = Field(gt=0, decimal_places=2, max_digits=18)
    declared_backing: Decimal = Field(default=Decimal("0"), ge=0, decimal_places=2, max_digits=18)
    pep: bool = False
    suitability_profile: str = Field(default="conservador", max_length=32)
    empenho_number: str | None = Field(default=None, max_length=64)
    dotacao_orcamentaria: str | None = Field(default=None, max_length=64)


class WithdrawIn(BaseModel):
    tenant_slug: str
    document_id: str = Field(min_length=5, max_length=24)
    amount: Decimal = Field(gt=0, decimal_places=2, max_digits=18)


class AccrueIn(BaseModel):
    tenant_slug: str | None = None


class RatesIn(BaseModel):
    selic_rate: Decimal = Field(gt=0, le=100)
    cdi_rate: Decimal = Field(gt=0, le=100)
    weight_selic: Decimal = Field(default=Decimal("0.5"), ge=0, le=1)


router = APIRouter(prefix="/cashpool/totalized", tags=["cashpool-totalized"])


def _tenant(db: Session, slug: str) -> WhitelabelTenant:
    try:
        return get_tenant(db, slug)
    except TenantNotFound as exc:
        raise TenantNotFound(str(exc)) from exc


def _account(db: Session, tenant: WhitelabelTenant, document_id: str | None, holder: str | None = None) -> IsolatedAccount:
    doc = only_digits(document_id)
    account = db.scalar(select(IsolatedAccount).where(IsolatedAccount.tenant_slug == tenant.slug, IsolatedAccount.document_id == doc))
    if account is not None:
        return account
    seq = db.scalar(select(func.count(IsolatedAccount.id)).where(IsolatedAccount.tenant_slug == tenant.slug)) or 0
    account = IsolatedAccount(
        tenant_slug=tenant.slug,
        account_number=f"{tenant.slug}-{seq + 1:04d}",
        holder_name=holder or tenant.name,
        document_id=doc,
        currency="BRL",
        balance=Decimal("0"),
        reserve=Decimal("0"),
        accrued_yield=Decimal("0"),
    )
    db.add(account)
    db.flush()
    return account


def _refresh_segment_pool(db: Session, segment: str) -> None:
    totals = db.execute(
        select(
            func.coalesce(func.sum(IsolatedAccount.balance), 0),
            func.coalesce(func.sum(IsolatedAccount.reserve), 0),
            func.coalesce(func.sum(IsolatedAccount.accrued_yield), 0),
        )
        .join(WhitelabelTenant, WhitelabelTenant.slug == IsolatedAccount.tenant_slug)
        .where(WhitelabelTenant.segment == segment)
    ).one()
    total, reserve, accrued = (Decimal(t) for t in totals)
    pool = db.scalar(select(SegmentPool).where(SegmentPool.segment == segment))
    if pool is None:
        pool = SegmentPool(segment=segment, name=SEGMENT_NAMES.get(segment, segment))
        db.add(pool)
    pool.total_balance, pool.reserve_balance = total, reserve
    pool.free_liquidity, pool.accrued_yield = q2(total - reserve), accrued
    db.flush()


def deposit(db: Session, payload: DepositIn, actor_id: str) -> dict:
    tenant = _tenant(db, payload.tenant_slug)
    rules = get_rules(tenant.segment)
    errors = rules.validate_deposit(
        amount=payload.amount,
        document_id=payload.document_id,
        empenho_number=payload.empenho_number,
        dotacao_orcamentaria=payload.dotacao_orcamentaria,
    )
    if errors:
        raise RegulatoryBlock("; ".join(errors))
    errors = check_suitability(tenant.segment, payload.amount, payload.suitability_profile, tenant.retail_limit)
    if errors:
        raise RegulatoryBlock("; ".join(errors))

    account = _account(db, tenant, payload.document_id, payload.holder_name)
    alerts = monitor_pld(
        db,
        tenant=tenant,
        account=account,
        amount=payload.amount,
        declared_backing=payload.declared_backing,
        holder_name=payload.holder_name,
        pep=payload.pep,
    )

    doc = only_digits(payload.document_id)
    new_balance = account.balance + payload.amount
    account.balance = new_balance
    new_reserve = collateral_reserve(new_balance)
    reserve_delta = new_reserve - account.reserve
    account.reserve = new_reserve
    db.flush()

    entry = append_entry(
        db,
        tenant_id=tenant.slug,
        segment=tenant.segment,
        operation_type="DEPOSIT",
        amount=payload.amount,
        balance_after=new_balance,
        actor_id=doc,
        payload={"holder": payload.holder_name, "declared_backing": str(payload.declared_backing)},
    )
    append_entry(
        db,
        tenant_id=tenant.slug,
        segment=tenant.segment,
        operation_type="COLLATERAL_LOCK_50",
        amount=reserve_delta,
        balance_after=new_balance,
        actor_id=actor_id,
        payload={"reserve_total": str(new_reserve), "account": account.account_number},
    )
    _refresh_segment_pool(db, tenant.segment)
    db.commit()
    return _position_response(tenant, account, payload.amount, entry.entry_hash, alerts, rules.flags(amount=payload.amount))


def withdraw(db: Session, payload: WithdrawIn, actor_id: str) -> dict:
    tenant = _tenant(db, payload.tenant_slug)
    account = db.scalar(
        select(IsolatedAccount).where(
            IsolatedAccount.tenant_slug == tenant.slug, IsolatedAccount.document_id == only_digits(payload.document_id)
        )
    )
    if account is None:
        raise TenantNotFound(f"conta isolada não encontrada para o documento em '{tenant.slug}'")
    try:
        assert_withdrawal_allowed(account.balance, payload.amount)
    except CollateralLockError as exc:
        append_entry(
            db,
            tenant_id=tenant.slug,
            segment=tenant.segment,
            operation_type="BLOCKED_WITHDRAWAL",
            amount=payload.amount,
            balance_after=account.balance,
            actor_id=actor_id,
            payload={"reason": str(exc)},
        )
        db.commit()
        raise
    account.balance -= payload.amount
    new_reserve = collateral_reserve(account.balance)
    reserve_delta = new_reserve - account.reserve
    account.reserve = new_reserve
    db.flush()
    entry = append_entry(
        db,
        tenant_id=tenant.slug,
        segment=tenant.segment,
        operation_type="WITHDRAWAL",
        amount=payload.amount,
        balance_after=account.balance,
        actor_id=actor_id,
        payload={"account": account.account_number},
    )
    if reserve_delta != 0:
        append_entry(
            db,
            tenant_id=tenant.slug,
            segment=tenant.segment,
            operation_type="COLLATERAL_LOCK_50",
            amount=reserve_delta,
            balance_after=account.balance,
            actor_id=actor_id,
            payload={"reserve_total": str(new_reserve), "account": account.account_number},
        )
    _refresh_segment_pool(db, tenant.segment)
    db.commit()
    return _position_response(tenant, account, payload.amount, entry.entry_hash, [], [])


def accrue_yield(db: Session, payload: AccrueIn, actor_id: str) -> dict:
    stmt = (
        select(IsolatedAccount, WhitelabelTenant)
        .join(WhitelabelTenant, WhitelabelTenant.slug == IsolatedAccount.tenant_slug)
        .where(WhitelabelTenant.is_active.is_(True), IsolatedAccount.balance > 0)
        .order_by(IsolatedAccount.tenant_slug, IsolatedAccount.id)
    )
    if payload.tenant_slug:
        stmt = stmt.where(IsolatedAccount.tenant_slug == payload.tenant_slug)
    rows = db.execute(stmt).all()
    rate = get_rate_config(db)
    factor = index_daily_factor(rate.selic_rate, rate.cdi_rate, rate.weight_selic, rate.weight_cdi)
    results, touched_segments = [], set()
    for account, tenant in rows:
        yield_amount = daily_yield(account.balance, factor)
        if yield_amount <= 0:
            continue
        account.balance = account.balance + yield_amount
        account.accrued_yield = account.accrued_yield + yield_amount
        new_reserve = collateral_reserve(account.balance)
        reserve_delta = new_reserve - account.reserve
        account.reserve = new_reserve
        append_entry(
            db,
            tenant_id=tenant.slug,
            segment=tenant.segment,
            operation_type="YIELD_ACCRUAL",
            amount=yield_amount,
            balance_after=account.balance,
            actor_id=actor_id,
            payload={"daily_factor": format(factor, ".12f"), "account": account.account_number},
        )
        if reserve_delta != 0:
            append_entry(
                db,
                tenant_id=tenant.slug,
                segment=tenant.segment,
                operation_type="COLLATERAL_LOCK_50",
                amount=reserve_delta,
                balance_after=account.balance,
                actor_id=actor_id,
                payload={"reserve_total": str(new_reserve), "account": account.account_number},
            )
        touched_segments.add(tenant.segment)
        results.append(
            {
                "tenant_slug": tenant.slug,
                "segment": tenant.segment,
                "account": account.account_number,
                "yield": str(yield_amount),
                "balance": str(account.balance),
                "reserve_50": str(account.reserve),
            }
        )
    for segment in sorted(touched_segments):
        _refresh_segment_pool(db, segment)
    db.commit()
    return {
        "accrued_accounts": len(results),
        "total_accrued": str(sum((Decimal(r["yield"]) for r in results), Decimal("0"))),
        "daily_factor": format(factor, ".12f"),
        "rate": rate_payload(rate),
        "results": results[:100],
    }


def get_rate_config(db: Session) -> RateIndexConfig:
    rate = db.scalar(select(RateIndexConfig).where(RateIndexConfig.name == "default"))
    if rate is None:
        rate = RateIndexConfig(name="default")
        db.add(rate)
        db.flush()
    return rate


def update_rate_config(db: Session, payload: RatesIn, actor_id: str) -> dict:
    rate = get_rate_config(db)
    rate.selic_rate = payload.selic_rate
    rate.cdi_rate = payload.cdi_rate
    rate.weight_selic = payload.weight_selic
    rate.weight_cdi = Decimal("1") - payload.weight_selic
    rate.updated_by = actor_id
    db.commit()
    return rate_payload(rate)


def rate_payload(rate: RateIndexConfig) -> dict:
    factor = index_daily_factor(rate.selic_rate, rate.cdi_rate, rate.weight_selic, rate.weight_cdi)
    annual = rate.selic_rate * rate.weight_selic + rate.cdi_rate * rate.weight_cdi
    return {
        "name": rate.name,
        "selic_rate": str(rate.selic_rate),
        "cdi_rate": str(rate.cdi_rate),
        "weight_selic": str(rate.weight_selic),
        "weight_cdi": str(rate.weight_cdi),
        "effective_annual_pct": str(annual.quantize(Decimal("0.0001"))),
        "daily_factor": format(factor, ".12f"),
    }


def summary(db: Session) -> dict:
    tenants = db.scalars(select(WhitelabelTenant).where(WhitelabelTenant.is_active.is_(True)).order_by(WhitelabelTenant.slug)).all()
    rate = get_rate_config(db)
    factor = index_daily_factor(rate.selic_rate, rate.cdi_rate, rate.weight_selic, rate.weight_cdi)
    accounts = db.scalars(select(IsolatedAccount)).all()
    grouped: dict[str, list[IsolatedAccount]] = {}
    for account in accounts:
        grouped.setdefault(account.tenant_slug, []).append(account)

    by_segment = {segment: _empty_totals() for segment in SEGMENT_NAMES}
    whitelabels = []
    for tenant in tenants:
        rows = grouped.get(tenant.slug, [])
        totals = _totals(rows, factor)
        for key in totals:
            by_segment.setdefault(tenant.segment, _empty_totals())[key] += totals[key]
        whitelabels.append({"slug": tenant.slug, "name": tenant.name, "segment": tenant.segment, **_stringify(totals)})
    global_totals = _totals(accounts, factor)
    return {
        "generated_at": utcnow().isoformat(),
        "rate": rate_payload(rate),
        "global": {"tenants": len(tenants), "accounts": len(accounts), **_stringify(global_totals)},
        "by_segment": {
            segment: {**_stringify(values), "tenants": sum(1 for t in tenants if t.segment == segment)}
            for segment, values in by_segment.items()
        },
        "whitelabels": whitelabels,
    }


def _empty_totals() -> dict[str, Decimal]:
    return {
        "tvl": Decimal("0"),
        "reserve_50": Decimal("0"),
        "free_liquidity": Decimal("0"),
        "accrued_yield": Decimal("0"),
        "daily_yield_estimate": Decimal("0"),
    }


def _totals(accounts: list[IsolatedAccount], factor: Decimal) -> dict[str, Decimal]:
    totals = _empty_totals()
    for account in accounts:
        totals["tvl"] += account.balance
        totals["reserve_50"] += account.reserve
        totals["accrued_yield"] += account.accrued_yield
        totals["daily_yield_estimate"] += daily_yield(account.balance, factor)
    totals["free_liquidity"] = totals["tvl"] - totals["reserve_50"]
    return totals


def _stringify(totals: dict[str, Decimal]) -> dict[str, str]:
    return {key: str(value.quantize(Decimal("0.01"))) for key, value in totals.items()}


def collateral_proof(db: Session, slug: str) -> dict:
    tenant = _tenant(db, slug)
    accounts = db.scalars(select(IsolatedAccount).where(IsolatedAccount.tenant_slug == slug)).all()
    totals = _totals(accounts, Decimal("0"))
    expected = collateral_reserve(totals["tvl"])
    valid = expected == totals["reserve_50"]
    return {
        "tenant": tenant.slug,
        "segment": tenant.segment,
        "totals": _stringify(totals),
        "reserve_pct": "0.50",
        "expected_reserve": str(expected),
        "valid": valid,
        "accounts": [
            {
                "account_number": a.account_number,
                "holder": a.holder_name,
                "document": a.document_id,
                "balance": str(a.balance),
                "reserve_50": str(a.reserve),
                "free_liquidity": str(available_balance(a.balance)),
                "accrued_yield": str(a.accrued_yield),
            }
            for a in accounts
        ],
    }


def _position_response(tenant, account, amount, entry_hash, alerts, flags) -> dict:
    return {
        "tenant": tenant.slug,
        "segment": tenant.segment,
        "account": account.account_number,
        "holder": account.holder_name,
        "amount": str(amount),
        "balance": str(account.balance),
        "reserve_50": str(account.reserve),
        "available": str(available_balance(account.balance)),
        "accrued_yield": str(account.accrued_yield),
        "ledger_entry_hash": entry_hash,
        "alerts": alerts,
        "flags": flags,
    }


@router.get("/summary")
def get_summary(db: DbSession):
    return summary(db)


@router.get("/rates")
def get_rates(db: DbSession):
    return rate_payload(get_rate_config(db))


@router.post("/rates")
def set_rates(payload: RatesIn, db: DbSession, user: CurrentUser):
    return update_rate_config(db, payload, actor_id=str(user.id))


@router.post("/deposit", status_code=201)
def post_deposit(payload: DepositIn, db: DbSession, user: CurrentUser):
    return _run(db, lambda: deposit(db, payload, actor_id=str(user.id)))


@router.post("/withdraw")
def post_withdraw(payload: WithdrawIn, db: DbSession, user: CurrentUser):
    return _run(db, lambda: withdraw(db, payload, actor_id=str(user.id)))


@router.post("/accrue-yield")
def post_accrue(payload: AccrueIn, db: DbSession, user: CurrentUser):
    return _run(db, lambda: accrue_yield(db, payload, actor_id=str(user.id)))


@router.get("/ledger/{tenant_slug}")
def get_ledger(tenant_slug: str, db: DbSession, limit: int = 50):
    return _run(db, lambda: _ledger(db, tenant_slug, min(limit, 200)))


def _ledger(db: Session, tenant_slug: str, limit: int) -> dict:
    from app.modules.audit_cvm.models import ImmutableAuditLedger

    _tenant(db, tenant_slug)
    chain = verify_ledger_chain(db, tenant_slug)
    entries = db.scalars(
        select(ImmutableAuditLedger)
        .where(ImmutableAuditLedger.tenant_id == tenant_slug)
        .order_by(ImmutableAuditLedger.id.desc())
        .limit(limit)
    ).all()
    return {
        "chain": chain,
        "entries": [
            {
                "id": e.id,
                "operation_type": e.operation_type,
                "amount": str(e.amount),
                "balance_after": str(e.balance_after),
                "actor_id": e.actor_id,
                "entry_hash": e.entry_hash,
                "timestamp_utc": e.timestamp_utc.isoformat(),
            }
            for e in entries
        ],
    }


def _run(db: Session, fn):
    try:
        return fn()
    except TenantNotFound as exc:
        db.rollback()
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except (RegulatoryBlock, CollateralLockError) as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
