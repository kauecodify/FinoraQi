import hashlib
import hmac
import json
from decimal import Decimal

from fastapi import status
from sqlalchemy import select

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.modules.audit_cvm.models import ImmutableAuditLedger


def _registry(client) -> dict:
    response = client.get("/api/v1/whitelabel/registry")
    assert response.status_code == status.HTTP_200_OK, response.text
    return response.json()


def _slug(data: dict, segment: str, index: int = 0) -> str:
    return data["by_segment"][segment][index]["slug"]


def _cnpj(seed: int) -> str:
    base = f"{seed:08d}0001"
    weights = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    first = sum(int(d) * w for d, w in zip(base, weights, strict=False)) % 11
    first = "0" if first < 2 else str(11 - first)
    second = sum(int(d) * w for d, w in zip(base + first, [6] + weights, strict=False)) % 11
    second = "0" if second < 2 else str(11 - second)
    return base + first + second


def _cpf(seed: int) -> str:
    base = f"{seed:09d}"
    first = (sum(int(d) * w for d, w in zip(base, range(10, 1, -1), strict=False)) * 10 % 11) % 10
    second = (sum(int(d) * w for d, w in zip(base + str(first), range(11, 1, -1), strict=False)) * 10 % 11) % 10
    return base + str(first) + str(second)


def _deposit(client, auth, slug: str, document: str, amount: str, segment: str = "B2B", **extra) -> dict:
    payload = {
        "tenant_slug": slug,
        "holder_name": "Titular Demo",
        "document_id": document,
        "amount": amount,
        **({"empenho_number": "2024NE000123"} if segment == "B2G" else {}),
        **({"dotacao_orcamentaria": "08.122-2024-05.001"} if segment == "B2G" else {}),
        **extra,
    }
    return client.post("/api/v1/cashpool/totalized/deposit", json=payload, headers=auth)


def _tvl(summary: dict, slug: str) -> Decimal:
    entry = next(w for w in summary["whitelabels"] if w["slug"] == slug)
    return Decimal(entry["tvl"])


def test_provisioning_30_whitelabels_and_theme(client, auth):
    data = _registry(client)
    assert data["total"] == 30
    for segment in ("B2B", "B2C", "B2G"):
        assert len(data["by_segment"][segment]) == 10
    theme = client.get(f"/api/v1/whitelabel/{_slug(data, 'B2B')}/theme").json()
    assert theme["css_variables"]["--brand-primary"].startswith("#")
    assert theme["logo_svg"].startswith("<svg")
    assert theme["models_dir"].split("/")[1] in ("B2B", "B2C", "B2G")


def test_patrimonial_segregation_between_tenants(client, auth):
    data = _registry(client)
    slug_a, slug_b = _slug(data, "B2B"), _slug(data, "B2C")
    before = client.get("/api/v1/cashpool/totalized/summary").json()
    response = _deposit(client, auth, slug_a, _cnpj(11), "1000.00")
    assert response.status_code == status.HTTP_201_CREATED, response.text
    after = client.get("/api/v1/cashpool/totalized/summary").json()
    assert _tvl(after, slug_a) == _tvl(before, slug_a) + Decimal("1000.00")
    assert _tvl(after, slug_b) == _tvl(before, slug_b)


def test_deposit_with_exact_50_percent_collateral_lock(client, auth):
    data = _registry(client)
    slug = _slug(data, "B2B", 1)
    document = _cnpj(22)
    response = _deposit(client, auth, slug, document, "10000.00")
    assert response.status_code == status.HTTP_201_CREATED, response.text
    body = response.json()
    balance, available = Decimal(body["balance"]), Decimal(body["available"])
    assert Decimal(body["reserve_50"]) == (balance / 2).quantize(Decimal("0.01"))

    blocked = client.post(
        "/api/v1/cashpool/totalized/withdraw",
        json={"tenant_slug": slug, "document_id": document, "amount": str(available + Decimal("0.01"))},
        headers=auth,
    )
    assert blocked.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "reserva_lastro_50" in blocked.json()["detail"]

    ok = client.post(
        "/api/v1/cashpool/totalized/withdraw",
        json={"tenant_slug": slug, "document_id": document, "amount": str(available)},
        headers=auth,
    )
    assert ok.status_code == status.HTTP_200_OK, ok.text
    assert Decimal(ok.json()["balance"]) == balance - available


