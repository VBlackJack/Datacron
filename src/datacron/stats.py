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
"""Pure read-only local adoption, freshness, and audit statistics."""

from __future__ import annotations

import asyncio
import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from datacron import __version__
from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    DEFAULT_HISTORY_MODE,
    DEFAULT_HISTORY_RETENTION_DAYS,
    MEMORY_SUBFOLDER_NAME,
    OPLOG_DIR_NAME,
    RUNBOOKS_SUBFOLDER_NAME,
    SIDECAR_DIR_NAME,
    OrganizationConfig,
    Settings,
    VaultConfig,
    get_settings,
    load_vault_config,
)
from datacron.core.durability import single_attempt_reads
from datacron.core.frontmatter import FrontmatterError
from datacron.core.logger import get_logger
from datacron.core.operation_log import OperationJournal, OperationLogError
from datacron.core.paths import (
    PathConfinementError,
    effective_extra_read_vaults,
    effective_memory_root,
    sidecar_index_db,
    sidecar_vault_config,
)
from datacron.core.policy import SystemPolicyError, load_system_policy
from datacron.core.runbook_scope import RunbookScopeError, runbook_vault_folder
from datacron.core.scope import NoteAdmissionPolicy, SingleTenantVaultScope, admits_note_path
from datacron.core.vault import SKIPPED_FOLDERS, build_configured_reader
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.organization.freshness import (
    FreshnessStatus,
    assess_freshness,
    declares_review_windows,
    utc_today,
)

__all__ = [
    "AuditActivityStats",
    "FreshnessBreakdown",
    "VaultStatsReport",
    "compute_vault_stats",
    "compute_vault_stats_async",
]

_LOGGER = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class FreshnessBreakdown:
    """Count of admitted notes grouped by freshness assessment status."""

    review_windows_configured: bool = False
    fresh: int = 0
    stale: int = 0
    unverified: int = 0
    invalid: int = 0
    not_governed: int = 0


@dataclass(frozen=True, slots=True)
class AuditActivityStats:
    """Aggregated operation-journal activity without note bodies or secrets."""

    total_operations: int = 0
    unique_notes_modified: int = 0
    operations_by_op: dict[str, int] = field(default_factory=dict)
    operations_by_tool: dict[str, int] = field(default_factory=dict)
    operations_by_actor: dict[str, int] = field(default_factory=dict)
    earliest_operation: str | None = None
    latest_operation: str | None = None
    chain_verified: bool = True
    journal_error: str | None = None


