# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Pure read-only compliance audit export from the durable operation journal."""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final

from datacron.core.config import (
    DEFAULT_HISTORY_MODE,
    DEFAULT_HISTORY_RETENTION_DAYS,
    OPLOG_DIR_NAME,
    SIDECAR_DIR_NAME,
    Settings,
    VaultConfig,
    get_settings,
    load_vault_config,
)
from datacron.core.operation_log import OperationJournal, OperationRecord
from datacron.core.paths import (
    PathConfinementError,
    effective_memory_root,
    sidecar_vault_config,
)
from datacron.core.paths import (
    assert_unlinked_host_path as _assert_unlinked_host_path,
)
from datacron.core.scope import NoteAdmissionPolicy, SingleTenantVaultScope, admits_note_path
from datacron.core.security import SecretRedactor
from datacron.core.vault import SKIPPED_FOLDERS
from datacron.i18n import DEFAULT_LOCALE, t

__all__ = [
    "AUDIT_EXPORT_FIELDS",
    "AUDIT_EXPORT_SCHEMA",
    "AuditExportResult",
    "audit_export_result",
    "audit_records_for_export",
    "audit_records_with_chain_status",
    "export_audit_csv",
    "export_audit_json",
    "parse_audit_timestamp",
]

AUDIT_EXPORT_SCHEMA: Final[str] = "datacron-audit-export-v1"
_DATE_ONLY_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CSV_FORMULA_PREFIXES: Final[tuple[str, ...]] = ("=", "+", "-", "@", "\t", "\r", "\n")
_CSV_FORMULA_CHARS: Final[frozenset[str]] = frozenset({"=", "+", "-", "@"})
AUDIT_EXPORT_FIELDS: Final[tuple[str, ...]] = (
    "operation_id",
    "timestamp",
    "op",
    "tool",
    "actor",
    "rel_path",
    "note_id",
    "before_hash",
    "after_hash",
    "history_stored",
    "request_id",
)


@dataclass(frozen=True, slots=True)
class AuditExportResult:
    """Sanitized records, chain state, and how many matching records the scope withheld.

    ``omitted_count`` is ``None`` when a ``rel_path`` filter is set: a count for one
    named path would tell whether an excluded note has journal activity. Narrow time,
    actor or op filters still narrow what the count covers, and the journal lives in the
    storage root, so it also counts records about vaults that share that root. The
    export runs locally for someone who can already read the journal file.
    """

    records: list[dict[str, Any]]
    chain_verified: bool
    omitted_count: int | None


def parse_audit_timestamp(
    raw: str, *, end_of_day: bool = False, locale: str = DEFAULT_LOCALE
) -> datetime:
    """Parse an ISO-8601 date or timestamp into UTC.

    A date alone and a timestamp without an offset are read as UTC: ``--since
    2026-12-01`` starts at 00:00 UTC, and ``--until 2026-12-01`` ends at 23:59:59 UTC.
    """
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError(t("audit_export.empty_filter", locale=locale))
    if end_of_day and _DATE_ONLY_PATTERN.fullmatch(cleaned):
        day = date.fromisoformat(cleaned)
        return datetime(day.year, day.month, day.day, 23, 59, 59, 999999, tzinfo=UTC)
    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _record_timestamp(record: OperationRecord) -> datetime:
    parsed = datetime.fromisoformat(record.timestamp)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _sanitize_record(
    record: OperationRecord,
    *,
    redactor: SecretRedactor | None = None,
) -> dict[str, Any]:
    raw_request_id = record.parameters.get("request_key_hash")
    if raw_request_id is None:
        raw_request_id = record.parameters.get("request_id")
    request_id = str(raw_request_id) if raw_request_id is not None else None
    if request_id is not None and redactor is not None:
        request_id = redactor.redact_text(request_id)
    rel_path = redactor.redact_text(record.rel_path) if redactor is not None else record.rel_path
    actor = redactor.redact_text(record.actor) if redactor is not None else record.actor
    return {
        "operation_id": record.operation_id,
        "timestamp": record.timestamp,
        "op": record.op,
        "tool": record.tool,
        "actor": actor,
        "rel_path": rel_path,
        "note_id": record.note_id,
        "before_hash": record.before_hash,
        "after_hash": record.after_hash,
        "history_stored": record.history_stored,
        "request_id": request_id,
    }


def _matches_filters(
    record: OperationRecord,
    *,
    since: datetime | None,
    until: datetime | None,
    actor: str | None,
    tool: str | None,
    rel_path: str | None,
    op: str | None,
) -> bool:
    stamp = _record_timestamp(record)
    if since is not None and stamp < since:
        return False
    if until is not None and stamp > until:
        return False
    if actor is not None and record.actor != actor:
        return False
    if tool is not None and record.tool != tool:
        return False
    if rel_path is not None and record.rel_path != rel_path:
        return False
    return op is None or record.op == op


def _record_admitted(scope: SingleTenantVaultScope, record: OperationRecord) -> bool:
    if not record.rel_path or not record.rel_path.casefold().endswith(".md"):
        return True
    try:
        return admits_note_path(scope, record.rel_path)
    except PathConfinementError:
        return False


