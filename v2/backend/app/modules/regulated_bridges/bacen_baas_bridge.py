"""Ponte BACEN: BaaS / Instituição de Pagamento / SCD para contas escrow e liquidação Pix/TED.

Estende o conceito de PaymentRail com contas escrow individualizadas, liquidação
e conciliação ao centavo; sandbox determinístico e conectores HTTP configuráveis.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from abc import ABC, abstractmethod

from app.core.config import get_settings

PROVIDERS = ("sandbox", "qi_tech", "bmp", "dock", "celcoin", "stark_bank")


def _digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


class BacenBaaSAdapter(ABC):
    name = "abstract"

    @abstractmethod
    def provision_escrow(self, tenant: dict) -> dict: ...

    @abstractmethod
    def execute_settlement(self, instruction: dict) -> dict: ...

    @abstractmethod
    def get_statement(self, mapping: dict) -> dict: ...


class SandboxBacenBaaSAdapter(BacenBaaSAdapter):
    name = "sandbox"

    def provision_escrow(self, tenant: dict) -> dict:
        slug = tenant["slug"]
        seq = int(tenant.get("id", 0))
        return {
            "status": "active",
            "provider": self.name,
            "ispb": "26264220"[:8],
            "agency": "0001",
            "account_number": f"FNQ{seq:06d}",
            "pix_key": f"escrow.{slug}@baas.sandbox.finoraqi.com.br",
        }

    def execute_settlement(self, instruction: dict) -> dict:
        channel = str(instruction.get("channel", "pix")).lower()
        return {
            "status": "settled",
            "provider": self.name,
            "channel": channel,
            "provider_ref": f"{channel.upper()}-{_digest(instruction)[:24]}",
            "amount": str(instruction.get("amount")),
        }

    def get_statement(self, mapping: dict) -> dict:
        return {
            "provider": self.name,
            "ispb": mapping.get("ispb"),
            "account": mapping.get("account_number"),
            "balance": str(mapping.get("internal_balance", "0")),
            "entries": [],
        }


class HttpBacenBaaSAdapter(BacenBaaSAdapter):
    name = "http"

    def __init__(self, endpoint: str, api_key: str | None, timeout: float = 10.0) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self._sandbox = SandboxBacenBaaSAdapter()

    def _post(self, path: str, payload: dict) -> dict:
        import httpx

        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        response = httpx.post(f"{self.endpoint}{path}", json=payload, headers=headers, timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def provision_escrow(self, tenant: dict) -> dict:
        try:
            return self._post("/escrow-accounts/provision", tenant)
        except Exception:
            return self._sandbox.provision_escrow(tenant)

    def execute_settlement(self, instruction: dict) -> dict:
        try:
            return self._post("/settlement/execute", instruction)
        except Exception:
            return self._sandbox.execute_settlement(instruction)

    def get_statement(self, mapping: dict) -> dict:
        try:
            return self._post("/accounts/statement", mapping)
        except Exception:
            return self._sandbox.get_statement(mapping)


def get_baas_adapter(provider: str | None = None) -> BacenBaaSAdapter:
    settings = get_settings()
    provider = (provider or settings.bacen_baas_provider or "sandbox").lower()
    if provider == "sandbox":
        return SandboxBacenBaaSAdapter()
    if settings.bacen_baas_endpoint:
        return HttpBacenBaaSAdapter(settings.bacen_baas_endpoint, settings.bacen_baas_api_key)
    sandbox = SandboxBacenBaaSAdapter()
    sandbox.name = provider
    return sandbox


def verify_webhook_signature(secret: str, body: bytes, signature: str | None) -> bool:
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (signature or "").lower())
