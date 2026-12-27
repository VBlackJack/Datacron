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
"""Truthful, read-only operational health assembly for the MCP surface."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from importlib import resources
from typing import TYPE_CHECKING, Any, Final

from datacron import __version__
from datacron.backup_health import read_backup_health
from datacron.core.hashing import index_generation_hash
from datacron.core.paths import resolve_vault_rel_target, sidecar_dir
from datacron.core.scope import SingleTenantVaultScope
from datacron.core.vault import FilesystemVaultReader, has_pending_batch_receipt
from datacron.mcp.bounds import bounded_count
from datacron.mcp.guidance import health_guidance
from datacron.mcp.sandbox import sanitize_metadata_value, sanitize_payload_strings
from datacron.reliability import scan_vault_read_only
from datacron.scrubber import read_scrubber_health

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from datacron.mcp.server import DatacronApp
    from datacron.mcp.tool_contract import HealthDetail
    from datacron.reliability import ReliabilityScan, ReliabilityViolation

__all__ = ["build_health", "index_generation", "vault_checksum"]

_EVIDENCE_RESOURCE: Final[str] = "reliability_evidence.json"
_INVALID_DETAIL_MESSAGE: Final[str] = "detail must be 'summary' or 'full'"
HEALTH_MAX_UNEXPECTED_RECOVERY_ENTRIES: Final[int] = 20
"""Most unexpected recovery-directory entries one health reply names."""
_VALID_INVARIANT_STATUSES: Final[frozenset[str]] = frozenset(
    {"PROVEN", "BASELINE-TRACKED", "DEFERRED"}
)


def _can_reuse_scan_rows(app: DatacronApp, scan: ReliabilityScan) -> bool:
    if scan.admission_policy is None:
        return False
    reader = app.vault_reader
    reader_vars = vars(reader) if hasattr(reader, "__dict__") else {}
    if "list_notes" in reader_vars or "stat_notes" in reader_vars:
        return False
    delegate = reader_vars.get("_delegate", reader)
    if not isinstance(delegate, FilesystemVaultReader):
        return False
    delegate_vars = vars(delegate)
    if "list_notes" in delegate_vars or "stat_notes" in delegate_vars:
        return False
    return delegate.admission_policy == scan.admission_policy


async def _live_vault_rows(
    app: DatacronApp,
    root: Path,
    scan: ReliabilityScan,
) -> tuple[dict[str, str], list[int]]:
    if _can_reuse_scan_rows(app, scan):
        if (
            type(app.scope) is SingleTenantVaultScope
            and app.scope.admission_policy == scan.admission_policy
        ):
            return (
                dict(scan.admitted_content_hashes),
                [mtime_ns for _rel_path, mtime_ns in scan.admitted_mtimes_ns],
            )
        admitted_paths = {
            rel_path
            for rel_path, _hash in scan.admitted_content_hashes
            if app.scope.admits_walked_note(
                rel_path,
                resolve_vault_rel_target(root, rel_path, settings=app.settings),
            )
        }
        return (
            {
                rel_path: content_hash
                for rel_path, content_hash in scan.admitted_content_hashes
                if rel_path in admitted_paths
            },
            [
                mtime_ns
                for rel_path, mtime_ns in scan.admitted_mtimes_ns
                if rel_path in admitted_paths
            ],
        )

    notes, stat_rows = await asyncio.gather(
        app.vault_reader.list_notes(),
        app.vault_reader.stat_notes(),
    )
    return (
        {note.rel_path: note.content_hash for note in notes},
        [mtime_ns for _path, mtime_ns in stat_rows.values()],
    )


async def build_health(
    app: DatacronApp,
    *,
    detail: HealthDetail = "summary",
    limit: int = 0,
) -> dict[str, Any]:
    """Return live operational truth without modifying notes or sidecars."""
    if detail not in {"summary", "full"}:
        raise ValueError(_INVALID_DETAIL_MESSAGE)
    bounded_limit = bounded_count(limit, app.settings.max_result_count) if detail == "full" else 0
    root = app.scope.authorize_path(app.vault_root, "read")
    scan_task = asyncio.to_thread(
        scan_vault_read_only,
        root,
        memory_root=app.settings.memory_root,
        extra_read_vaults=app.settings.extra_read_vaults,
    )
    stats_task = app.store.stats()
    indexed_task = app.store.list_indexed_notes()
    scan, stats, indexed = await asyncio.gather(
        scan_task,
        stats_task,
        indexed_task,
    )
    live_rows, mtimes_ns = await _live_vault_rows(app, root, scan)
    indexed_rows = {rel_path: row[1] for rel_path, row in indexed.items()}
    stale_paths = sorted(
        rel_path
        for rel_path in live_rows.keys() | indexed_rows.keys()
        if live_rows.get(rel_path) != indexed_rows.get(rel_path)
    )
    hash_divergences = sorted(
        rel_path
        for rel_path in live_rows.keys() & indexed_rows.keys()
        if live_rows[rel_path] != indexed_rows[rel_path]
    )
    staleness_seconds = _staleness_seconds(
        exact=not stale_paths,
        last_reindex=stats.last_indexed_at,
        mtimes_ns=mtimes_ns,
    )
    evidence = _load_reliability_evidence()
    statuses = evidence["invariants"]
    proven = sum(status == "PROVEN" for status in statuses.values())
    baseline_tracked = sum(status == "BASELINE-TRACKED" for status in statuses.values())
    deferred = sum(status == "DEFERRED" for status in statuses.values())

    durability = app.durability_status.to_dict(mode=app.settings.durability)
    durability["writes_allowed"] = app.write_policy.writes_allowed
    durability["write_paths_configured"] = app.write_policy.write_paths_configured
    durability["effective_writes_enabled"] = app.write_policy.effective_writes_enabled
    durability["read_only"] = app.settings.read_only
    durability["vault_mode"] = (
        "dual"
        if app.settings.memory_root is not None and app.settings.memory_root.resolve() != root
        else "single"
    )
    durability["memory_vault_configured"] = durability["vault_mode"] == "dual"
    durability["extra_read_vault_prefixes"] = sorted(app.settings.extra_read_vaults.keys())
    scrubber = read_scrubber_health(
        root,
        app.settings,
        app.scope,
        current_generation=stats.generation,
        current_total_notes=stats.note_count,
    )
    scrubber_anomaly_count = scrubber["anomalies_count"]
    scrubber_critical = isinstance(scrubber_anomaly_count, int) and scrubber_anomaly_count > 0
    recovery_blocked = app.vault_writer.recovery_blocked
    recovery_unexpected = app.vault_writer.recovery_unexpected_entries
    pending_batch = has_pending_batch_receipt(sidecar_dir(app.vault_root, settings=app.settings))
    healthy = (
        not stale_paths
        and _integrity_is_clean(scan)
        and not recovery_blocked
        and not recovery_unexpected
        and not pending_batch
        and (app.settings.durability != "strict" or app.durability_status.directory_flush_supported)
    )
    redact = (
        app.secret_redactor.redact_text
        if app.secret_redactor.retrieval_enabled(app.settings)
        else None
    )
    integrity = _build_integrity(scan, detail=detail, limit=bounded_limit, redact=redact)
    # Reported beside the status, never inside it: a late backup is not a sick vault.
    backup = await asyncio.to_thread(read_backup_health, app.settings.memory_root or root, root)
    payload: dict[str, Any] = {
        "status": "critical" if scrubber_critical else ("healthy" if healthy else "degraded"),
        "server_version": __version__,
        "read_only": app.settings.read_only,
        "index": {
            "generation": stats.generation,
            "generation_hash": index_generation(indexed),
            "last_reindex": (
                stats.last_indexed_at.isoformat() if stats.last_indexed_at is not None else None
            ),
            "notes_count": stats.note_count,
            "vault_notes_count": len(live_rows),
            "chunks_count": stats.chunk_count,
            "consistent_with_vault": not stale_paths,
            "stale_entries": len(stale_paths),
            "hash_divergences": len(hash_divergences),
            "staleness_seconds": staleness_seconds,
        },
        "integrity": integrity,
        "vault_checksum": {
            "algorithm": "sha256-path-content-hash-rollup-v1",
            "value": vault_checksum(dict(scan.content_hashes)),
            "notes_count": len(scan.content_hashes),
            "scope": (
                "every readable Markdown note outside hidden and build directories, "
                "including folders the vault excludes from what it serves; a note the "
                "scan cannot decode is counted in frontmatter_parse_errors instead"
            ),
            "claim": "point-in-time Markdown byte integrity; not future durability",
        },
        "durability": durability,
        "recovery": _build_recovery(
            recovery_blocked,
            recovery_unexpected,
            pending_batch=pending_batch,
            detail=detail,
            limit=bounded_limit,
        ),
        "scrubber": scrubber,
        "invariants": {
            "summary": {
                "proven": proven,
                "baseline_tracked": baseline_tracked,
                "deferred": deferred,
            },
            "statuses": statuses,
            "scope_notes": evidence.get("scope_notes", {}),
        },
        "backup": backup.report(),
    }

    payload["guidance"] = health_guidance(payload)
    return payload


def _build_recovery(
    blocked: tuple[Any, ...],
    unexpected_entries: tuple[str, ...],
    *,
    pending_batch: bool,
    detail: HealthDetail,
    limit: int,
) -> dict[str, Any]:
    """Build bounded, content-free recovery evidence for health consumers.

    Unexpected entries are named at every detail level: they are sidecar paths,
    not note content, and the name is the one thing an operator needs to clear
    them. The list is capped so a directory full of strays cannot swell the reply.
    """
    selected = blocked[:limit] if detail == "full" else ()
    return {
        "required": bool(blocked or unexpected_entries or pending_batch),
        # Present only while true, so a healthy reply keeps its shape.
        **({"pending_batch": True} if pending_batch else {}),
        "blocked_operations": len(blocked),
        "unexpected_entries": [
            sanitize_metadata_value(entry)
            for entry in unexpected_entries[:HEALTH_MAX_UNEXPECTED_RECOVERY_ENTRIES]
        ],
        "operations": [
            {
                "operation_id": item.operation_id,
                "rel_path": sanitize_metadata_value(item.rel_path),
                "reason": item.reason,
                "expected_before_hash": item.expected_before_hash,
                "expected_after_hash": item.expected_after_hash,
                "disk_hash": item.disk_hash,
            }
            for item in selected
        ],
    }


def _integrity_is_clean(scan: ReliabilityScan) -> bool:
    """Report whether the live scan found any defect that must block ``healthy``.

    Broken wikilinks are judged by classification rather than by count. A vault may
    deliberately link a note that has still to be written, so a ``nonexistent`` target
    is editorial backlog, not a defect; blocking on it would pin ``status`` to
    ``degraded`` forever and teach readers to ignore the only field meant to alert
    them. A target that misses a note existing under another title or alias stays
    blocking, because it is always a mistake.
    """
    return not (
        scan.parse_errors
        or scan.id_violations
        or scan.misdirected_wikilinks
        or scan.mixed_eol_notes
        or scan.supersedes_cycles
    )


def _build_integrity(
    scan: ReliabilityScan,
    *,
    detail: HealthDetail,
    limit: int,
    redact: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Build integrity counters and optional bounded reliability findings."""
    integrity: dict[str, Any] = {
        "notes_count": scan.notes_count,
        "id_mismatches": len(scan.id_violations),
        "broken_wikilinks": len(scan.broken_wikilinks),
        "broken_wikilinks_misdirected": len(scan.misdirected_wikilinks),
        "mixed_eol_notes": len(scan.mixed_eol_notes),
        "supersedes_cycles": len(scan.supersedes_cycles),
        "frontmatter_parse_errors": len(scan.parse_errors),
        "detail": detail,
    }
    if detail == "full":
        integrity["findings"] = _build_findings(scan, limit=limit, redact=redact or _unredacted)
    return integrity


