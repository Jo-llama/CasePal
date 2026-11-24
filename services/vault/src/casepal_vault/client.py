"""HTTP client for the vault, used by the pseudonymiser (match / resolve only)."""

from __future__ import annotations

import httpx

from casepal_core.pii import DictMatch, EntityType, RoleLabel


class VaultUnavailable(RuntimeError):
    pass


class VaultHttpClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 5.0) -> None:
        self._http = httpx.Client(
            base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout
        )

    def __repr__(self) -> str:
        return "VaultHttpClient(***)"

    def _post(self, path: str, payload: dict[str, object]) -> dict[str, object]:
        try:
            response = self._http.post(path, json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise VaultUnavailable(type(exc).__name__) from None
        data: dict[str, object] = response.json()
        return data

    def match(self, case_id: str, text: str) -> list[DictMatch]:
        data = self._post(f"/v1/cases/{case_id}/match", {"text": text})
        raw = data["matches"]
        assert isinstance(raw, list)  # noqa: S101
        return [DictMatch(int(m["start"]), int(m["end"]), str(m["token"])) for m in raw]

    def resolve_or_create(self, case_id: str, entity_type: EntityType, surface: str) -> str:
        data = self._post(
            f"/v1/cases/{case_id}/resolve", {"entity_type": entity_type.value, "surface": surface}
        )
        return str(data["token"])


class VaultApiClient(VaultHttpClient):
    """Vault client for the api service (register, raw messages, reveal)."""

    def register(
        self,
        case_id: str,
        entity_type: EntityType,
        value: str,
        role: RoleLabel | None = None,
        *,
        aliases: list[str] | None = None,
    ) -> str:
        data = self._post(
            f"/v1/cases/{case_id}/entries",
            {
                "entity_type": entity_type.value,
                "value": value,
                "role": role.value if role else None,
                "aliases": aliases or [],
            },
        )
        return str(data["token"])

    def store_raw_message(self, case_id: str, message_id: str, text: str) -> None:
        self._post(f"/v1/cases/{case_id}/raw-messages", {"message_id": message_id, "text": text})