def assert_unlinked_host_path(target: Path, *, allow_missing: bool = False) -> Path:
    """Run the link guard, reporting a linked component as a path confinement error."""
    try:
        return _assert_unlinked_host_path(target, allow_missing=allow_missing)
    except ValueError as exc:
        raise PathConfinementError(str(exc)) from exc


def audit_records_with_chain_status(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    actor: str | None = None,
    tool: str | None = None,
    rel_path: str | None = None,
    op: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Read and filter sanitized journal records plus hash-chain verification state."""
    result = audit_export_result(
        vault_root,
        settings=settings,
        since=since,
        until=until,
        actor=actor,
        tool=tool,
        rel_path=rel_path,
        op=op,
    )
    return result.records, result.chain_verified


def audit_export_result(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    actor: str | None = None,
    tool: str | None = None,
    rel_path: str | None = None,
    op: str | None = None,
) -> AuditExportResult:
    """Read and filter sanitized journal records, counting those the admission scope withholds."""
    safe_vault = assert_unlinked_host_path(vault_root, allow_missing=True)
    resolved_vault = safe_vault.expanduser().resolve()
    active = settings or get_settings()
    memory_root = effective_memory_root(resolved_vault, settings=active)
    storage_root = memory_root if memory_root is not None else resolved_vault
    assert_unlinked_host_path(storage_root, allow_missing=True)
    oplog_dir = storage_root / SIDECAR_DIR_NAME / OPLOG_DIR_NAME
    assert_unlinked_host_path(oplog_dir, allow_missing=True)
    if not oplog_dir.is_dir():
        return AuditExportResult([], True, None if rel_path is not None else 0)
    vault_cfg = (
        load_vault_config(sidecar_vault_config(resolved_vault, settings=active)) or VaultConfig()
    )
    admission_policy = NoteAdmissionPolicy(
        excluded_folders=SKIPPED_FOLDERS | frozenset(vault_cfg.excluded_folders),
        excluded_files=frozenset(vault_cfg.excluded_files),
    )
    scope = SingleTenantVaultScope(resolved_vault, active, admission_policy)
    redactor = (
        SecretRedactor.from_settings(active) if SecretRedactor.retrieval_enabled(active) else None
    )
    journal = OperationJournal(
        storage_root,
        retention_days=DEFAULT_HISTORY_RETENTION_DAYS,
        history_mode=DEFAULT_HISTORY_MODE,
    )
    records, chain_verified = journal.read_records_with_status(allow_migration=False)
    filtered: list[dict[str, Any]] = []
    omitted = 0
    for rec in records:
        if not _matches_filters(
            rec,
            since=since,
            until=until,
            actor=actor,
            tool=tool,
            rel_path=rel_path,
            op=op,
        ):
            continue
        if _record_admitted(scope, rec):
            filtered.append(_sanitize_record(rec, redactor=redactor))
        else:
            omitted += 1
    return AuditExportResult(filtered, chain_verified, None if rel_path is not None else omitted)


def audit_records_for_export(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    actor: str | None = None,
    tool: str | None = None,
    rel_path: str | None = None,
    op: str | None = None,
) -> list[dict[str, Any]]:
    """Read and filter sanitized operation-journal records strictly read-only."""
    records, _chain_verified = audit_records_with_chain_status(
        vault_root,
        settings=settings,
        since=since,
        until=until,
        actor=actor,
        tool=tool,
        rel_path=rel_path,
        op=op,
    )
    return records


def export_audit_json(
    vault_root: Path,
    records: Sequence[dict[str, Any]],
    *,
    chain_verified: bool = True,
    omitted_count: int | None = None,
) -> str:
    """Serialize sanitized audit records into a versioned JSON envelope.

    ``omitted_count`` (additive to the v1 schema) is the number of records that
    matched the filters but sit outside the current admission scope; ``null`` when
    unknown or withheld for a ``rel_path`` filter.
    """
    payload = {
        "schema": AUDIT_EXPORT_SCHEMA,
        "exported_at": datetime.now(tz=UTC).isoformat(),
        "vault_root": str(vault_root.expanduser().resolve()),
        "chain_verified": chain_verified,
        "count": len(records),
        "omitted_count": omitted_count,
        "records": list(records),
    }
    return json.dumps(payload, indent=2)


def _neutralize_csv_cell(value: object) -> object:
    """Prefix leading spreadsheet formula triggers so CSV exports cannot execute formulas."""
    if value is None:
        return ""
    if isinstance(value, str):
        stripped = value.lstrip(" \t\r\n")
        if value.startswith(_CSV_FORMULA_PREFIXES) or (
            bool(stripped) and stripped[0] in _CSV_FORMULA_CHARS
        ):
            return f"'{value}"
    return value


def export_audit_csv(records: Sequence[dict[str, Any]]) -> str:
    """Serialize sanitized audit records as RFC 4180 CSV."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(AUDIT_EXPORT_FIELDS), lineterminator="\n")
    writer.writeheader()
    for row in records:
        writer.writerow(
            {field: _neutralize_csv_cell(row.get(field)) for field in AUDIT_EXPORT_FIELDS}
        )
    return buffer.getvalue()
