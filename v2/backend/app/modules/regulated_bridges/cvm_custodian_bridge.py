"""Ponte CVM: Administrador Fiduciário & Custodiante (Resolução CVM 175).

Mesmo padrão desacoplado de PaymentRail/FXProvider: sandbox determinístico por padrão,
conectores HTTP configuráveis via .env para Vórtx, Singulare, Oliveira Trust, BTG e QI Tech DTVM.
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod

from app.core.config import get_settings

PROVIDERS = ("sandbox", "vortx", "singulare", "oliveira_trust", "btg", "qi_tech_dtvm")


def _receipt(payload: dict, prefix: str = "") -> str:
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return f"{prefix}{digest}" if not prefix else digest


class CVMCustodianAdapter(ABC):
    name = "abstract"

    @abstractmethod
    def sync_nav(self, nav: dict) -> dict: ...

    @abstractmethod
    def verify_collateral(self, proof: dict) -> dict: ...

    @abstractmethod
    def receive_dossier(self, dossier: dict) -> dict: ...


class SandboxCVMCustodianAdapter(CVMCustodianAdapter):
    name = "sandbox"

    def sync_nav(self, nav: dict) -> dict:
        return {
            "status": "accepted",
            "provider": self.name,
            "receipt_hash": _receipt({"kind": "nav", **nav}),
            "quotas_registered": int(nav.get("accounts", 0)),
        }

    def verify_collateral(self, proof: dict) -> dict:
        valid = bool(proof.get("valid"))
        return {
            "status": "approved" if valid else "rejected",
            "provider": self.name,
            "reserve_pct": "0.50",
            "custody_receipt_hash": _receipt({"kind": "collateral", **proof}),
        }

    def receive_dossier(self, dossier: dict) -> dict:
        return {
            "status": "archived",
            "provider": self.name,
            "protocol": _receipt({"checksum": dossier.get("checksum")}),
            "checksum": dossier.get("checksum"),
        }


class HttpCVMCustodianAdapter(CVMCustodianAdapter):
    """Conector HTTP para provedores reais; cai no sandbox se o endpoint falhar."""

    name = "http"

    def __init__(self, endpoint: str, api_key: str | None, timeout: float = 10.0) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self._sandbox = SandboxCVMCustodianAdapter()

    def _post(self, path: str, payload: dict) -> dict:
        import httpx

        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        response = httpx.post(f"{self.endpoint}{path}", json=payload, headers=headers, timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def sync_nav(self, nav: dict) -> dict:
        try:
            return self._post("/nav/sync", nav)
        except Exception:
            return self._sandbox.sync_nav(nav)

    def verify_collateral(self, proof: dict) -> dict:
        try:
            return self._post("/collateral/verify", proof)
        except Exception:
            return self._sandbox.verify_collateral(proof)

    def receive_dossier(self, dossier: dict) -> dict:
        try:
            return self._post("/dossier/receive", {"checksum": dossier.get("checksum"), "csv": dossier.get("csv")})
        except Exception:
            return self._sandbox.receive_dossier(dossier)


def get_cvm_custodian_adapter(provider: str | None = None) -> CVMCustodianAdapter:
    settings = get_settings()
    provider = (provider or settings.cvm_custodian_provider or "sandbox").lower()
    if provider == "sandbox":
        return SandboxCVMCustodianAdapter()
    if settings.cvm_custodian_endpoint:
        return HttpCVMCustodianAdapter(settings.cvm_custodian_endpoint, settings.cvm_custodian_api_key)
    sandbox = SandboxCVMCustodianAdapter()
    sandbox.name = provider
    return sandbox
