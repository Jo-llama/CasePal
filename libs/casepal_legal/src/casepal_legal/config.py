"""Loads ``config/legal/sources.yaml``."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

GII_URL = "https://www.gesetze-im-internet.de"
NEURIS_URL = "https://testphase.rechtsinformationen.bund.de/v1"
OLDP_URL = "https://de.openlegaldata.io/api"
DATE_FROM = date(2010, 1, 1)


@dataclass(frozen=True, slots=True)
class GiiLaw:
    slug: str
    area: str = "arbeitsrecht"
    sections: tuple[str, ...] = ()  # ranges like "611-630h"; empty = whole law


@dataclass(frozen=True, slots=True)
class GiiConfig:
    base_url: str = GII_URL
    requests_per_minute: float = 30
    laws: tuple[GiiLaw, ...] = ()


@dataclass(frozen=True, slots=True)
class NeurisConfig:
    base_url: str = NEURIS_URL
    requests_per_minute: float = 120
    date_from: date = DATE_FROM
    rescan_days: int = 180
    max_documents: int = 3000
    queries: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class OldpConfig:
    base_url: str = OLDP_URL
    requests_per_minute: float = 60
    jurisdiction: str = "Arbeitsgerichtsbarkeit"
    exclude_levels: tuple[str, ...] = ("Bundesgericht",)
    skip_source_hosts: tuple[str, ...] = ()
    date_from: date = DATE_FROM
    max_documents: int = 1000
    attribution: str = ""


@dataclass(frozen=True, slots=True)
class SourcesConfig:
    gii: GiiConfig = field(default_factory=GiiConfig)
    neuris: NeurisConfig = field(default_factory=NeurisConfig)
    oldp: OldpConfig = field(default_factory=OldpConfig)
    eurlex_enabled: bool = False


def _date(value: Any, default: date) -> date:
    if value is None:
        return default
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def load_sources(path: Path) -> SourcesConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    gii = raw.get("gii") or {}
    neuris = raw.get("neuris") or {}
    oldp = raw.get("oldp") or {}
    return SourcesConfig(
        gii=GiiConfig(
            base_url=gii.get("base_url", GII_URL),
            requests_per_minute=float(gii.get("requests_per_minute", 30)),
            laws=tuple(
                GiiLaw(
                    slug=str(law["slug"]),
                    area=str(law.get("area", "arbeitsrecht")),
                    sections=tuple(str(s) for s in law.get("sections") or ()),
                )
                for law in gii.get("laws") or ()
            ),
        ),
        neuris=NeurisConfig(
            base_url=neuris.get("base_url", NEURIS_URL),
            requests_per_minute=float(neuris.get("requests_per_minute", 120)),
            date_from=_date(neuris.get("date_from"), DATE_FROM),
            rescan_days=int(neuris.get("rescan_days", 180)),
            max_documents=int(neuris.get("max_documents", 3000)),
            queries=tuple(
                {str(k): str(v) for k, v in q.items()} for q in neuris.get("queries") or ()
            ),
        ),
        oldp=OldpConfig(
            base_url=oldp.get("base_url", OLDP_URL),
            requests_per_minute=float(oldp.get("requests_per_minute", 60)),
            jurisdiction=str(oldp.get("jurisdiction", "Arbeitsgerichtsbarkeit")),
            exclude_levels=tuple(oldp.get("exclude_levels") or ()),
            skip_source_hosts=tuple(oldp.get("skip_source_hosts") or ()),
            date_from=_date(oldp.get("date_from"), DATE_FROM),
            max_documents=int(oldp.get("max_documents", 1000)),
            attribution=" ".join(str(oldp.get("attribution", "")).split()),
        ),
        eurlex_enabled=bool((raw.get("eurlex") or {}).get("enabled", False)),
    )
