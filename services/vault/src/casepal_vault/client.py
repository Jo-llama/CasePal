"""HTTP client for the vault, used by the pseudonymiser (match / resolve only)."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from casepal_core.pii import DictMatch, EntityType, RoleLabel
from casepal_core.service_auth import BearerAuth, TokenSource, static_token
from casepal_vault.policy import Principal
from casepal_vault.store import RevealDenied


def _principal(principal: Principal) -> dict[str, object]:
    data: dict[str, object] = {"kind": principal.kind.value, "subject_id": principal.subject_id}
    if principal.proof:
        data["proof"] = principal.proof
    return data


class VaultUnavailable(RuntimeError):
    pass


class VaultHttpClient:
    def __init__(self, base_url: str, token: str | TokenSource, *, timeout: float = 5.0) -> None:
        source = token if callable(token) else static_token(token)
        self._http = httpx.Client(base_url=base_url, auth=BearerAuth(source), timeout=timeout)

    def __repr__(self) -> str:
        return "VaultHttpClient(***)"

    def _post(self, path: str, payload: dict[str, object]) -> dict[str, object]:
        try:
            response = self._http.post(path, json=payload)
        except httpx.HTTPError as exc:
            raise VaultUnavailable(type(exc).__name__) from None
        if response.status_code == 403:
            raise RevealDenied("forbidden")  # the vault refused (and audited) the request
        if response.status_code >= 400:
            raise VaultUnavailable(f"http_{response.status_code}")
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


@dataclass(frozen=True, slots=True)
class TokenRef:
    token: str
    entity_type: str
    role_label: str | None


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

    def tokens(self, case_id: str) -> list[TokenRef]:
        try:
            response = self._http.get(f"/v1/cases/{case_id}/tokens")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise VaultUnavailable(type(exc).__name__) from None
        return [
            TokenRef(str(t["token"]), str(t["entity_type"]), t.get("role_label"))
            for t in response.json()["tokens"]
        ]

    def reveal(self, case_id: str, tokens: Sequence[str], principal: Principal) -> dict[str, str]:
        data = self._post(
            f"/v1/cases/{case_id}/reveal",
            {
                "tokens": list(tokens),
                "principal": _principal(principal),
            },
        )
        values = data["values"]
        assert isinstance(values, dict)  # noqa: S101
        return {str(k): str(v) for k, v in values.items()}

    def read_raw_message(self, case_id: str, message_id: str, principal: Principal) -> str | None:
        data = self._post(
            f"/v1/cases/{case_id}/raw-messages/read",
            {
                "message_id": message_id,
                "principal": _principal(principal),
            },
        )
        text = data.get("text")
        return None if text is None else str(text)

    def wrap_document_key(self, case_id: str, document_id: str, key: bytes) -> bytes:
        data = self._post(
            f"/v1/cases/{case_id}/documents/{document_id}/key/wrap",
            {"key_b64": base64.b64encode(key).decode()},
        )
        return base64.b64decode(str(data["wrapped_b64"]))

    def unwrap_document_key(
        self, case_id: str, document_id: str, wrapped: bytes, principal: Principal
    ) -> bytes:
        data = self._post(
            f"/v1/cases/{case_id}/documents/{document_id}/key/unwrap",
            {
                "wrapped_b64": base64.b64encode(wrapped).decode(),
                "principal": _principal(principal),
            },
        )
        return base64.b64decode(str(data["key_b64"]))

    def bind_owner(self, case_id: str, principal: Principal) -> str:
        return str(
            self._post(f"/v1/cases/{case_id}/owner", {"principal": _principal(principal)})["owner"]
        )

    def wrap_export_key(self, case_id: str, export_id: str, key: bytes) -> bytes:
        data = self._post(
            f"/v1/cases/{case_id}/exports/{export_id}/key/wrap",
            {"key_b64": base64.b64encode(key).decode()},
        )
        return base64.b64decode(str(data["wrapped_b64"]))

    def unwrap_export_key(
        self, case_id: str, export_id: str, wrapped: bytes, principal: Principal
    ) -> bytes:
        data = self._post(
            f"/v1/cases/{case_id}/exports/{export_id}/key/unwrap",
            {"wrapped_b64": base64.b64encode(wrapped).decode(), "principal": _principal(principal)},
        )
        return base64.b64decode(str(data["key_b64"]))

    def audit_events(
        self, case_id: str | None = None, after_seq: int = 0, limit: int = 200
    ) -> list[dict[str, object]]:
        params: dict[str, str | int] = {"after_seq": after_seq, "limit": limit}
        if case_id:
            params["case_id"] = case_id
        try:
            response = self._http.get("/v1/audit", params=params)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise VaultUnavailable(type(exc).__name__) from None
        return list(response.json()["events"])

    def audit_verify(self) -> dict[str, object]:
        try:
            response = self._http.get("/v1/audit/verify")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise VaultUnavailable(type(exc).__name__) from None
        return dict(response.json())

    def shred_case(self, case_id: str, *, actor: str) -> None:
        try:
            response = self._http.delete(f"/v1/cases/{case_id}")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise VaultUnavailable(type(exc).__name__) from None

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
