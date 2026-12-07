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


def save_report(client: Any, headers: Mapping[str, str], out: Path) -> list[Path]:
    """The newest ready report of the lawyer's cases, as files in ``out``; empty if none."""

    def get(path: str, **params: str) -> Any:
        response = client.get(path, params=params, headers=dict(headers))
        response.raise_for_status()
        return response

    for case in get("/staff/cases").json()["cases"]:  # newest first
        reports = get(f"/staff/cases/{case['id']}/reports").json()["reports"]
        ready = next((r for r in reports if r["status"] == "ready"), None)
        if ready is None:
            continue
        out.mkdir(parents=True, exist_ok=True)
        saved = []
        for fmt, view, name in EXPORTS:
            data = get(
                f"/staff/cases/{case['id']}/reports/{ready['id']}/export.{fmt}", view=view
            ).content
            path = out / name
            path.write_bytes(data)
            saved.append(path)
        return saved
    return []
