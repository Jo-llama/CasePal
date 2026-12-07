"""Create the demo case through the staff API, as a lawyer would in the staff panel."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .documents import CLIENT, CLIENT_EMAIL, EMPLOYER
from .timeline import Timeline


@dataclass(frozen=True)
class Seeded:
    case_id: str
    reference: str
    link: str


def seed(
    client: Any, headers: Mapping[str, str], t: Timeline, reference: str | None = None
) -> Seeded:
    """``client`` is an ``httpx.Client`` on the API, or FastAPI's ``TestClient`` in tests."""

    def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
        response = client.post(path, json=body, headers=dict(headers))
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result

    reference = reference or f"AR/{t.today:%Y}/D{t.today:%m%d}"  # a file number, never a name
    case_id: str = post("/staff/cases", {"reference": reference, "template_id": "kuendigung"})["id"]

    def participant(
        entity_type: str, role: str, value: str, aliases: list[str] | None = None
    ) -> str:
        body = {"entity_type": entity_type, "role": role, "value": value, "aliases": aliases or []}
        token: str = post(f"/staff/cases/{case_id}/participants", body)["token"]
        return token

    person = participant("PERSON", "MANDANT", CLIENT)
    email = participant("EMAIL", "MANDANT", CLIENT_EMAIL)
    participant("ORGANISATION", "ARBEITGEBER", EMPLOYER, ["Kranich Logistik"])
    invitation = post(
        f"/staff/cases/{case_id}/invitations",
        {"recipient": person, "channel": "email", "destination": email, "ttl_days": 14},
    )
    return Seeded(case_id=case_id, reference=reference, link=invitation["link"])