@dataclass(frozen=True, slots=True)
class VaultStatsReport:
    """Structured local adoption and governance report for ``datacron stats``."""

    version: str
    vault_root: str
    memory_root: str | None
    dual_vault: bool
    read_only: bool
    secret_redaction: str
    durability: str
    tool_profile: str
    system_policy_active: bool
    vault_config_present: bool
    total_notes: int
    docs_notes: int
    memory_notes: int
    runbook_notes: int
    parse_errors: int
    index_present: bool
    indexed_notes: int
    chunk_count: int
    freshness: FreshnessBreakdown
    audit: AuditActivityStats
    vault_config_valid: bool = True
    index_error: str | None = None
    runbook_scope_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report to a JSON-compatible dictionary."""
        return asdict(self)


def _load_vault_config_safe(cfg_path: Path) -> tuple[bool, bool, VaultConfig | None]:
    if not cfg_path.is_file():
        return False, True, None
    try:
        return True, True, load_vault_config(cfg_path)
    except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError):
        return True, False, None


def _resolve_runbook_prefix(
    vault_root: Path,
    settings: Settings,
    memory_root: Path | None,
) -> tuple[str, str | None]:
    extra_vaults = effective_extra_read_vaults(vault_root, settings=settings)
    if settings.runbook_vault is not None:
        try:
            folder = runbook_vault_folder(
                vault_root,
                settings.runbook_vault,
                memory_root=memory_root,
                extra_read_vaults=extra_vaults,
            )
            cleaned = folder.strip("/")
            return (f"{cleaned}/" if cleaned else ""), None
        # A runbook vault of a locked disk is one more folder that cannot be used.
        except (RunbookScopeError, OSError) as exc:
            _LOGGER.warning("Runbook scope error while collecting vault stats: %s", exc)
            return f"{RUNBOOKS_SUBFOLDER_NAME}/", str(exc)
    return f"{RUNBOOKS_SUBFOLDER_NAME}/", None


async def _scan_notes_stats(
    vault_root: Path,
    settings: Settings,
    *,
    admission_policy: NoteAdmissionPolicy | None = None,
    org_cfg: OrganizationConfig | None,
    ref_day: date,
    runbook_prefix: str,
    prefetched_note_entries: Mapping[str, tuple[Path, int]] | None = None,
) -> tuple[int, int, int, int, int, FreshnessBreakdown]:
    if not vault_root.is_dir():
        return 0, 0, 0, 0, 0, FreshnessBreakdown()
    reader = build_configured_reader(
        vault_root,
        read_only=True,
        settings=settings,
        admission_policy=admission_policy,
    )
    note_entries = (
        prefetched_note_entries
        if prefetched_note_entries is not None
        else await reader.stat_notes()
    )
    total_notes = len(note_entries)
    fold_case = filesystem_folds_case(vault_root)
    memory_prefix = f"{MEMORY_SUBFOLDER_NAME}/"
    mem_cmp = memory_prefix.casefold() if fold_case else memory_prefix
    rb_cmp = runbook_prefix.casefold() if fold_case else runbook_prefix
    memory_notes = 0
    runbook_notes = 0
    parse_errors = 0
    counts: Counter[FreshnessStatus] = Counter()
    review_windows = declares_review_windows(org_cfg)

    with single_attempt_reads():
        for rel_path, (abs_path, _mtime_ns) in sorted(note_entries.items()):
            normalized_rel = rel_path.replace("\\", "/")
            cmp_rel = normalized_rel.casefold() if fold_case else normalized_rel
            if cmp_rel.startswith(mem_cmp):
                memory_notes += 1
            elif rb_cmp == "" or cmp_rel.startswith(rb_cmp):
                runbook_notes += 1
            if not review_windows:
                continue
            try:
                note = await reader.read_note(abs_path)
            except (OSError, UnicodeDecodeError, FrontmatterError, ValueError):
                parse_errors += 1
                continue
            verdict = assess_freshness(
                note.tags,
                note.frontmatter,
                org_cfg,
                today=ref_day,
                rel_path=normalized_rel,
                fold_case=fold_case,
            )
            counts[verdict.status] += 1

    docs_notes = max(total_notes - memory_notes - runbook_notes, 0)
    freshness = FreshnessBreakdown(
        review_windows_configured=review_windows,
        fresh=counts[FreshnessStatus.FRESH],
        stale=counts[FreshnessStatus.STALE],
        unverified=counts[FreshnessStatus.UNVERIFIED],
        invalid=counts[FreshnessStatus.INVALID],
        not_governed=(counts[FreshnessStatus.NOT_GOVERNED] if review_windows else total_notes),
    )
    return total_notes, docs_notes, memory_notes, runbook_notes, parse_errors, freshness


async def _read_index_stats(db_path: Path) -> tuple[bool, int, int, str | None]:
    if not db_path.is_file():
        return False, 0, 0, None
    store = SQLiteFTS5Store()
    try:
        await store.open(db_path, read_only=True)
        index_stats = await store.stats()
        return True, index_stats.note_count, index_stats.chunk_count, None
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        return True, 0, 0, type(exc).__name__
    finally:
        await store.close()


def _record_admitted(scope: SingleTenantVaultScope, rel_path: str) -> bool:
    if not rel_path or not rel_path.casefold().endswith(".md"):
        return True
    try:
        return admits_note_path(scope, rel_path)
    except PathConfinementError:
        return False


def _read_audit_stats(
    storage_root: Path,
    scope: SingleTenantVaultScope,
) -> AuditActivityStats:
    oplog_dir = storage_root / SIDECAR_DIR_NAME / OPLOG_DIR_NAME
    if not oplog_dir.is_dir():
        return AuditActivityStats()
    journal = OperationJournal(
        storage_root,
        retention_days=DEFAULT_HISTORY_RETENTION_DAYS,
        history_mode=DEFAULT_HISTORY_MODE,
    )
    try:
        records, chain_verified = journal.read_records_with_status(allow_migration=False)
    except (OSError, OperationLogError, ValueError) as exc:
        return AuditActivityStats(chain_verified=False, journal_error=str(exc))

    admitted_records = [rec for rec in records if _record_admitted(scope, rec.rel_path)]
    op_counts = dict(sorted(Counter(rec.op for rec in admitted_records).items()))
    tool_counts = dict(sorted(Counter(rec.tool for rec in admitted_records).items()))
    actor_counts = dict(sorted(Counter(rec.actor for rec in admitted_records).items()))
    unique_notes = len({rec.rel_path for rec in admitted_records if rec.rel_path})
    earliest = min((rec.timestamp for rec in admitted_records), default=None)
    latest = max((rec.timestamp for rec in admitted_records), default=None)
    return AuditActivityStats(
        total_operations=len(admitted_records),
        unique_notes_modified=unique_notes,
        operations_by_op=op_counts,
        operations_by_tool=tool_counts,
        operations_by_actor=actor_counts,
        earliest_operation=earliest,
        latest_operation=latest,
        chain_verified=chain_verified,
        journal_error=None,
    )


def _system_policy_active() -> bool:
    try:
        _path, policy = load_system_policy()
    except SystemPolicyError:
        return True
    return policy is not None


async def compute_vault_stats_async(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    today: date | None = None,
    prefetched_note_entries: Mapping[str, tuple[Path, int]] | None = None,
) -> VaultStatsReport:
    """Collect local vault adoption, freshness, and audit metrics strictly read-only."""
    resolved_vault = vault_root.expanduser().resolve()
    active = settings or get_settings()
    memory_root = effective_memory_root(resolved_vault, settings=active)
    dual_vault = memory_root is not None and memory_root != resolved_vault
    storage_root = memory_root if dual_vault and memory_root is not None else resolved_vault

    cfg_path = sidecar_vault_config(resolved_vault, settings=active)
    cfg_present, cfg_valid, vault_cfg = _load_vault_config_safe(cfg_path)
    org_cfg = vault_cfg.organization if vault_cfg is not None else None
    runbook_prefix, runbook_scope_error = _resolve_runbook_prefix(
        resolved_vault, active, memory_root
    )
    admission_policy = NoteAdmissionPolicy(
        excluded_folders=SKIPPED_FOLDERS
        | (frozenset(vault_cfg.excluded_folders) if vault_cfg is not None else frozenset()),
        excluded_files=(
            frozenset(vault_cfg.excluded_files) if vault_cfg is not None else frozenset()
        ),
    )
    scope = SingleTenantVaultScope(resolved_vault, active, admission_policy)

    (
        total_notes,
        docs_notes,
        memory_notes,
        runbook_notes,
        parse_errors,
        freshness,
    ) = await _scan_notes_stats(
        resolved_vault,
        active,
        admission_policy=admission_policy,
        org_cfg=org_cfg,
        ref_day=today or utc_today(),
        runbook_prefix=runbook_prefix,
        prefetched_note_entries=prefetched_note_entries,
    )
    index_present, indexed_notes, chunk_count, index_error = await _read_index_stats(
        sidecar_index_db(resolved_vault, settings=active)
    )
    audit = await asyncio.to_thread(_read_audit_stats, storage_root, scope)

    return VaultStatsReport(
        version=__version__,
        vault_root=str(resolved_vault),
        memory_root=str(memory_root) if memory_root is not None else None,
        dual_vault=dual_vault,
        read_only=active.read_only,
        secret_redaction=active.redact_secrets,
        durability=active.durability,
        tool_profile=active.tool_profile,
        system_policy_active=_system_policy_active(),
        vault_config_present=cfg_present,
        total_notes=total_notes,
        docs_notes=docs_notes,
        memory_notes=memory_notes,
        runbook_notes=runbook_notes,
        parse_errors=parse_errors,
        index_present=index_present,
        indexed_notes=indexed_notes,
        chunk_count=chunk_count,
        freshness=freshness,
        audit=audit,
        vault_config_valid=cfg_valid,
        index_error=index_error,
        runbook_scope_error=runbook_scope_error,
    )


def compute_vault_stats(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    today: date | None = None,
) -> VaultStatsReport:
    """Synchronous wrapper around :func:`compute_vault_stats_async`."""
    return asyncio.run(compute_vault_stats_async(vault_root, settings=settings, today=today))
