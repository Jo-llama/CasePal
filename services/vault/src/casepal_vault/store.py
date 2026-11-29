"""VaultStore — mapping, matching, reveal, raw messages, crypto-shredding."""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from cryptography.exceptions import InvalidTag
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from casepal_core.logging import get_logger
from casepal_core.pii import (
    DictMatch,
    EntityType,
    RoleLabel,
    Variant,
    candidates,
    compact,
    format_token,
    normalise,
    strip_genitive,
    token_prefix,
    variants,
)
from casepal_vault import crypto
from casepal_vault.models import (
    CaseKey,
    CaseOwner,
    RawDraft,
    RawMessage,
    VaultEntry,
    VaultVariant,
)
from casepal_vault.policy import (
    REVEAL_KINDS,
    AccessPolicy,
    AuditEvent,
    AuditSink,
    Principal,
    PrincipalKind,
)

_log = get_logger("vault")
_TITLES = re.compile(r"^((herrn?|frau|dr|prof|dipl[.-]?\w*)\.?\s+)+")
_MIN_FORM = 3


class RevealDenied(PermissionError):
    pass


@dataclass(frozen=True, slots=True)
class TokenInfo:
    token: str
    entity_type: str
    role_label: str | None
    origin: str


def _canonical(entity_type: EntityType, surface: str) -> str:
    form = normalise(surface)
    if entity_type is EntityType.PERSON:
        form = _TITLES.sub("", form)
    return form


