"""Staff overview of a case's documents: checklist, names, what was read from each."""

import json

from fastapi.testclient import TestClient

from casepal_api.auth import StaffRole
from casepal_llm.testing import MockStep, ScriptedBackend, WireToolCall

from .conftest import Auth, Invite
from .test_documents import LAWYER, LETTER, _check, _upload, make_pdf


def _record_from_document(client: TestClient, mock_backend: ScriptedBackend, doc_id: str) -> None:
    call = WireToolCall(
        "c1",
        "record_fact",
        json.dumps(
            {
                "key": "unterzeichner",
                "value": "[VORGESETZTER_1], Niederlassungsleitung",
                "certainty": "sicher",
            }
        ),
    )
    mock_backend._queue.extend(
        [MockStep(tool_calls=(call,)), MockStep(text=""), MockStep(text="Danke.")]
    )
    _check(client, doc_id)


def test_the_document_overview_shows_the_checklist_and_what_each_document_says(
    client: TestClient, session: Invite, auth: Auth, mock_backend: ScriptedBackend
) -> None:
    # The lawyer sees at a glance which requested documents are there and which are missing,
    # and for each document what it is, where it is filed and what was read from it.
    letter = _upload(client, LETTER, key=None).json()
    _record_from_document(client, mock_backend, letter["id"])
    _upload(client, make_pdf(["Rezept: Mehl, Zucker, Eier."]), key=None)

    overview = client.get(
        f"/staff/cases/{session.case_id}/documents", headers=auth("lawyer-1", LAWYER)
    ).json()
    checklist = {c["key"]: c for c in overview["checklist"]}
    assert list(checklist) == [
        "kuendigungsschreiben",
        "arbeitsvertrag",
        "abmahnungen",
        "gehaltsabrechnungen",
        "schriftverkehr",
    ]
    assert checklist["kuendigungsschreiben"]["documents"] == [letter["id"]]
    assert checklist["kuendigungsschreiben"]["label"].startswith("Kündigungsschreiben")
    assert checklist["arbeitsvertrag"]["documents"] == []

    first, unfiled = overview["documents"]
    assert first["checklist_label"].startswith("Kündigungsschreiben")
    assert first["received_at"]
    assert first["facts"] == [
        {
            "label": first["facts"][0]["label"],
            "value": "[VORGESETZTER_1], Niederlassungsleitung",
            "certainty": "sicher",
            "page": 1,
        }
    ]
    assert (unfiled["checklist_label"], unfiled["facts"]) == (None, [])


def test_the_document_overview_names_people_only_for_the_handling_lawyer(
    client: TestClient, session: Invite, auth: Auth, mock_backend: ScriptedBackend,
) -> None:  # fmt: skip
    letter = _upload(client, LETTER).json()
    _record_from_document(client, mock_backend, letter["id"])
    lawyer = auth("lawyer-1", LAWYER)
    client.post(
        f"/staff/cases/{session.case_id}/assignments",
        json={"oid": "assistant-1", "role": "assistant"},
        headers=lawyer,
    )
    assistant = auth("assistant-1", StaffRole.ASSISTANT)
    url = f"/staff/cases/{session.case_id}/documents"

    pseudo = client.get(url, headers=assistant)
    assert "[VORGESETZTER_1]" in pseudo.text
    assert "Ommerborn" not in pseudo.text
    assert client.get(url, params={"view": "real"}, headers=assistant).status_code == 404
    real = client.get(url, params={"view": "real"}, headers=lawyer).json()
    assert real["documents"][0]["facts"][0]["value"] == "Detlef Ommerborn, Niederlassungsleitung"
