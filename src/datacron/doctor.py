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
"""Pure read-only vault and environment diagnostics for ``datacron doctor``."""

from __future__ import annotations

import asyncio
import hashlib
import platform
import shutil
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import ValidationError

from datacron import __version__
from datacron.core.config import Settings, VaultConfig, get_settings, load_vault_config
from datacron.core.paths import (
    effective_extra_read_vaults,
    effective_memory_root,
    is_within,
    sidecar_index_db,
    sidecar_vault_config,
)
from datacron.core.policy import (
    SystemPolicyError,
    default_system_policy_path,
    load_system_policy,
    resolve_system_policy_path,
)
from datacron.core.runbook_scope import RunbookScopeError, runbook_vault_folder
from datacron.core.security import SecretRedactor
from datacron.core.vault import build_configured_reader
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.installers.protocol import PROTOCOL_ALL, ProtocolInstallError
from datacron.installers.protocol_status import protocol_status
from datacron.reliability import scan_vault_read_only
from datacron.stats import compute_vault_stats_async

__all__ = [
    "SUPPORT_BUNDLE_SCHEMA",
    "DoctorCheck",
    "DoctorReport",
    "DoctorStatus",
    "build_support_bundle",
    "build_support_bundle_async",
    "run_doctor",
    "run_doctor_async",
]

SUPPORT_BUNDLE_SCHEMA: Final[str] = "datacron-support-bundle-v1"
_PATH_HASH_KEYS: Final[frozenset[str]] = frozenset(
    {"vault_root", "memory_root", "config_path", "db_path", "policy_path", "ripgrep_path"}
)
_PATH_LIST_HASH_KEYS: Final[frozenset[str]] = frozenset({"write_paths", "allowed_write_roots"})
_ACTOR_MAP_KEYS: Final[frozenset[str]] = frozenset({"operations_by_actor"})
_HASH_PREFIX_CHARS: Final[int] = 12