class VaultStore:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        keys: crypto.KeyProvider,
        blind_master: bytes,
        policy: AccessPolicy,
        audit: AuditSink,
    ) -> None:
        if len(blind_master) < 32:
            raise ValueError("blind-index master key must be at least 32 bytes")
        self._sessions = sessions
        self._keys = keys
        self._blind_master = blind_master
        self._policy = policy
        self._audit = audit
        self._dek_cache: OrderedDict[str, bytes] = OrderedDict()

    @property
    def audit_sink(self) -> AuditSink:
        return self._audit

    def audit_events(
        self, case_id: str | None = None, after_seq: int = 0, limit: int = 200
    ) -> list[dict[str, object]]:
        """Same interface as the HTTP client (in-process use in tests)."""
        log = getattr(self._audit, "log", None)
        if log is None:
            return []
        return list(log.list(case_id=case_id, after_seq=after_seq, limit=limit))

    def audit_verify(self) -> dict[str, object]:
        log = getattr(self._audit, "log", None)
        return (
            {"ok": True, "rows": 0, "first_broken_seq": None}
            if log is None
            else log.verify().as_dict()
        )

    def __repr__(self) -> str:
        return "VaultStore(***)"

    # ---- keys ---------------------------------------------------------------------------

    def _dek(self, s: Session, case_id: str, *, create: bool) -> bytes | None:
        cached = self._dek_cache.get(case_id)
        if cached is not None:
            self._dek_cache.move_to_end(case_id)
            return cached
        row = s.get(CaseKey, case_id)
        if row is None:
            if not create:
                return None
            dek = crypto.new_dek()
            s.add(
                CaseKey(
                    case_id=case_id,
                    wrapped_dek=self._keys.wrap(dek, case_id),
                    kek_id=self._keys.kek_id,
                )
            )
            s.flush()
        else:
            dek = self._keys.unwrap(row.wrapped_dek, case_id)
        self._dek_cache[case_id] = dek
        if len(self._dek_cache) > 256:
            self._dek_cache.popitem(last=False)
        return dek

    def _blind(self, case_id: str, items: Iterable[Variant]) -> dict[str, Variant]:
        key = crypto.case_blind_key(self._blind_master, case_id)
        return {crypto.blind_index(key, v): v for v in items if len(v.form) >= _MIN_FORM}

    # ---- registration -------------------------------------------------------------------

    def register(
        self,
        case_id: str,
        entity_type: EntityType,
        value: str,
        role: RoleLabel | None = None,
        *,
        aliases: Sequence[str] = (),
        origin: str = "structured",
    ) -> str:
        """Store a value (idempotent per case and type) and return its token."""
        canonical = _canonical(entity_type, value)
        if not canonical:
            raise ValueError("empty value")
        key = crypto.case_blind_key(self._blind_master, case_id)
        full_index = crypto.blind_index(key, Variant(canonical, False))
        for attempt in range(5):
            s = self._sessions()
            try:
                existing = s.scalar(
                    select(VaultEntry).where(
                        VaultEntry.case_id == case_id,
                        VaultEntry.entity_type == entity_type.value,
                        VaultEntry.full_index == full_index,
                    )
                )
                if existing is not None:
                    if role is not None and existing.role_label is None:
                        existing.role_label = role.value
                    self._add_variants(s, case_id, existing.id, entity_type, [value, *aliases])
                    s.commit()
                    return existing.token
                dek = self._require_dek(s, case_id)
                prefix = token_prefix(entity_type, role)
                count = s.scalar(
                    select(func.count())
                    .select_from(VaultEntry)
                    .where(
                        VaultEntry.case_id == case_id,
                        VaultEntry.token.like(f"[{prefix}\\_%", escape="\\"),
                    )
                )
                token = format_token(prefix, int(count or 0) + 1 + attempt)
                entry = VaultEntry(
                    case_id=case_id,
                    token=token,
                    entity_type=entity_type.value,
                    role_label=role.value if role else None,
                    origin=origin,
                    full_index=full_index,
                    ciphertext=crypto.encrypt(dek, value, f"{case_id}|{token}"),
                )
                s.add(entry)
                s.flush()
                self._add_variants(s, case_id, entry.id, entity_type, [value, *aliases])
                s.commit()
            except IntegrityError:
                s.rollback()
                self._dek_cache.pop(case_id, None)  # the key row may have been rolled back
                continue
            finally:
                s.close()
            _log.info("vault.registered", case_id=case_id, pseudonym=token, source=origin)
            return token
        raise RuntimeError("could not allocate token")

    def _require_dek(self, s: Session, case_id: str) -> bytes:
        dek = self._dek(s, case_id, create=True)
        if dek is None:  # pragma: no cover - create=True always returns a key
            raise RuntimeError("no case key")
        return dek

    def _add_variants(
        self,
        s: Session,
        case_id: str,
        entry_id: int,
        entity_type: EntityType,
        values: Sequence[str],
    ) -> None:
        wanted: set[Variant] = set()
        for v in values:
            wanted |= variants(entity_type, v)
            wanted.add(Variant(_canonical(entity_type, v), False))
        indexes = self._blind(case_id, wanted)
        present = set(
            s.scalars(
                select(VaultVariant.blind_index).where(
                    VaultVariant.entry_id == entry_id,
                    VaultVariant.blind_index.in_(list(indexes)),
                )
            )
        )
        for idx, variant in indexes.items():
            if idx not in present:
                s.add(
                    VaultVariant(
                        entry_id=entry_id, case_id=case_id, blind_index=idx, compact=variant.compact
                    )
                )

    def resolve_or_create(self, case_id: str, entity_type: EntityType, surface: str) -> str:
        """Token for a detected span: reuse an entry only if the whole surface is a known
        variant (never on partial overlap such as a shared first name)."""
        canonical = _canonical(entity_type, surface)
        probes = [Variant(canonical, False)]
        genitive = strip_genitive(canonical)
        if genitive and entity_type in (EntityType.PERSON, EntityType.ORGANISATION):
            probes.append(Variant(genitive, False))  # "Ommerborns" → "Ommerborn"
        c = compact(surface)
        if len(c) >= 5:
            probes.append(Variant(c, True))
        indexes = self._blind(case_id, probes)
        if indexes:
            with self._sessions.begin() as s:
                token = s.scalar(
                    select(VaultEntry.token)
                    .join(VaultVariant, VaultVariant.entry_id == VaultEntry.id)
                    .where(
                        VaultVariant.case_id == case_id, VaultVariant.blind_index.in_(list(indexes))
                    )
                    .order_by(VaultEntry.id)
                    .limit(1)
                )
            if token is not None:
                return token
        reused = self._reuse_surname_only_entry(case_id, entity_type, canonical, surface)
        if reused is not None:
            return reused
        return self.register(case_id, entity_type, surface, origin="detected")

    def _reuse_surname_only_entry(
        self, case_id: str, entity_type: EntityType, canonical: str, surface: str
    ) -> str | None:
        """ "Detlef Ommerborn" after a person known only as "Ommerborn": same person. The full
        name is added as a variant. (Never the other way round on a shared first name.)"""
        parts = canonical.split()
        if entity_type is not EntityType.PERSON or len(parts) < 2:
            return None
        key = crypto.case_blind_key(self._blind_master, case_id)
        surname_index = crypto.blind_index(key, Variant(parts[-1], False))
        with self._sessions.begin() as s:
            entry = s.scalar(
                select(VaultEntry).where(
                    VaultEntry.case_id == case_id,
                    VaultEntry.entity_type == EntityType.PERSON.value,
                    VaultEntry.full_index == surname_index,
                )
            )
            if entry is None:
                return None
            self._add_variants(s, case_id, entry.id, entity_type, [surface])
            return entry.token

    # ---- matching -----------------------------------------------------------------------

    def match(self, case_id: str, text: str) -> list[DictMatch]:
        """Longest non-overlapping spans of ``text`` that are known variants of this case."""
        cands = list(candidates(text))
        key = crypto.case_blind_key(self._blind_master, case_id)
        by_index: dict[str, list[tuple[int, int]]] = {}
        for cand in cands:
            for form in cand.forms:
                if len(form.form) >= _MIN_FORM:
                    by_index.setdefault(crypto.blind_index(key, form), []).append(
                        (cand.start, cand.end)
                    )
        if not by_index:
            return []
        hits: dict[str, str] = {}
        all_indexes = list(by_index)
        with self._sessions() as s:
            for i in range(0, len(all_indexes), 500):
                chunk = all_indexes[i : i + 500]
                rows = s.execute(
                    select(VaultVariant.blind_index, VaultEntry.token, VaultEntry.id)
                    .join(VaultEntry, VaultVariant.entry_id == VaultEntry.id)
                    .where(VaultVariant.case_id == case_id, VaultVariant.blind_index.in_(chunk))
                    .order_by(VaultEntry.id.desc())
                ).all()
                for idx, token, _id in rows:
                    hits[idx] = token  # descending id → the oldest entry wins
        spans: list[DictMatch] = []
        for idx, token in hits.items():
            for start, end in by_index[idx]:
                spans.append(DictMatch(start, end, token))
        spans.sort(key=lambda m: (-(m.end - m.start), m.start))
        chosen: list[DictMatch] = []
        for m in spans:
            if all(m.end <= c.start or m.start >= c.end for c in chosen):
                chosen.append(m)
        return sorted(chosen, key=lambda m: m.start)

    def tokens(self, case_id: str) -> list[TokenInfo]:
        with self._sessions() as s:
            rows = s.scalars(
                select(VaultEntry).where(VaultEntry.case_id == case_id).order_by(VaultEntry.id)
            )
            return [TokenInfo(r.token, r.entity_type, r.role_label, r.origin) for r in rows]

    # ---- reveal -------------------------------------------------------------------------

    # ---- case owner (ADR-0022) ----------------------------------------------------------

    def owner(self, case_id: str) -> str | None:
        with self._sessions() as s:
            row = s.get(CaseOwner, case_id)
            return row.lawyer_oid if row else None

    def bind_owner(self, case_id: str, principal: Principal) -> str:
        """Bind a case to its handling lawyer (verified token). Idempotent for the same lawyer;
        a different lawyer is refused (handover needs the current owner, not built yet)."""
        allowed = self._policy.can_bind_owner(principal)
        current = self.owner(case_id)
        if allowed and current is not None and current != principal.subject_id:
            allowed = False
        self._audit.record(
            AuditEvent(
                "owner.bind",
                "allowed" if allowed else "denied",
                case_id,
                principal.kind.value,
                principal.subject_id,
            )
        )
        if not allowed:
            raise RevealDenied("owner_bind")
        if current is None:
            with self._sessions.begin() as s:
                s.add(CaseOwner(case_id=case_id, lawyer_oid=principal.subject_id))
        return principal.subject_id

    # ---- reveal -------------------------------------------------------------------------

    def _authorise(
        self, action: str, principal: Principal, case_id: str, tokens: Sequence[str]
    ) -> None:
        allowed = principal.kind in REVEAL_KINDS and self._policy.can_reveal(
            principal, case_id, self.owner(case_id)
        )
        self._audit.record(
            AuditEvent(
                action=action,
                outcome="allowed" if allowed else "denied",
                case_id=case_id,
                actor_kind=principal.kind.value,
                actor_id=principal.subject_id,
                tokens=tuple(tokens),
            )
        )
        if not allowed:
            raise RevealDenied(action)

    def reveal(self, case_id: str, tokens: Sequence[str], principal: Principal) -> dict[str, str]:
        unique = sorted(set(tokens))
        self._authorise("reveal", principal, case_id, unique)
        with self._sessions() as s:
            dek = self._dek(s, case_id, create=False)
            if dek is None:
                return {}
            rows = s.scalars(
                select(VaultEntry).where(
                    VaultEntry.case_id == case_id, VaultEntry.token.in_(unique)
                )
            )
            return {
                r.token: crypto.decrypt(dek, r.ciphertext, f"{case_id}|{r.token}") for r in rows
            }

    # ---- raw messages -------------------------------------------------------------------

    def store_raw_message(self, case_id: str, message_id: str, text: str) -> None:
        with self._sessions.begin() as s:
            dek = self._require_dek(s, case_id)
            s.add(
                RawMessage(
                    message_id=message_id,
                    case_id=case_id,
                    ciphertext=crypto.encrypt(dek, text, f"{case_id}|msg|{message_id}"),
                )
            )

    def read_raw_message(self, case_id: str, message_id: str, principal: Principal) -> str | None:
        self._authorise("read_raw_message", principal, case_id, ())
        with self._sessions() as s:
            row = s.get(RawMessage, message_id)
            dek = self._dek(s, case_id, create=False)
            if row is None or dek is None or row.case_id != case_id:
                return None
            return crypto.decrypt(dek, row.ciphertext, f"{case_id}|msg|{message_id}")

    # ---- contact details for notifications -----------------------------------------------

    def reveal_contact(self, case_id: str, token: str, *, purpose: str) -> str:
        """The real e-mail address or phone number behind ``token``, for sending a one-time
        code. Only EMAIL/PHONE entries; always audited (actor: notifier)."""
        with self._sessions() as s:
            entry = s.scalar(
                select(VaultEntry).where(VaultEntry.case_id == case_id, VaultEntry.token == token)
            )
            allowed = entry is not None and entry.entity_type in (
                EntityType.EMAIL.value,
                EntityType.PHONE.value,
            )
            self._audit.record(
                AuditEvent(
                    "reveal_contact",
                    "allowed" if allowed else "denied",
                    case_id,
                    "notifier",
                    purpose,
                    (token,),
                )
            )
            dek = self._dek(s, case_id, create=False) if allowed else None
            if entry is None or dek is None:
                raise RevealDenied("reveal_contact")
            return crypto.decrypt(dek, entry.ciphertext, f"{case_id}|{entry.token}")

    # ---- document keys (originals are encrypted outside the vault) ------------------------

    def wrap_document_key(self, case_id: str, document_id: str, key: bytes) -> bytes:
        """Wrap a per-document key with the case DEK: shredding the case shreds its documents."""
        if len(key) != 32:
            raise ValueError("document key must be 32 bytes")
        with self._sessions.begin() as s:
            dek = self._require_dek(s, case_id)
        return crypto.wrap_with(dek, key, f"{case_id}|doc|{document_id}")

    def unwrap_document_key(
        self, case_id: str, document_id: str, wrapped: bytes, principal: Principal
    ) -> bytes:
        """Originals: only the handling lawyer (policy) or the document pipeline. Audited."""
        if principal.kind is PrincipalKind.DOCUMENT_PIPELINE:
            allowed = True
        else:
            allowed = principal.kind is PrincipalKind.HANDLING_LAWYER and self._policy.can_reveal(
                principal, case_id, self.owner(case_id)
            )
        self._audit.record(
            AuditEvent(
                "open_original",
                "allowed" if allowed else "denied",
                case_id,
                principal.kind.value,
                principal.subject_id,
                target_type="document",
                target_id=document_id,
            )
        )
        if not allowed:
            raise RevealDenied("open_original")
        with self._sessions() as s:
            dek = self._dek(s, case_id, create=False)
        if dek is None:
            raise RevealDenied("case_shredded")
        try:
            return crypto.unwrap_with(dek, wrapped, f"{case_id}|doc|{document_id}")
        except InvalidTag:  # wrong case, wrong purpose or tampered
            raise RevealDenied("invalid_wrapped_key") from None

    # ---- export packages (ADR-0022) -------------------------------------------------------

    def wrap_export_key(self, case_id: str, export_id: str, key: bytes) -> bytes:
        """Key of a released export package, wrapped with the case DEK under its own purpose
        (a document key cannot be opened as an export key and vice versa)."""
        if len(key) != 32:
            raise ValueError("export key must be 32 bytes")
        with self._sessions.begin() as s:
            dek = self._require_dek(s, case_id)
        return crypto.wrap_with(dek, key, f"{case_id}|export|{export_id}")

    def unwrap_export_key(
        self, case_id: str, export_id: str, wrapped: bytes, principal: Principal
    ) -> bytes:
        """The handling lawyer (verified, owner) or the DMS integration (verified app token)."""
        if principal.kind is PrincipalKind.EXPORT_INTEGRATION:
            allowed = self._policy.can_open_export(principal)
        else:
            allowed = principal.kind is PrincipalKind.HANDLING_LAWYER and self._policy.can_reveal(
                principal, case_id, self.owner(case_id)
            )
        self._audit.record(
            AuditEvent(
                "open_export",
                "allowed" if allowed else "denied",
                case_id,
                principal.kind.value,
                principal.subject_id,
                target_type="export",
                target_id=export_id,
            )
        )
        if not allowed:
            raise RevealDenied("open_export")
        with self._sessions() as s:
            dek = self._dek(s, case_id, create=False)
        if dek is None:
            raise RevealDenied("case_shredded")
        try:
            return crypto.unwrap_with(dek, wrapped, f"{case_id}|export|{export_id}")
        except InvalidTag:  # wrong case, wrong purpose or tampered
            raise RevealDenied("invalid_wrapped_key") from None

    # ---- drafts -------------------------------------------------------------------------

    def save_draft(self, case_id: str, invitation_id: str, text: str) -> None:
        with self._sessions.begin() as s:
            dek = self._require_dek(s, case_id)
            blob = crypto.encrypt(dek, text, f"{case_id}|draft|{invitation_id}")
            row = s.get(RawDraft, invitation_id)
            if row is None:
                s.add(RawDraft(invitation_id=invitation_id, case_id=case_id, ciphertext=blob))
            elif row.case_id != case_id:
                raise RevealDenied("draft_case_mismatch")
            else:
                row.ciphertext = blob
                row.updated_at = datetime.now(UTC)

    def load_draft(self, case_id: str, invitation_id: str, principal: Principal) -> str | None:
        self._authorise("read_draft", principal, case_id, ())
        with self._sessions() as s:
            row = s.get(RawDraft, invitation_id)
            dek = self._dek(s, case_id, create=False)
            if row is None or dek is None or row.case_id != case_id:
                return None
            return crypto.decrypt(dek, row.ciphertext, f"{case_id}|draft|{invitation_id}")

    def delete_draft(self, case_id: str, invitation_id: str) -> None:
        with self._sessions.begin() as s:
            s.execute(
                delete(RawDraft).where(
                    RawDraft.case_id == case_id, RawDraft.invitation_id == invitation_id
                )
            )

    # ---- retention ----------------------------------------------------------------------

    def shred_case(self, case_id: str, *, actor: str) -> None:
        """Crypto-shredding: delete the case key and every row of the case."""
        with self._sessions.begin() as s:
            s.execute(delete(VaultVariant).where(VaultVariant.case_id == case_id))
            s.execute(delete(VaultEntry).where(VaultEntry.case_id == case_id))
            s.execute(delete(RawMessage).where(RawMessage.case_id == case_id))
            s.execute(delete(RawDraft).where(RawDraft.case_id == case_id))
            s.execute(delete(CaseKey).where(CaseKey.case_id == case_id))
            s.execute(delete(CaseOwner).where(CaseOwner.case_id == case_id))
        self._dek_cache.pop(case_id, None)
        self._audit.record(AuditEvent("shred_case", "allowed", case_id, "service", actor))
