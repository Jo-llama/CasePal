"""Export packages for the firm's DMS / case management system (ADR-0016, ADR-0022).

CasePal is not the system of record. The handling lawyer *releases* a report for export:
* at release, the report is rendered with real values (vault reveal with the lawyer's verified
  token) as a ZIP with ``report.json``, ``report.pdf``, ``report.docx`` and ``manifest.json``;
* the ZIP is encrypted (AES-256-GCM, fresh key) in the ``exports`` container; the key is wrapped
  by the vault under the case key with the purpose "export";
* the DMS integration (Entra app-only token, role ``Export.Read``) lists and fetches released
  packages; opening the key is verified and audited by the vault; after ``ack`` (stored in the
  DMS) or ``export_ttl_days`` the package is deleted.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import uuid
import zipfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from casepal_api.analysis.render import reidentified, to_docx, to_pdf, tokens_in
from casepal_api.db import Case, CaseExport, Report
from casepal_api.retention import EXPORTS, export_blob_name
from casepal_docs import crypto
from casepal_docs.blobstore import BlobNotFound, BlobStore
from casepal_vault.policy import Principal


class ExportVault(Protocol):
    def reveal(
        self, case_id: str, tokens: Sequence[str], principal: Principal
    ) -> dict[str, str]: ...

    def wrap_export_key(self, case_id: str, export_id: str, key: bytes) -> bytes: ...

    def unwrap_export_key(
        self, case_id: str, export_id: str, wrapped: bytes, principal: Principal
    ) -> bytes: ...


class ExportError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _aad(case_id: str, export_id: str) -> str:
    return f"{case_id}|export|{export_id}"


def build_package(content: Mapping[str, Any], case_reference: str, report_id: str) -> bytes:
    files = {
        "report.json": json.dumps(content, ensure_ascii=False, indent=2).encode(),
        "report.pdf": to_pdf(content, "real"),
        "report.docx": to_docx(content, "real"),
    }
    manifest = {
        "format": "casepal-export-v1",
        "case_reference": case_reference,
        "report_id": report_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        "note": "Arbeitsmaterial für die Handakte (§ 50 BRAO). Fristen von der Anwältin bzw. "
        "dem Anwalt zu bestätigen. Quellen und Lizenzen siehe report.json/quellen.",
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def export_row(e: CaseExport) -> dict[str, Any]:
    return {
        "id": e.id,
        "case_id": e.case_id,
        "report_id": e.report_id,
        "status": e.status,
        "created_at": e.created_at.isoformat(),
        "expires_at": e.expires_at.isoformat(),
        "fetched_at": e.fetched_at.isoformat() if e.fetched_at else None,
        "sha256": e.sha256,
        "size_bytes": e.size_bytes,
    }


class ExportService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        vault: ExportVault,
        blobs: BlobStore,
        *,
        ttl_days: int,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = sessions
        self._vault = vault
        self._blobs = blobs
        self._ttl = timedelta(days=ttl_days)
        self._clock = clock or (lambda: datetime.now(UTC))

    def release(self, case_id: str, report_id: str, lawyer: Principal) -> dict[str, Any]:
        with self._sessions() as s:
            case = s.get(Case, case_id)
            report = s.get(Report, report_id)
            if case is None or report is None or report.case_id != case_id:
                raise ExportError("not_found")
            if report.status != "ready" or report.content is None:
                raise ExportError("report_not_ready")
            content, reference = report.content, case.reference
        tokens = sorted(tokens_in(content))
        mapping = self._vault.reveal(case_id, tokens, lawyer) if tokens else {}
        package = build_package(reidentified(content, mapping), reference, report_id)
        export_id = str(uuid.uuid4())
        key = crypto.new_document_key()
        wrapped = self._vault.wrap_export_key(case_id, export_id, key)
        self._blobs.put(
            EXPORTS,
            export_blob_name(case_id, export_id),
            crypto.encrypt(key, package, _aad(case_id, export_id)),
        )
        now = self._clock()
        with self._sessions.begin() as s:
            row = CaseExport(
                id=export_id,
                case_id=case_id,
                report_id=report_id,
                created_by=lawyer.subject_id,
                created_at=now,
                expires_at=now + self._ttl,
                sha256=hashlib.sha256(package).hexdigest(),
                size_bytes=len(package),
                wrapped_key=wrapped,
            )
            s.add(row)
            s.flush()
            return export_row(row)

    def for_case(self, case_id: str) -> list[dict[str, Any]]:
        with self._sessions() as s:
            rows = s.scalars(
                select(CaseExport)
                .where(CaseExport.case_id == case_id)
                .order_by(CaseExport.created_at.desc())
            ).all()
            return [export_row(r) for r in rows]

    def available(self) -> list[dict[str, Any]]:
        """Packages the DMS may fetch (released, not acknowledged, not expired)."""
        now = self._clock()
        with self._sessions() as s:
            rows = s.execute(
                select(CaseExport, Case.reference)
                .join(Case, Case.id == CaseExport.case_id)
                .where(CaseExport.status.in_(("ready", "fetched")), CaseExport.expires_at > now)
                .order_by(CaseExport.created_at)
            ).all()
            return [{**export_row(e), "case_reference": ref} for e, ref in rows]

    def open(
        self, export_id: str, principal: Principal, *, mark_fetched: bool
    ) -> tuple[str, bytes]:
        with self._sessions() as s:
            row = s.get(CaseExport, export_id)
            if row is None or row.status not in ("ready", "fetched"):
                raise ExportError("not_found")
            if row.expires_at.replace(tzinfo=row.expires_at.tzinfo or UTC) <= self._clock():
                raise ExportError("expired")
            case_id, wrapped, digest = row.case_id, row.wrapped_key, row.sha256
        key = self._vault.unwrap_export_key(case_id, export_id, wrapped, principal)
        try:
            blob = self._blobs.get(EXPORTS, export_blob_name(case_id, export_id))
        except BlobNotFound:
            raise ExportError("not_found") from None
        package = crypto.decrypt(key, blob, _aad(case_id, export_id))
        if hashlib.sha256(package).hexdigest() != digest:
            raise ExportError("integrity")
        if mark_fetched:
            with self._sessions.begin() as s:
                row = s.get(CaseExport, export_id)
                if row is not None and row.status == "ready":
                    row.status, row.fetched_at = "fetched", self._clock()
        return case_id, package

    def acknowledge(self, export_id: str) -> str:
        """The DMS confirms it stored the package: delete it here."""
        with self._sessions.begin() as s:
            row = s.get(CaseExport, export_id)
            if row is None or row.status not in ("ready", "fetched"):
                raise ExportError("not_found")
            row.status, row.acknowledged_at = "acknowledged", self._clock()
            case_id = row.case_id
        self._delete_blob(case_id, export_id)
        return case_id

    def expire(self) -> list[str]:
        now = self._clock()
        with self._sessions.begin() as s:
            rows = s.scalars(
                select(CaseExport).where(
                    CaseExport.status.in_(("ready", "fetched")), CaseExport.expires_at <= now
                )
            ).all()
            expired = [(r.case_id, r.id) for r in rows]
            for r in rows:
                r.status = "expired"
        for case_id, export_id in expired:
            self._delete_blob(case_id, export_id)
        return [e for _, e in expired]

    def _delete_blob(self, case_id: str, export_id: str) -> None:
        with contextlib.suppress(BlobNotFound):
            self._blobs.delete(EXPORTS, export_blob_name(case_id, export_id))
