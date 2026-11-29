from __future__ import annotations

import secrets
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, inspect

from casepal_vault.app import VaultSettings, create_app
from casepal_vault.models import Base
from casepal_vault.store import VaultStore

SERVICE = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(vault_store: VaultStore) -> TestClient:
    settings = VaultSettings(
        _env_file=None,  # type: ignore[call-arg]
        token_pseudonymizer=SecretStr("tok-pseudo"),
        token_api=SecretStr("tok-api"),
    )
    return TestClient(create_app(vault_store, settings))


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_requires_caller_token(client: TestClient) -> None:
    assert client.post("/v1/cases/c1/match", json={"text": "x"}).status_code == 401
    assert (
        client.post("/v1/cases/c1/match", json={"text": "x"}, headers=_auth("nope")).status_code
        == 401
    )


def test_pseudonymizer_cannot_reveal_or_register(client: TestClient) -> None:
    body = {"tokens": ["[PERSON_1]"], "principal": {"kind": "handling_lawyer", "subject_id": "l1"}}
    assert (
        client.post("/v1/cases/c1/reveal", json=body, headers=_auth("tok-pseudo")).status_code
        == 403
    )
    entry = {"entity_type": "PERSON", "value": "Detlef Ommerborn"}
    assert (
        client.post("/v1/cases/c1/entries", json=entry, headers=_auth("tok-pseudo")).status_code
        == 403
    )


def test_api_match_returns_tokens_never_values(client: TestClient) -> None:
    """The api may match (ADR-0021: drop public sources that name the case). A match carries the
    span and the pseudonym token only — strictly less than ``reveal``, which the api already has."""
    entry = {"entity_type": "PERSON", "value": "Detlef Ommerborn", "role": "VORGESETZTER"}
    client.post("/v1/cases/c1/entries", json=entry, headers=_auth("tok-api")).raise_for_status()
    r = client.post(
        "/v1/cases/c1/match", json={"text": "Herr Detlef Ommerborn"}, headers=_auth("tok-api")
    )
    assert r.status_code == 200
    assert "Ommerborn" not in r.text
    assert "[VORGESETZTER_1]" in r.text
    reveal = client.post(
        "/v1/cases/c1/reveal",
        json={"tokens": ["[VORGESETZTER_1]"], "principal": {"kind": "handling_lawyer", "id": "x"}},
        headers=_auth("tok-pseudo"),
    )
    assert reveal.status_code == 403  # the pseudonymiser still cannot reveal


def test_register_match_reveal_roundtrip(client: TestClient) -> None:
    entry = {"entity_type": "PERSON", "value": "Detlef Ommerborn", "role": "VORGESETZTER"}
    token = client.post("/v1/cases/c1/entries", json=entry, headers=_auth("tok-api")).json()[
        "token"
    ]
    assert token == "[VORGESETZTER_1]"
    hits = client.post(
        "/v1/cases/c1/match", json={"text": "Herr Ommerborn"}, headers=_auth("tok-pseudo")
    ).json()["matches"]
    assert hits == [{"start": 5, "end": 14, "token": token}]
    denied = {"tokens": [token], "principal": {"kind": "handling_lawyer", "subject_id": "l1"}}
    assert (
        client.post("/v1/cases/c1/reveal", json=denied, headers=_auth("tok-api")).status_code == 403
    )
    listed = client.get("/v1/cases/c1/tokens", headers=_auth("tok-api")).json()["tokens"]
    assert listed[0]["token"] == token
    assert "value" not in listed[0]


def test_alembic_matches_models(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'vault.db'}"
    config = Config(str(SERVICE / "alembic.ini"))
    config.attributes["url"] = url
    command.upgrade(config, "head")
    inspector = inspect(create_engine(url))
    migrated = {
        t: {c["name"] for c in inspector.get_columns(t)} for t in inspector.get_table_names()
    }
    migrated.pop("alembic_version")
    expected = {t.name: {c.name for c in t.columns} for t in Base.metadata.sorted_tables}
    assert migrated == expected


def test_local_kek_never_default() -> None:
    settings = VaultSettings(
        _env_file=None, local_kek=SecretStr(""), blind_master_key=SecretStr(secrets.token_hex(32))
    )  # type: ignore[call-arg]
    from casepal_vault.app import build_store

    with pytest.raises(ValueError):  # noqa: PT011 - empty hex key
        build_store(settings)