def test_segment_rules_b2g_empenho_and_documents(client, auth):
    data = _registry(client)
    b2g = _slug(data, "B2G")
    missing = client.post(
        "/api/v1/cashpool/totalized/deposit",
        json={"tenant_slug": b2g, "holder_name": "Ente Publico", "document_id": _cnpj(33), "amount": "5000.00"},
        headers=auth,
    )
    assert missing.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "empenho" in missing.json()["detail"].lower()

    ok = _deposit(client, auth, b2g, _cnpj(33), "5000.00", segment="B2G")
    assert ok.status_code == status.HTTP_201_CREATED, ok.text
    assert "tcu_baixo_risco_selic_cdi_soberano" in ok.json()["flags"]

    b2c = _slug(data, "B2C")
    invalid_cpf = _deposit(client, auth, b2c, "11111111111", "500.00", segment="B2C")
    assert invalid_cpf.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    b2b = _slug(data, "B2B", 2)
    invalid_cnpj = _deposit(client, auth, b2b, "11111111111111", "500.00")
    assert invalid_cnpj.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_pld_coaf_alerts_large_unbacked_and_smurfing(client, auth):
    data = _registry(client)
    b2c = _slug(data, "B2C", 1)
    response = _deposit(client, auth, b2c, _cpf(44), "150000.00", segment="B2C", declared_backing="0", suitability_profile="adequado")
    assert response.status_code == status.HTTP_201_CREATED
    assert "PLD_LARGE_UNBACKED" in response.json()["alerts"]

    document = _cpf(55)
    for _ in range(4):
        client.post(
            "/api/v1/cashpool/totalized/deposit",
            json={"tenant_slug": b2c, "holder_name": "Fracionador Demo", "document_id": document, "amount": "16000.00"},
            headers=auth,
        )
    alerts = client.get("/api/v1/audit/alerts", params={"tenant_slug": b2c}).json()
    types = {a["type"] for a in alerts["alerts"]}
    assert "PLD_SMURFING" in types


