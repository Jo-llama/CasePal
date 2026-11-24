# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Pseudonymiser HTTP service (internal). Only the api may call it."""

from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from casepal_core.logging import configure_logging
from casepal_core.pii import Accepted
from casepal_core.sealed import ReceiptKey
from casepal_core.service_auth import CallerUnknown, build_callers, token_source
from casepal_core.settings import Environment
from casepal_pseudo.config import load_generalisation, load_keep_policy
from casepal_pseudo.detectors.base import Detector
from casepal_pseudo.pipeline import Pseudonymiser, VaultPort


class PseudoSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CASEPAL_PSEUDO_", env_file=".env", extra="ignore")

    env: Environment = Field(default=Environment.LOCAL, validation_alias="CASEPAL_ENV")
    receipt_key: SecretStr = Field(default=SecretStr(""), validation_alias="CASEPAL_RECEIPT_KEY")
    spacy_model: str = "de_core_news_lg"
    # azure | replay | none. Deployed environments must use "azure" (ADR-0003).
    azure_mode: str = "replay"
    azure_endpoint: str = ""
    azure_recording: Path = (
        Path(__file__).resolve().parents[2] / "recordings" / "azure_pii_corpus.json"
    )
    vault_url: str = "http://vault:8000"
    vault_token: SecretStr = SecretStr("")
    vault_scope: str = ""  # Azure: e.g. api://casepal-vault/.default (managed identity)
    token_api: SecretStr = SecretStr("")
    # Callers (ADR-0023): static token locally, the api's managed identity in Azure.
    service_auth: str = Field(default="static", validation_alias="CASEPAL_SERVICE_AUTH")
    entra_tenant_id: str = Field(default="", validation_alias="CASEPAL_ENTRA_TENANT_ID")
    audience: str = ""  # CASEPAL_PSEUDO_AUDIENCE, e.g. api://casepal-pseudonymizer
    callers: str = ""  # CASEPAL_PSEUDO_CALLERS: "api=<object id>"
    managed_identity_client_id: str = Field(
        default="", validation_alias="CASEPAL_MANAGED_IDENTITY_CLIENT_ID"
    )


def build_detectors(settings: PseudoSettings) -> list[Detector]:
    from casepal_pseudo.detectors.azure_language import AzureLanguageDetector, AzureReplayDetector
    from casepal_pseudo.detectors.presidio_de import PresidioDetector

    if settings.env.is_deployed and settings.azure_mode != "azure":
        raise ValueError("Azure AI Language PII is required in deployed environments")
    detectors: list[Detector] = [PresidioDetector(settings.spacy_model)]
    if settings.azure_mode == "azure":
        detectors.append(AzureLanguageDetector(settings.azure_endpoint))
    elif settings.azure_mode == "replay":
        detectors.append(AzureReplayDetector(settings.azure_recording))
    elif settings.azure_mode != "none":
        raise ValueError("azure_mode must be azure, replay or none")
    return detectors


def build_pseudonymiser(settings: PseudoSettings, vault: VaultPort) -> Pseudonymiser:
    return Pseudonymiser(
        detectors=build_detectors(settings),
        vault=vault,
        receipts=ReceiptKey(bytes.fromhex(settings.receipt_key.get_secret_value())),
        keep=load_keep_policy(),
        generalisation=load_generalisation(),
    )


class PseudonymiseIn(BaseModel):
    text: str = Field(max_length=200_000)


def create_app(pseudonymiser: Pseudonymiser, settings: PseudoSettings) -> FastAPI:
    configure_logging()
    app = FastAPI(title="casepal-pseudonymizer", docs_url=None, redoc_url=None, openapi_url=None)
    resolver = build_callers(
        settings.service_auth,
        static_tokens={"api": settings.token_api.get_secret_value()},
        tenant_id=settings.entra_tenant_id,
        audience=settings.audience,
        callers=settings.callers,
        deployed=settings.env.is_deployed,
    )

    def caller(authorization: Annotated[str, Header()] = "") -> None:
        try:
            if resolver.caller(authorization.removeprefix("Bearer ").strip()) != "api":
                raise CallerUnknown
        except CallerUnknown:
            raise HTTPException(status_code=401) from None

    @app.get("/healthz")
    def healthz() -> dict[str, object]:
        return {"status": "ok", "detectors": pseudonymiser.detector_names}

    @app.post("/v1/cases/{case_id}/pseudonymise", dependencies=[Depends(caller)])
    def pseudonymise(case_id: str, body: PseudonymiseIn) -> dict[str, object]:
        outcome = pseudonymiser.pseudonymise(case_id, body.text)
        if isinstance(outcome, Accepted):
            return {
                "status": "accepted",
                "text": outcome.text,
                "scope": outcome.scope,
                "receipt": outcome.receipt,
                "tokens": list(outcome.tokens),
                "generalisations": list(outcome.generalisations),
                "redactions": [list(r) for r in outcome.redactions],
            }
        return {
            "status": "fail_closed",
            "reason": outcome.reason,
            "detector": outcome.detector,
            "findings": [
                {
                    "entity_type": f.entity_type,
                    "start": f.start,
                    "end": f.end,
                    "detector": f.detector,
                }
                for f in outcome.findings
            ],
        }

    return app


def app() -> FastAPI:  # uvicorn --factory casepal_pseudo.app:app
    from casepal_vault.client import VaultHttpClient

    settings = PseudoSettings()
    vault = VaultHttpClient(
        settings.vault_url,
        token_source(
            settings.vault_token.get_secret_value(),
            scope=settings.vault_scope,
            client_id=settings.managed_identity_client_id,
        ),
    )
    return create_app(build_pseudonymiser(settings, vault), settings)