def _unredacted(value: str) -> str:
    return value


def _build_findings(
    scan: ReliabilityScan, *, limit: int, redact: Callable[[str], str]
) -> dict[str, Any]:
    """Return findings in deterministic severity order within one global budget."""
    total = (
        len(scan.parse_errors)
        + len(scan.id_violations)
        + len(scan.supersedes_cycles)
        + len(scan.mixed_eol_notes)
        + len(scan.broken_wikilinks)
    )
    remaining = limit
    violations: list[dict[str, Any]] = []
    flagged_paths: dict[str, list[str]] = {
        "mixed_eol_notes": [],
        "frontmatter_parse_errors": [],
    }

    parse_errors = scan.parse_errors[:remaining]
    flagged_paths["frontmatter_parse_errors"].extend(
        sanitize_metadata_value(redact(value)) for value in parse_errors
    )
    remaining -= len(parse_errors)

    remaining = _append_violations(violations, scan.id_violations, remaining, redact)
    remaining = _append_violations(violations, scan.supersedes_cycles, remaining, redact)

    mixed_eol_notes = scan.mixed_eol_notes[:remaining]
    flagged_paths["mixed_eol_notes"].extend(mixed_eol_notes)
    remaining -= len(mixed_eol_notes)

    remaining = _append_violations(violations, scan.broken_wikilinks, remaining, redact)
    returned = limit - remaining
    return {
        "violations": violations,
        "flagged_paths": flagged_paths,
        "total": total,
        "returned": returned,
        "limit_applied": limit,
        "truncated": returned < total,
    }


