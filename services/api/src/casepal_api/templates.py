"""Case-type templates from config/templates/*.yaml (config, not code)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


def _templates_dir() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "config" / "templates").is_dir():
            return parent / "config" / "templates"
    return Path("/app/config/templates")


@dataclass(frozen=True)
class CaseTemplate:
    id: str
    version: int
    area_of_law: str
    title: dict[str, str]
    raw: dict[str, Any]


class TemplateRegistry:
    def __init__(self, directory: Path | None = None) -> None:
        self._templates: dict[str, CaseTemplate] = {}
        for path in sorted((directory or _templates_dir()).glob("*.yaml")):
            data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
            template = CaseTemplate(
                id=str(data["id"]),
                version=int(data["version"]),
                area_of_law=str(data["area_of_law"]),
                title=dict(data["title"]),
                raw=data,
            )
            self._templates[template.id] = template

    def get(self, template_id: str) -> CaseTemplate | None:
        return self._templates.get(template_id)

    def ids(self) -> list[str]:
        return sorted(self._templates)
