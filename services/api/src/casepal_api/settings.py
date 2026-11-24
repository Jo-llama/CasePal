"""API settings (prefix CASEPAL_). Extends the shared settings."""

from __future__ import annotations

from pydantic import Field, SecretStr, model_validator

from casepal_core.settings import Settings


class ApiSettings(Settings):
    app_database_url: str = "sqlite+pysqlite:///:memory:"
    vault_url: str = "http://vault:8000"
    vault_token: SecretStr = SecretStr("")
    pseudonymizer_url: str = "http://pseudonymizer:8000"
    pseudonymizer_token: SecretStr = SecretStr("")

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
    scanner: str = Field(default="stub", pattern=r"^(stub|clamav)$")
    clamav_host: str = "clamav"
    ocr: str = Field(default="tesseract", pattern=r"^(tesseract|none)$")
    jobs: str = Field(default="inprocess", pattern=r"^(inprocess|immediate|procrastinate)$")

    # Staff auth. Local/CI only: HS256 dev tokens (python -m casepal_api.devtoken).
    dev_auth_key: SecretStr = SecretStr("")

    # Notifications. local: SMTP to Mailpit (both channels); deployed: Azure Communication
    # Services (M9).
    notifier: str = Field(default="smtp", pattern=r"^(smtp|outbox)$")  # local/ci only
    outbox_dir: str = ".data/outbox"
    smtp_host: str = "mailpit"
    smtp_port: int = 1025
    notify_from: str = "casepal@localhost"

    @model_validator(mode="after")
    def _check_api_invariants(self) -> ApiSettings:
        if self.env.is_deployed:
            if self.dev_auth_key.get_secret_value():
                raise ValueError("dev auth is not allowed in deployed environments")
            if not self.cookie_secure:
                raise ValueError("cookies must be Secure when deployed")
            if self.scanner == "stub":
                raise ValueError("a real malware scanner is required when deployed")
            if len(self.otp_key.get_secret_value()) < 64:
                raise ValueError("otp_key must be set (32 bytes hex) when deployed")
        return self

    def otp_key_bytes(self) -> bytes:
        raw = self.otp_key.get_secret_value()
        if raw:
            return bytes.fromhex(raw)
        import secrets

        return secrets.token_bytes(32)
