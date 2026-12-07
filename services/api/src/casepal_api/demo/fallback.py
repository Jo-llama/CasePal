"""Keep a finished report from the rehearsal, to show if the live run is slow on the day."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

# (format, view, file name): the lawyer's view with real names, and what the model saw.
EXPORTS = (
    ("pdf", "real", "bericht.pdf"),
    ("docx", "real", "bericht.docx"),
    ("pdf", "pseudonymised", "bericht-pseudonymisiert.pdf"),
)


SCRIPTED_MODEL = "mock-script"  # the offline mode's model (report meta)


def save_report(client: Any, headers: Mapping[str, str], out: Path) -> list[Path]:
    """The newest ready report of the lawyer's cases, as files in ``out``; empty if none.

    A report from the real model is preferred: trying the offline mode after the rehearsal makes
    a scripted report the newest, and that one is no stand-in for the live run. A scripted report
    is kept only when there is no other."""

    def get(path: str, **params: str) -> Any:
        response = client.get(path, params=params, headers=dict(headers))
        response.raise_for_status()
        return response

    scripted: tuple[str, str] | None = None
    chosen: tuple[str, str] | None = None
    for case in get("/staff/cases").json()["cases"]:  # newest first
        reports = get(f"/staff/cases/{case['id']}/reports").json()["reports"]
        ready = next((r for r in reports if r["status"] == "ready"), None)
        if ready is None:
            continue
        report = get(f"/staff/cases/{case['id']}/reports/{ready['id']}").json()["report"]
        if report.get("meta", {}).get("model") != SCRIPTED_MODEL:
            chosen = (case["id"], ready["id"])
            break
        scripted = scripted or (case["id"], ready["id"])
    chosen = chosen or scripted
    if chosen is None:
        return []
    case_id, report_id = chosen
    out.mkdir(parents=True, exist_ok=True)
    saved = []
    for fmt, view, name in EXPORTS:
        data = get(f"/staff/cases/{case_id}/reports/{report_id}/export.{fmt}", view=view).content
        path = out / name
        path.write_bytes(data)
        saved.append(path)
    return saved
