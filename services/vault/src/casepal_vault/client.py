"""HTTP client for the vault, used by the pseudonymiser (match / resolve only)."""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from casepal_core.pii import DictMatch, EntityType, RoleLabel
from casepal_vault.policy import Principal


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
        aliases: Sequence[str] = (),
    ) -> str:
        data = self._post(
            f"/v1/cases/{case_id}/entries",
            {
                "entity_type": entity_type.value,
                "value": value,
                "role": role.value if role else None,
                "aliases": list(aliases),
            },
        )
        return str(data["token"])

    def store_raw_message(self, case_id: str, message_id: str, text: str) -> None:
        self._post(f"/v1/cases/{case_id}/raw-messages", {"message_id": message_id, "text": text})

    def reveal_contact(self, case_id: str, token: str, *, purpose: str) -> str:
        data = self._post(
            f"/v1/cases/{case_id}/contacts/reveal", {"token": token, "purpose": purpose}
        )
        return str(data["value"])

    def save_draft(self, case_id: str, invitation_id: str, text: str) -> None:
        self._send("PUT", f"/v1/cases/{case_id}/drafts/{invitation_id}", {"text": text})

    def load_draft(self, case_id: str, invitation_id: str, principal: Principal) -> str | None:
        data = self._post(
            f"/v1/cases/{case_id}/drafts/{invitation_id}/read",
            {"principal": {"kind": principal.kind.value, "subject_id": principal.subject_id}},
        )
        text = data.get("text")
        return None if text is None else str(text)

    def delete_draft(self, case_id: str, invitation_id: str) -> None:
        self._send("DELETE", f"/v1/cases/{case_id}/drafts/{invitation_id}", None)

    def _send(self, method: str, path: str, payload: dict[str, object] | None) -> None:
        try:
            response = self._http.request(method, path, json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise VaultUnavailable(type(exc).__name__) from None