def test_suitability_block_above_retail_limit(client, auth):
    data = _registry(client)
    b2c = _slug(data, "B2C", 2)
    response = _deposit(
        client,
        auth,
        b2c,
        _cpf(66),
        "250000.00",
        segment="B2C",
        declared_backing="250000.00",
        suitability_profile="conservador",
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "suitability" in response.json()["detail"].lower()


def test_immutable_ledger_chain_integrity_and_tamper_detection(client, auth):
    data = _registry(client)
    slug = _slug(data, "B2G", 9)
    ok = client.get(f"/api/v1/audit/verify-chain/{slug}").json()
    assert ok["valid"] is True
    assert ok["entries"] >= 1

    with SessionLocal() as db:
        entry = db.scalar(select(ImmutableAuditLedger).where(ImmutableAuditLedger.tenant_id == slug).order_by(ImmutableAuditLedger.id))
        entry.amount = entry.amount + Decimal("0.01")
        tampered_id = entry.id
        db.commit()

    tampered = client.get(f"/api/v1/audit/verify-chain/{slug}").json()
    assert tampered["valid"] is False
    assert tampered["first_invalid_id"] == tampered_id


def test_regulated_bridges_cvm_and_bacen_flows(client, auth):
    data = _registry(client)
    slug = _slug(data, "B2B", 3)
    document = _cnpj(77)
    assert _deposit(client, auth, slug, document, "5000.00").status_code == status.HTTP_201_CREATED

    provisioned = client.post("/api/v1/regulated/bacen/escrow-accounts/provision", json={}, headers=auth)
    assert provisioned.status_code == status.HTTP_200_OK, provisioned.text
    assert provisioned.json()["provisioned"] == 30
    escrow = next(a for a in provisioned.json()["accounts"] if a["tenant_slug"] == slug)
    assert len(escrow["ispb"]) == 8 and escrow["pix_key"]

    settlement = client.post(
        "/api/v1/regulated/bacen/settlement/execute",
        json={"tenant_slug": slug, "document_id": document, "amount": "100.00", "channel": "pix", "purpose": "pagamento fornecedor"},
        headers=auth,
    )
    assert settlement.status_code == status.HTTP_200_OK, settlement.text
    provider_ref = settlement.json()["provider_ref"]

    oversized = client.post(
        "/api/v1/regulated/bacen/settlement/execute",
        json={"tenant_slug": slug, "document_id": document, "amount": "999999999.00", "channel": "pix", "purpose": "teste"},
        headers=auth,
    )
    assert oversized.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    reconcile = client.post("/api/v1/regulated/bacen/reconcile", json={}, headers=auth)
    assert reconcile.status_code == status.HTTP_200_OK
    assert reconcile.json()["matched"] is True
    assert reconcile.json()["divergences"] == []

    secret = get_settings().baas_webhook_secret
    body = json.dumps({"type": "settlement.confirmed", "provider_ref": provider_ref, "tenant": slug}).encode()
    good = client.post(
        "/api/v1/regulated/bacen/webhooks/settlement",
        content=body,
        headers={"X-Finora-Signature": hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), "Content-Type": "application/json"},
    )
    assert good.status_code == status.HTTP_200_OK, good.text

    bad = client.post(
        "/api/v1/regulated/bacen/webhooks/settlement",
        content=body,
        headers={"X-Finora-Signature": "0" * 64, "Content-Type": "application/json"},
    )
    assert bad.status_code == status.HTTP_401_UNAUTHORIZED

    nav = client.post("/api/v1/regulated/cvm/sync-nav", json={"tenant_slug": slug}, headers=auth)
    assert nav.status_code == status.HTTP_200_OK
    assert len(nav.json()["results"][0]["receipt_hash"]) == 64

    collateral = client.post("/api/v1/regulated/cvm/verify-collateral", json={"tenant_slug": slug}, headers=auth)
    assert collateral.status_code == status.HTTP_200_OK
    assert collateral.json()["results"][0]["status"] == "approved"

    dossier = client.get("/api/v1/audit/regulatory-dossier", params={"tenant_slug": slug})
    assert dossier.status_code == status.HTTP_200_OK
    dossier_data = dossier.json()
    assert len(dossier_data["checksum"]) == 64
    assert "record_type" in dossier_data["csv"]
    assert dossier_data["payload"]["tenants"][0]["ledger_chain_proof"]["valid"] is True


def test_accrue_yield_indexed_base_252(client, auth):
    data = _registry(client)
    slug = _slug(data, "B2B", 4)
    document = _cnpj(88)
    deposit = _deposit(client, auth, slug, document, "100000.00")
    assert deposit.status_code == status.HTTP_201_CREATED
    balance_before = Decimal(deposit.json()["balance"])

    rates = client.get("/api/v1/cashpool/totalized/rates").json()
    annual = Decimal(rates["effective_annual_pct"])
    expected_daily = (balance_before * ((Decimal("1") + annual / 100) ** (Decimal(1) / Decimal(252)) - 1)).quantize(Decimal("0.01"))

    accrual = client.post("/api/v1/cashpool/totalized/accrue-yield", json={"tenant_slug": slug}, headers=auth)
    assert accrual.status_code == status.HTTP_200_OK, accrual.text
    result = next(r for r in accrual.json()["results"] if r["account"].endswith("-0002"))
    assert Decimal(result["yield"]) == expected_daily
    assert Decimal(result["reserve_50"]) == (Decimal(result["balance"]) / 2).quantize(Decimal("0.01"))