DoctorStatus = Literal["ok", "warn", "error"]
_STATUS_ORDER: Final[dict[DoctorStatus, int]] = {"ok": 0, "warn": 1, "error": 2}


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    """Single read-only check emitted by :func:`run_doctor`."""

    name: str
    status: DoctorStatus
    summary: str
    remediation: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "summary": self.summary,
        }
        if self.remediation is not None:
            payload["remediation"] = self.remediation
        if self.details:
            payload["details"] = dict(self.details)
        return payload


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Structured outcome of running :func:`run_doctor` against one vault."""

    version: str
    vault_root: str
    overall: DoctorStatus
    checks: tuple[DoctorCheck, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "vault_root": self.vault_root,
            "overall": self.overall,
            "checks": [check.to_dict() for check in self.checks],
        }


async def _check_vault_directory(vault_root: Path, settings: Settings) -> DoctorCheck:
    if not vault_root.is_dir():
        return DoctorCheck(
            name="vault_directory",
            status="error",
            summary=f"Vault directory does not exist: {vault_root}",
            remediation="Pass --vault <path> pointing to an existing Markdown vault folder.",
            details={"exists": False},
        )
    try:
        reader = build_configured_reader(vault_root, read_only=True, settings=settings)
        notes = await reader.stat_notes()
    except (OSError, ValueError, ValidationError, yaml.YAMLError) as exc:
        return DoctorCheck(
            name="vault_directory",
            status="error",
            summary=f"Vault could not be enumerated: {exc}",
            remediation="Inspect .datacron/VAULT.yaml and vault directory permissions.",
            details={"exists": True},
        )
    return DoctorCheck(
        name="vault_directory",
        status="ok",
        summary=f"Vault readable ({len(notes)} admitted Markdown notes).",
        details={"exists": True, "note_count": len(notes)},
    )


def _check_vault_config(
    vault_root: Path, settings: Settings
) -> tuple[DoctorCheck, VaultConfig | None]:
    cfg_path = sidecar_vault_config(vault_root, settings=settings)
    if not cfg_path.exists():
        return (
            DoctorCheck(
                name="vault_config",
                status="warn",
                summary="VAULT.yaml is absent (zero-convention mode active).",
                remediation="Run `datacron init` if you want organization rules or review windows.",
                details={"config_path": str(cfg_path), "initialized": False},
            ),
            None,
        )
    try:
        loaded = load_vault_config(cfg_path)
    except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError) as exc:
        return (
            DoctorCheck(
                name="vault_config",
                status="error",
                summary=f"VAULT.yaml failed to load: {exc}",
                remediation="Repair .datacron/VAULT.yaml or inspect with `datacron config get`.",
                details={"config_path": str(cfg_path), "initialized": True},
            ),
            None,
        )
    vault_id = loaded.vault_id if loaded is not None else None
    return (
        DoctorCheck(
            name="vault_config",
            status="ok",
            summary="VAULT.yaml loaded cleanly.",
            details={"config_path": str(cfg_path), "initialized": True, "vault_id": vault_id},
        ),
        loaded,
    )


async def _read_index_count(db_path: Path) -> int:
    store = SQLiteFTS5Store()
    await store.open(db_path, read_only=True)
    try:
        rows = await store.list_indexed_notes_with_mtime()
        return len(rows)
    finally:
        await store.close()


async def _check_search_index(vault_root: Path, settings: Settings) -> DoctorCheck:
    db_path = sidecar_index_db(vault_root, settings=settings)
    if not db_path.is_file():
        return DoctorCheck(
            name="search_index",
            status="warn",
            summary="Search index has not been built yet.",
            remediation="Run `datacron index` to create the FTS5 index.",
            details={"db_path": str(db_path), "present": False},
        )
    try:
        count = await _read_index_count(db_path)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        return DoctorCheck(
            name="search_index",
            status="error",
            summary=f"Search index could not be read: {exc}",
            remediation="Run `datacron reindex` to rebuild the SQLite index.",
            details={"db_path": str(db_path), "present": True},
        )
    return DoctorCheck(
        name="search_index",
        status="ok",
        summary=f"Search index readable ({count} indexed notes).",
        details={"db_path": str(db_path), "present": True, "indexed_notes": count},
    )


def _check_write_boundary(
    vault_root: Path,
    settings: Settings,
    memory_root: Path | None,
    extra_vaults: dict[str, Path],
) -> DoctorCheck:
    if settings.read_only:
        return DoctorCheck(
            name="write_boundary",
            status="ok",
            summary="Certified read-only mode is active.",
            details={"read_only": True, "write_paths": []},
        )
    resolved_writes = [item.expanduser().resolve() for item in settings.write_paths]
    confined = [
        str(path)
        for path in resolved_writes
        if is_within(path, vault_root) or (memory_root is not None and is_within(path, memory_root))
    ]
    runbook_folder: str | None = None
    if settings.runbook_vault is not None:
        try:
            runbook_folder = runbook_vault_folder(
                vault_root,
                settings.runbook_vault,
                memory_root=memory_root,
                extra_read_vaults=extra_vaults,
            )
        except RunbookScopeError as exc:
            return DoctorCheck(
                name="write_boundary",
                status="error",
                summary=f"Runbook write boundary is misconfigured: {exc}",
                remediation=(
                    "Point DATACRON_RUNBOOK_VAULT inside the vault outside masked prefixes."
                ),
                details={"read_only": False, "write_paths": confined},
            )
    if not confined and runbook_folder is None:
        return DoctorCheck(
            name="write_boundary",
            status="warn",
            summary="No confined directory configured in DATACRON_WRITE_PATHS (writes blocked).",
            remediation="Run `datacron setup --enable-write` or use `--read-only`.",
            details={"read_only": False, "write_paths": []},
        )
    return DoctorCheck(
        name="write_boundary",
        status="ok",
        summary=f"Write boundary confined to {len(confined)} path(s).",
        details={
            "read_only": False,
            "write_paths": confined,
            "runbook_folder": runbook_folder,
        },
    )


def _check_durability_and_regex(settings: Settings) -> DoctorCheck:
    rg_bin = shutil.which(settings.ripgrep_path)
    if rg_bin is None:
        return DoctorCheck(
            name="durability_and_regex",
            status="warn",
            summary=(
                f"Durability={settings.durability}; ripgrep binary not found "
                "(Python fallback active)."
            ),
            remediation="Install ripgrep (`rg`) on PATH for fast `search_regex` queries.",
            details={"durability": settings.durability, "ripgrep_path": None},
        )
    return DoctorCheck(
        name="durability_and_regex",
        status="ok",
        summary=f"Durability={settings.durability}; ripgrep available at {rg_bin}.",
        details={"durability": settings.durability, "ripgrep_path": rg_bin},
    )


def _check_client_protocols(clients: Sequence[str] | None) -> DoctorCheck:
    targets = list(clients) if clients is not None else [PROTOCOL_ALL]
    rows: list[dict[str, Any]] = []
    try:
        for target in targets:
            rows.extend(protocol_status(target)["clients"])
    except (ProtocolInstallError, OSError, ValueError) as exc:
        return DoctorCheck(
            name="client_protocols",
            status="warn",
            summary=f"Unable to inspect client instructions: {exc}",
            remediation="Run `datacron protocol status` to inspect individual clients.",
        )
    outdated = [row["client"] for row in rows if row.get("distribution") == "outdated"]
    current = [row["client"] for row in rows if row.get("distribution") == "current"]
    if outdated:
        return DoctorCheck(
            name="client_protocols",
            status="warn",
            summary=f"Outdated memory protocol in: {', '.join(outdated)}.",
            remediation="Run `datacron protocol install --client all` to refresh instructions.",
            details={"current": current, "outdated": outdated},
        )
    return DoctorCheck(
        name="client_protocols",
        status="ok",
        summary=f"Client protocol instructions checked ({len(current)} current).",
        details={"current": current, "outdated": []},
    )


def _check_health_scan(
    vault_root: Path,
    memory_root: Path | None,
    extra_vaults: dict[str, Path],
) -> DoctorCheck:
    if not vault_root.is_dir():
        return DoctorCheck(
            name="health_scan",
            status="error",
            summary="Skipped reliability scan because vault directory is missing.",
        )
    try:
        scan = scan_vault_read_only(
            vault_root,
            memory_root=memory_root,
            extra_read_vaults=extra_vaults,
        )
    except (OSError, ValueError, ValidationError, yaml.YAMLError) as exc:
        return DoctorCheck(
            name="health_scan",
            status="error",
            summary=f"Reliability scan failed: {exc}",
            remediation="Fix VAULT.yaml or unreadable vault files and re-run `datacron doctor`.",
        )
    issues = (
        len(scan.id_violations)
        + len(scan.misdirected_wikilinks)
        + len(scan.supersedes_cycles)
        + len(scan.parse_errors)
        + len(scan.mixed_eol_notes)
    )
    details = {
        "notes_count": scan.notes_count,
        "id_violations": len(scan.id_violations),
        "misdirected_wikilinks": len(scan.misdirected_wikilinks),
        "supersedes_cycles": len(scan.supersedes_cycles),
        "parse_errors": len(scan.parse_errors),
        "mixed_eol_notes": len(scan.mixed_eol_notes),
    }
    if issues > 0:
        return DoctorCheck(
            name="health_scan",
            status="warn",
            summary=f"Reliability scan found {issues} issue(s) across {scan.notes_count} notes.",
            remediation="Run `get_health(detail='full')` from MCP or fix frontmatter/links.",
            details=details,
        )
    return DoctorCheck(
        name="health_scan",
        status="ok",
        summary=f"Reliability scan clean ({scan.notes_count} admitted notes).",
        details=details,
    )


def _check_system_policy() -> DoctorCheck:
    try:
        policy_path, policy = load_system_policy()
    except SystemPolicyError as exc:
        return DoctorCheck(
            name="system_policy",
            status="error",
            summary=f"Locked system policy failed to load: {exc}",
            remediation="Repair or verify the enterprise policy.yaml file and permissions.",
            details={"active": False, "valid": False},
        )
    if policy is None:
        return DoctorCheck(
            name="system_policy",
            status="ok",
            summary="No locked system policy file active.",
            details={"active": False, "policy_path": str(policy_path)},
        )
    return DoctorCheck(
        name="system_policy",
        status="ok",
        summary=f"Locked system policy active ({policy_path}).",
        details={
            "active": True,
            "policy_path": str(policy_path),
            "enforced": policy.enforced_summary(),
        },
    )


async def run_doctor_async(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    clients: Sequence[str] | None = None,
) -> DoctorReport:
    """Inspect a Datacron vault and client environment strictly read-only."""
    resolved_vault = vault_root.expanduser().resolve()
    active = settings or get_settings()
    memory_root = effective_memory_root(resolved_vault, settings=active)
    extra_vaults = effective_extra_read_vaults(resolved_vault, settings=active)

    vault_check = await _check_vault_directory(resolved_vault, active)
    cfg_check, _cfg = _check_vault_config(resolved_vault, active)
    index_check = await _check_search_index(resolved_vault, active)
    write_check = _check_write_boundary(resolved_vault, active, memory_root, extra_vaults)
    runtime_check = _check_durability_and_regex(active)
    policy_check = _check_system_policy()
    protocol_check = _check_client_protocols(clients)
    health_check = await asyncio.to_thread(
        _check_health_scan, resolved_vault, memory_root, extra_vaults
    )

    checks = (
        vault_check,
        cfg_check,
        index_check,
        write_check,
        runtime_check,
        policy_check,
        protocol_check,
        health_check,
    )
    overall = max(checks, key=lambda item: _STATUS_ORDER[item.status]).status
    return DoctorReport(
        version=__version__,
        vault_root=str(resolved_vault),
        overall=overall,
        checks=checks,
    )


def run_doctor(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    clients: Sequence[str] | None = None,
) -> DoctorReport:
    """Synchronous wrapper around :func:`run_doctor_async`."""
    return asyncio.run(run_doctor_async(vault_root, settings=settings, clients=clients))


def _hash_path_value(raw: str) -> str:
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:_HASH_PREFIX_CHARS]
    return f"<path:{digest}>"


def _hash_actor_value(raw: str) -> str:
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:_HASH_PREFIX_CHARS]
    return f"<actor:{digest}>"


def _scrub_roots(text: str, replacements: Sequence[tuple[str, str]]) -> str:
    cleaned = text
    for raw_root, tag in replacements:
        if raw_root:
            cleaned = cleaned.replace(raw_root, tag)
    return cleaned


def _anonymize_value(
    value: Any,
    *,
    replacements: Sequence[tuple[str, str]],
    key_name: str = "",
) -> Any:
    if isinstance(value, str):
        if key_name in _PATH_HASH_KEYS and value:
            return _hash_path_value(value)
        return _scrub_roots(value, replacements)
    if isinstance(value, list):
        if key_name in _PATH_LIST_HASH_KEYS:
            return [
                _hash_path_value(item) if isinstance(item, str) and item else item for item in value
            ]
        return [_anonymize_value(item, replacements=replacements) for item in value]
    if isinstance(value, dict):
        return {
            (_hash_actor_value(str(key)) if key_name in _ACTOR_MAP_KEYS else key): (
                item
                if key_name in _ACTOR_MAP_KEYS
                else _anonymize_value(item, replacements=replacements, key_name=str(key))
            )
            for key, item in value.items()
        }
    return value


async def build_support_bundle_async(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    clients: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Assemble an anonymized, content-free JSON diagnostic bundle for support."""
    resolved_vault = vault_root.expanduser().resolve()
    active = settings or get_settings()
    memory_root = effective_memory_root(resolved_vault, settings=active)
    extra_vaults = effective_extra_read_vaults(resolved_vault, settings=active)

    doctor_report = await run_doctor_async(resolved_vault, settings=active, clients=clients)
    stats_report = await compute_vault_stats_async(resolved_vault, settings=active)

    replacements_list: list[tuple[str, str]] = [
        (str(resolved_vault), "<vault>"),
        (resolved_vault.as_posix(), "<vault>"),
        (str(Path.home().resolve()), "<home>"),
        (Path.home().resolve().as_posix(), "<home>"),
    ]
    if memory_root is not None:
        replacements_list.extend(
            [(str(memory_root), "<memory>"), (memory_root.as_posix(), "<memory>")]
        )
    for prefix, extra_root in extra_vaults.items():
        tag = f"<extra_vault:{prefix}>"
        replacements_list.extend([(str(extra_root), tag), (extra_root.as_posix(), tag)])
    for check in doctor_report.checks:
        for detail_key in ("policy_path", "ripgrep_path"):
            raw_val = check.details.get(detail_key)
            if isinstance(raw_val, str) and raw_val:
                hashed = _hash_path_value(raw_val)
                replacements_list.extend([(raw_val, hashed), (Path(raw_val).as_posix(), hashed)])
    for candidate_path in (
        resolve_system_policy_path()[0],
        default_system_policy_path(),
    ):
        raw_str = str(candidate_path)
        hashed = _hash_path_value(raw_str)
        replacements_list.extend([(raw_str, hashed), (candidate_path.as_posix(), hashed)])
    if active.ripgrep_path and active.ripgrep_path != "rg":
        hashed_rg = _hash_path_value(active.ripgrep_path)
        replacements_list.extend(
            [(active.ripgrep_path, hashed_rg), (Path(active.ripgrep_path).as_posix(), hashed_rg)]
        )
    replacements_list.sort(key=lambda pair: len(pair[0]), reverse=True)

    raw_bundle: dict[str, Any] = {
        "schema": SUPPORT_BUNDLE_SCHEMA,
        "generated_at": datetime.now(tz=UTC).isoformat(),
        "version": __version__,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "python_version": platform.python_version(),
        },
        "doctor": doctor_report.to_dict(),
        "stats": stats_report.to_dict(),
    }
    anonymized = _anonymize_value(raw_bundle, replacements=replacements_list)
    redacted = SecretRedactor.from_settings(active).redact_value(anonymized)
    return dict(redacted) if isinstance(redacted, dict) else raw_bundle


def build_support_bundle(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    clients: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Synchronous wrapper around :func:`build_support_bundle_async`."""
    return asyncio.run(build_support_bundle_async(vault_root, settings=settings, clients=clients))
