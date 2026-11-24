"""API settings (prefix CASEPAL_). Extends the shared settings."""

from __future__ import annotations

from pydantic import Field, SecretStr, model_validator

from casepal_core.settings import Settings


class ApiSettings(Settings):
    app_database_url: str = "sqlite+pysqlite:///:memory:"
    vault_url: str = "http://vault:8000"
    vault_token: SecretStr = SecretStr("")  # local; Azure: managed identity for vault_scope
    vault_scope: str = ""  # e.g. api://casepal-vault/.default
    pseudonymizer_url: str = "http://pseudonymizer:8000"
    pseudonymizer_token: SecretStr = SecretStr("")
    pseudonymizer_scope: str = ""  # e.g. api://casepal-pseudonymizer/.default

    # Client links (brief §5)
    intake_base_url: str = "http://localhost:3000"
    link_ttl_days: int = Field(default=7, ge=1, le=60)
    # Secrets for OTP hashing; generated per process when empty (local/ci only).
    otp_key: SecretStr = SecretStr("")
    otp_ttl_minutes: int = 10
    otp_max_attempts: int = 5  # per code
    otp_max_sends: int = 3  # per invitation and window
    otp_send_window_minutes: int = 15
    invitation_max_failures: int = 10  # wrong codes in total → lock
    invitation_lock_minutes: int = 30
    session_idle_minutes: int = 15
    session_absolute_minutes: int = 60
    cookie_secure: bool = True

    # Documents (M5)
    # Local: Azurite connection string; deployed: account URL + managed identity.
    blob_connection_string: SecretStr = SecretStr("")
    blob_account_url: str = ""
    scanner: str = Field(default="stub", pattern=r"^(stub|clamav|defender)$")
    clamav_host: str = "clamav"
    ocr: str = Field(default="tesseract", pattern=r"^(tesseract|azure_di|none)$")
    document_intelligence_endpoint: str = ""  # Azure AI Document Intelligence (ocr=azure_di)
    jobs: str = Field(default="inprocess", pattern=r"^(inprocess|immediate|procrastinate)$")

    # Staff auth (ADR-0022). entra: Microsoft Entra ID access tokens (required when deployed);
    # dev: HS256 dev tokens for local/CI (python -m casepal_api.devtoken).
    staff_auth: str = Field(default="dev", pattern=r"^(dev|entra)$")
    dev_auth_key: SecretStr = SecretStr("")
    entra_tenant_id: str = ""
    entra_api_audience: str = ""  # comma-separated: "api://casepal,<client id>"
    entra_require_mfa: bool = False  # MFA is enforced by Conditional Access; claim check optional

    # Retention (brief §5, §8; ADR-0016)
    retention_days: int = Field(default=183, ge=0, le=3650)  # after closing: ~6 months
    stale_case_days: int = Field(default=180, ge=7, le=3650)  # never submitted, no activity
    # Export packages for the DMS (ADR-0022)
    export_ttl_days: int = Field(default=14, ge=1, le=90)

    # Notifications. local: SMTP to Mailpit (both channels); deployed: Azure Communication
    # Services (M9).
    notifier: str = Field(default="smtp", pattern=r"^(smtp|outbox|acs)$")
    acs_endpoint: str = ""  # Azure Communication Services (notifier=acs)
    acs_email_sender: str = ""  # e.g. DoNotReply@<verified domain>
    acs_sms_sender: str = ""  # e.g. +49… or an alphanumeric sender id
    outbox_dir: str = ".data/outbox"
    smtp_host: str = "mailpit"
    smtp_port: int = 1025
    notify_from: str = "casepal@localhost"

    @model_validator(mode="after")
    def _check_api_invariants(self) -> ApiSettings:
        if self.env.is_deployed:
            if self.dev_auth_key.get_secret_value() or self.staff_auth != "entra":
                raise ValueError("deployed environments must use Entra ID staff auth")
            if not (self.entra_tenant_id and self.entra_api_audience):
                raise ValueError("Entra tenant and API audience are required when deployed")
            if not self.cookie_secure:
                raise ValueError("cookies must be Secure when deployed")
            if self.scanner != "defender":
                raise ValueError("Defender for Storage scanning is required when deployed")
            if self.notifier != "acs" or not (self.acs_endpoint and self.acs_email_sender):
                raise ValueError("Azure Communication Services is required when deployed")
            if self.ocr == "azure_di" and not self.document_intelligence_endpoint:
                raise ValueError("Document Intelligence endpoint missing")
            if not self.blob_account_url or self.blob_connection_string.get_secret_value():
                raise ValueError("blob storage via account URL and managed identity when deployed")
            if not (self.vault_scope and self.pseudonymizer_scope):
                raise ValueError("service calls use managed identities when deployed")
            if self.vault_token.get_secret_value() or self.pseudonymizer_token.get_secret_value():
                raise ValueError("static service tokens are not allowed when deployed")
            if not self.database_entra_auth:
                raise ValueError("Postgres uses Entra authentication when deployed")
            if len(self.otp_key.get_secret_value()) < 64:
                raise ValueError("otp_key must be set (32 bytes hex) when deployed")
        return self

    def otp_key_bytes(self) -> bytes:
        raw = self.otp_key.get_secret_value()
        if raw:
            return bytes.fromhex(raw)
        import secrets

        return secrets.token_bytes(32)