def _append_violations(
    destination: list[dict[str, Any]],
    source: tuple[ReliabilityViolation, ...],
    remaining: int,
    redact: Callable[[str], str],
) -> int:
    """Append sanitized violations without exceeding the remaining budget."""
    selected = source[:remaining]
    destination.extend(_serialize_violation(item, redact) for item in selected)
    return remaining - len(selected)


def _serialize_violation(
    violation: ReliabilityViolation, redact: Callable[[str], str]
) -> dict[str, Any]:
    """Sanitize display values while preserving address and baseline identities.

    ``rel_path`` remains byte-for-byte addressable. ``fingerprint`` remains the
    opaque hash of the raw key and is not recomputable from the sanitized key.
    Display values are redacted like every other read before being sanitized.
    """
    payload = violation.to_dict()
    payload["key"] = sanitize_metadata_value(redact(violation.key))
    if violation.target is not None:
        payload["target"] = sanitize_metadata_value(redact(violation.target))
    if violation.details:
        payload["details"] = sanitize_payload_strings(
            {name: redact(value) for name, value in violation.details}
        )
    return payload


def vault_checksum(content_hashes: dict[str, str]) -> str:
    """Hash sorted relative paths and byte-exact note content hashes."""
    digest = hashlib.sha256()
    for rel_path, content_hash in sorted(content_hashes.items()):
        digest.update(rel_path.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(content_hash.encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def index_generation(indexed: dict[str, tuple[str, str]]) -> str:
    """Hash the exact indexed path, identity, and content-hash rows."""
    return index_generation_hash(indexed)


def _staleness_seconds(
    *,
    exact: bool,
    last_reindex: datetime | None,
    mtimes_ns: list[int],
) -> float | None:
    if exact:
        return 0.0
    if last_reindex is None or not mtimes_ns:
        return None
    normalized = (
        last_reindex.replace(tzinfo=UTC)
        if last_reindex.tzinfo is None
        else last_reindex.astimezone(UTC)
    )
    newest_live = datetime.fromtimestamp(max(mtimes_ns) / 1_000_000_000, tz=UTC)
    return round(max(0.0, (newest_live - normalized).total_seconds()), 6)


def _load_reliability_evidence() -> dict[str, dict[str, str]]:
    raw = resources.files("datacron").joinpath(_EVIDENCE_RESOURCE).read_text(encoding="ascii")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("reliability evidence must be a JSON object")
    invariants = payload.get("invariants")
    expected = {f"I{index}" for index in range(1, 16)}
    if not isinstance(invariants, dict) or set(invariants) != expected:
        raise ValueError("reliability evidence must define exactly I1 through I15")
    if any(status not in _VALID_INVARIANT_STATUSES for status in invariants.values()):
        raise ValueError("reliability evidence contains an invalid invariant status")
    scope_notes = payload.get("scope_notes", {})
    if not isinstance(scope_notes, dict):
        raise ValueError("reliability evidence scope_notes must be an object")
    return {
        "invariants": {str(key): str(value) for key, value in invariants.items()},
        "scope_notes": {str(key): str(value) for key, value in scope_notes.items()},
    }
