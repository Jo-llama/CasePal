"""Container images: what the code writes at run time must be writable by the image's user."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _env(dockerfile: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in dockerfile.read_text().splitlines():
        if line.startswith("ENV "):
            values.update(re.findall(r"(\w+)=(\S+)", line))
    return values


def test_the_ingesting_worker_caches_in_its_home_directory() -> None:
    # /app is copied in as root and the worker runs as casepal, so the default cache
    # (/app/.data/legal-cache) cannot be created there.
    dockerfile = ROOT / "services" / "worker" / "Dockerfile"
    text = dockerfile.read_text()
    assert "legal" in text.split("--queues=", 1)[1]
    assert "USER casepal" in text
    assert _env(dockerfile).get("CASEPAL_LEGAL_CACHE_DIR", "").startswith("/home/casepal/")
