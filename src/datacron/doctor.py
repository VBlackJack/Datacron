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
import hmac
import os
import platform
import re
import secrets
import shutil
import sqlite3
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import ValidationError

from datacron import __version__
from datacron.backup import BackupError, printable
from datacron.backup.status import describe_emptied, describe_last_error
from datacron.backup_health import configure_command, find_profile, read_backup_health
from datacron.config_contract import (
    VaultConfigSnapshot,
    holds_ineffective_read_only,
    read_vault_config_snapshot,
)
from datacron.core.config import (
    DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    RUNBOOKS_SUBFOLDER_NAME,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    RootTopologyError,
    RunbooksConfig,
    Settings,
    VaultConfig,
    get_settings,
    load_vault_config,
    validate_root_topology,
)
from datacron.core.durability import UnexpectedRecoveryEntryError, is_os_metadata_file
from datacron.core.error_text import describe_config_error
from datacron.core.operation_log import OperationJournal, OperationLogError
from datacron.core.paths import (
    effective_extra_read_vaults,
    effective_memory_root,
    sidecar_dir,
    sidecar_index_db,
    sidecar_vault_config,
)
from datacron.core.policy import (
    SystemPolicyError,
    default_system_policy_path,
    is_surely_within,
    load_system_policy,
    resolve_or_keep_spelling,
    resolve_system_policy_path,
)
from datacron.core.runbook_scope import (
    RunbookScopeError,
    default_runbook_vault,
    resolve_runbook_domains,
    runbook_vault_folder,
)
from datacron.core.security import SecretRedactor
from datacron.core.sqlite_uri import read_only_uri
from datacron.core.vault import build_configured_reader
from datacron.i18n import DEFAULT_LOCALE, t
from datacron.indexing.fts5_store import SQLiteFTS5Store, is_index_busy, is_index_unreadable
from datacron.indexing.ripgrep import effective_ripgrep_path
from datacron.installers.protocol import PROTOCOL_ALL, ProtocolInstallError
from datacron.installers.protocol_status import protocol_status
from datacron.reliability import scan_vault_read_only
from datacron.setup_wizard import (
    RegisteredClientEntries,
    RegisteredClientEntry,
    registered_client_entries,
)
from datacron.stats import compute_vault_stats_async

__all__ = [
    "SUPPORT_BUNDLE_SCHEMA",
    "DoctorCheck",
    "DoctorReport",
    "DoctorStatus",
    "build_support_bundle",
    "build_support_bundle_async",
    "ineffective_read_only_line",
    "run_doctor",
    "run_doctor_async",
]

SUPPORT_BUNDLE_SCHEMA: Final[str] = "datacron-support-bundle-v1"
# First SQLite version whose quick_check takes a table name.
_QUICK_CHECK_TABLE_VERSION: Final[tuple[int, int, int]] = (3, 33, 0)
# From this version on, quick_check also checks the content of a full-text table.
_QUICK_CHECK_FTS_VERSION: Final[tuple[int, int, int]] = (3, 44, 0)
_WALK_FTS_CREATE_SQL: Final[str] = (
    "CREATE VIRTUAL TABLE temp.fts_walk USING fts5vocab('main', 'chunks_fts', 'row');"
)
_WALK_FTS_READ_SQL: Final[str] = "SELECT COUNT(*) FROM temp.fts_walk;"
# Lines of quick_check that are not exceptions, as SQLite writes them.
_UNVALIDATED_FTS_FINDING: Final[str] = "unable to validate the inverted index"
# The second form, from the list of free pages, gives no error code.
_UNREAD_PAGE_FINDING: Final[re.Pattern[str]] = re.compile(
    r"unable to get the page\. error code=(\d+)|failed to get page \d+"
)
_READ_ONLY_REFUSAL: Final[str] = "attempt to write a readonly database"
_WRITE_SOURCE_ENVIRONMENT: Final[str] = "environment"
_WRITE_SOURCE_CLIENT_CONFIG: Final[str] = "client_config"
_PATH_HASH_KEYS: Final[frozenset[str]] = frozenset(
    {
        "vault_root",
        "memory_root",
        "config_path",
        "db_path",
        "policy_path",
        "ripgrep_path",
        "runbook_folder",
        "runbook_vault",
    }
)
_PATH_LIST_HASH_KEYS: Final[frozenset[str]] = frozenset({"write_paths", "allowed_write_roots"})
_ACTOR_MAP_KEYS: Final[frozenset[str]] = frozenset({"operations_by_actor"})
_VAULT_ID_KEYS: Final[frozenset[str]] = frozenset({"vault_id"})
_HASH_PREFIX_CHARS: Final[int] = 12
_QUOTED_SINGLE_TAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<=')(<(?:vault|memory|runbook_vault|home|extra_vault:[0-9a-f]+)>)([/\\][^'\r\n]+)"
)
_QUOTED_DOUBLE_TAIL_RE: Final[re.Pattern[str]] = re.compile(
    r'(?<=")(<(?:vault|memory|runbook_vault|home|extra_vault:[0-9a-f]+)>)([/\\][^"\r\n]+)'
)
_TRAILING_REL_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"(<(?:vault|memory|runbook_vault|home|extra_vault:[0-9a-f]+)>)([/\\]"
    r"(?:[^\s'\"`,;()\[\]{}<>]"
    r"| (?=(?:[^\s'\"`,;()\[\]{}<>]+ ){0,4}[^\s'\"`,;()\[\]{}<>]*"
    r"(?:[/\\]|\.[A-Za-z0-9]{1,12}(?=[\s'\"`,;()\[\]{}.]|$))))+)"
)

_USER_DIR_FALLBACK_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)|/home/|/Users/)"
    r"[^\\/'\"`\s<>,;:]+",
    re.IGNORECASE,
)
_WINDOWS_DRIVE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z]:[/\\]")
_MIN_USERNAME_SCRUB_CHARS: Final[int] = 3
_USER_TAG: Final[str] = "<user>"
# Account names that are also ordinary words: scrubbing them as bare tokens would destroy the
# readability of the bundle, and path-based replacements already removed them from paths.
_GENERIC_USERNAMES: Final[frozenset[str]] = frozenset(
    {
        "user",
        "users",
        "admin",
        "administrator",
        "root",
        "guest",
        "default",
        "public",
        "owner",
        "test",
    }
)
_SCRUB_TAG_RE: Final[str] = r"<[^<>\s]*>"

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


def _format_error_detail(exc: Exception) -> str:
    if isinstance(exc, (ValueError, yaml.YAMLError)):
        return describe_config_error(exc)
    return str(exc)


async def _check_vault_directory(
    vault_root: Path,
    settings: Settings,
    *,
    locale: str = DEFAULT_LOCALE,
    prefetched_note_entries: Mapping[str, tuple[Path, int]] | None = None,
) -> DoctorCheck:
    if not vault_root.is_dir():
        return DoctorCheck(
            name="vault_directory",
            status="error",
            summary=t("doctor_check.vault_missing_summary", locale=locale, vault_root=vault_root),
            remediation=t("doctor_check.vault_missing_fix", locale=locale),
            details={"exists": False},
        )
    try:
        notes = (
            prefetched_note_entries
            if prefetched_note_entries is not None
            else await build_configured_reader(
                vault_root, read_only=True, settings=settings
            ).stat_notes()
        )
    except (OSError, ValueError, ValidationError, yaml.YAMLError) as exc:
        return DoctorCheck(
            name="vault_directory",
            status="error",
            summary=t(
                "doctor_check.vault_unreadable_summary",
                locale=locale,
                detail=_format_error_detail(exc),
            ),
            remediation=t("doctor_check.vault_unreadable_fix", locale=locale),
            details={"exists": True},
        )
    return DoctorCheck(
        name="vault_directory",
        status="ok",
        summary=t("doctor_check.vault_ok_summary", locale=locale, count=len(notes)),
        details={"exists": True, "note_count": len(notes)},
    )


def _check_vault_config(
    vault_root: Path, settings: Settings, *, locale: str = DEFAULT_LOCALE
) -> tuple[DoctorCheck, VaultConfig | None]:
    cfg_path = sidecar_vault_config(vault_root, settings=settings)
    if not cfg_path.exists():
        return (
            DoctorCheck(
                name="vault_config",
                status="warn",
                summary=t("doctor_check.config_absent_summary", locale=locale),
                remediation=t("doctor_check.config_absent_fix", locale=locale),
                details={"config_path": str(cfg_path), "initialized": False},
            ),
            None,
        )
    try:
        loaded = load_vault_config(cfg_path)
    except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError) as exc:
        detail = (
            _format_error_detail(exc) if isinstance(exc, (ValueError, yaml.YAMLError)) else str(exc)
        )
        return (
            DoctorCheck(
                name="vault_config",
                status="error",
                summary=t("doctor_check.config_invalid_summary", locale=locale, detail=detail),
                remediation=t("doctor_check.config_invalid_fix", locale=locale),
                details={"config_path": str(cfg_path), "initialized": True},
            ),
            None,
        )
    vault_id = loaded.vault_id if loaded is not None else None
    return (
        DoctorCheck(
            name="vault_config",
            status="ok",
            summary=t("doctor_check.config_ok_summary", locale=locale),
            details={"config_path": str(cfg_path), "initialized": True, "vault_id": vault_id},
        ),
        loaded,
    )


def ineffective_read_only_line(
    vault_root: Path, settings: Settings, *, snapshot: VaultConfigSnapshot | None = None
) -> Path | None:
    """Name the VAULT.yaml of either vault that holds a ``read_only`` line doing nothing.

    No such line makes Datacron read-only, so the caller asks only when no real switch is on.
    ``snapshot`` is the file of the memory vault when the caller has already read it.
    """
    if snapshot is None:
        # A file that cannot be read is reported by the configuration check itself.
        with suppress(OSError):
            snapshot = read_vault_config_snapshot(vault_root, settings=settings)
    if snapshot is not None and holds_ineffective_read_only(snapshot.values):
        return Path(snapshot.config_path)
    if effective_memory_root(vault_root, settings=settings) is None:
        return None
    # The file of the documentation vault is not read by the server, but a person writes it:
    # nothing in it may stop the caller.
    with suppress(OSError, ValueError, RecursionError):
        documentation = read_vault_config_snapshot(
            vault_root, settings=settings.model_copy(update={"memory_root": None})
        )
        if holds_ineffective_read_only(documentation.values):
            return Path(documentation.config_path)
    return None


def _really_read_only(settings: Settings) -> bool:
    if settings.read_only:
        return True
    try:
        _, policy = load_system_policy()
    except SystemPolicyError:
        return False
    return policy is not None and policy.force_read_only


def _flag_read_only_line(
    check: DoctorCheck, vault_root: Path, settings: Settings, *, locale: str
) -> DoctorCheck:
    """Turn the configuration check into a warning when a line promises a protection."""
    # An invalid file is the more urgent answer and stays.
    if check.status == "error" or _really_read_only(settings):
        return check
    path = ineffective_read_only_line(vault_root, settings)
    if path is None:
        return check
    summary = t("doctor_check.read_only_line_summary", locale=locale, path=path)
    remediation = t("doctor_check.read_only_line_fix", locale=locale)
    if check.status == "warn":
        # The warning already there stays true: these sentences come after it.
        summary = f"{check.summary} {summary}"
        remediation = " ".join(part for part in (check.remediation, remediation) if part)
    return replace(
        check,
        status="warn",
        summary=summary,
        remediation=remediation,
        details={**check.details, "ineffective_read_only": str(path)},
    )


async def _read_index_count(db_path: Path) -> int:
    store = SQLiteFTS5Store()
    await store.open(db_path, read_only=True)
    try:
        rows = await store.list_indexed_notes_with_mtime()
        # The reads of the panel state: what stops them must not pass for healthy here.
        await store.stats()
        return len(rows)
    finally:
        await store.close()


def _is_unread_page(finding: str) -> bool:
    """Say whether a line of ``quick_check`` says that a page could not be read."""
    unread = _UNREAD_PAGE_FINDING.search(finding)
    if unread is None:
        return False
    code = unread.group(1)
    return code is None or (int(code) & 0xFF) not in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}


def finding_is_damage(finding: str) -> bool:
    """Say whether a line of ``quick_check`` reports damage.

    SQLite also answers with an ordinary line when it could not look: a read error,
    a refused access. That proves nothing about what the file holds.
    """
    return _UNVALIDATED_FTS_FINDING not in finding and not _is_unread_page(finding)


def _quick_check_lines(connection: sqlite3.Connection, pragmas: list[str]) -> Iterator[str]:
    """Yield the lines that the checks report, one finding each.

    A check runs only when the lines of the checks before it have been taken.
    """
    for pragma in pragmas:
        for (row,) in connection.execute(pragma).fetchall():
            # An older SQLite puts several findings in one row, under a heading, one per "\n".
            for finding in str(row).split("\n"):
                if finding not in ("", "ok") and not finding.startswith("***"):
                    yield finding


def quick_check_index(db_path: Path, *, thorough: bool = False) -> str | None:
    """Return the problem SQLite finds in the pages of the index, or ``None``.

    Without ``thorough``, for a caller to which any line means damage, the first line
    is returned and no other check runs. With it, a line that says a page could not be
    read comes before every other one: the other lines can be its consequences, worded
    like damage. Then a line that reports damage comes before one that only says SQLite
    could not validate the full-text index. :func:`finding_is_damage` tells what a
    returned line proves.

    Counting the notes reads one table, so damage anywhere else passed as healthy.
    Table by table leaves out the full-text content and the list of free pages, which
    cost most of the time: ``thorough`` reads them too, for a diagnosis.
    """
    connection = sqlite3.connect(
        read_only_uri(db_path.resolve()),
        uri=True,
        timeout=DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    )
    try:
        pragmas = ["PRAGMA quick_check;"]
        # An older SQLite takes no table name: one check of the whole file.
        if not thorough and sqlite3.sqlite_version_info >= _QUICK_CHECK_TABLE_VERSION:
            tables = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND rootpage > 0;"
            ).fetchall()
            pragmas = [
                'PRAGMA quick_check("{}");'.format(str(name).replace('"', '""'))
                for (name,) in tables
            ]
        damage: str | None = None
        unlooked: str | None = None
        walk = sqlite3.sqlite_version_info < _QUICK_CHECK_FTS_VERSION
        for finding in _quick_check_lines(connection, pragmas):
            if not thorough or _is_unread_page(finding):
                return finding
            if finding_is_damage(finding):
                damage = damage or finding
            # SQLite 3.44.0 to 3.45.0 cannot check a full-text index it opened
            # read-only, whatever it holds.
            elif _UNVALIDATED_FTS_FINDING in finding and finding.endswith(_READ_ONLY_REFUSAL):
                walk = True
            else:
                unlooked = unlooked or finding
        if damage is not None:
            return damage
        if thorough and walk:
            # SQLite did not look inside the full-text index: walk its words.
            connection.execute(_WALK_FTS_CREATE_SQL)
            connection.execute(_WALK_FTS_READ_SQL).fetchall()
        return unlooked
    finally:
        connection.close()


def index_failure(db_path: Path, detail: str, locale: str, *, damaged: bool) -> DoctorCheck:
    """Build the ``search_index`` error of an index that is present."""
    return DoctorCheck(
        name="search_index",
        status="error",
        summary=t("doctor_check.index_invalid_summary", locale=locale, detail=detail),
        remediation=t("doctor_check.index_invalid_fix", locale=locale),
        # An index that only cannot be opened is in error too, and is not damaged.
        details={"db_path": str(db_path), "present": True, "damaged": damaged},
    )


async def _check_search_index(
    vault_root: Path, settings: Settings, *, locale: str = DEFAULT_LOCALE
) -> DoctorCheck:
    db_path = sidecar_index_db(vault_root, settings=settings)
    if not db_path.is_file():
        return DoctorCheck(
            name="search_index",
            status="warn",
            summary=t("doctor_check.index_absent_summary", locale=locale),
            remediation=t("doctor_check.index_absent_fix", locale=locale),
            details={"db_path": str(db_path), "present": False},
        )
    try:
        count = await _read_index_count(db_path)
        finding = await asyncio.to_thread(quick_check_index, db_path, thorough=True)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        if is_index_busy(exc):
            return DoctorCheck(
                name="search_index",
                status="warn",
                summary=t("doctor_check.index_busy_summary", locale=locale),
                remediation=t("doctor_check.index_busy_fix", locale=locale),
                details={"db_path": str(db_path), "present": True},
            )
        damaged = isinstance(exc, ValueError) or is_index_unreadable(exc)
        return index_failure(db_path, str(exc), locale, damaged=damaged)
    if finding is not None:
        return index_failure(db_path, finding, locale, damaged=finding_is_damage(finding))
    return DoctorCheck(
        name="search_index",
        status="ok",
        summary=t("doctor_check.index_ok_summary", locale=locale, count=count),
        details={"db_path": str(db_path), "present": True, "indexed_notes": count},
    )


class _Unfetched:
    """Marker: the caller did not read the registered client entries."""


_UNFETCHED: Final[_Unfetched] = _Unfetched()


_EntryKey = tuple[str, str]
"""Identity of one client entry: ``(client_id, scope)``."""


@dataclass(frozen=True, slots=True)
class _ClientPair:
    """One (runbook vault, memory root) pair a registered client's server starts with."""

    runbook_vault: Path | None
    memory_root: Path | None
    runbook_vault_borrowed: bool
    client_ids: tuple[str, ...]
    display_names: tuple[str, ...]
    entry_keys: tuple[_EntryKey, ...]
    extra_read_vaults: Mapping[str, Path] | None

    def effective_runbook_vault(self, vault_root: Path) -> Path:
        """Return the vault the runbook domains are validated against."""
        return self.runbook_vault or _default_runbook_folder(vault_root, self.memory_root)


@dataclass(frozen=True, slots=True)
class _ClientPaths:
    """Runbook vault and memory root pairs borrowed from registered client entries."""

    pairs: tuple[_ClientPair, ...] = ()

    @property
    def borrowed(self) -> bool:
        return bool(self.pairs)

    @property
    def display_names(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(name for pair in self.pairs for name in pair.display_names))


def _resolved_or_none(path: Path | None) -> Path | None:
    # Only compared: an unreadable folder of one entry must not stop the diagnosis.
    return resolve_or_keep_spelling(path.expanduser()) if path is not None else None


def _is_answering_folder(path: Path) -> bool:
    """``is_dir``, with a disk that cannot answer counted as no folder."""
    try:
        return path.is_dir()
    except OSError:
        return False


def _default_runbook_folder(vault_root: Path, memory_root: Path | None) -> Path:
    """``default_runbook_vault``, spelled as given when a disk cannot answer."""
    try:
        return default_runbook_vault(vault_root, memory_root)
    except OSError:
        base = resolve_or_keep_spelling((memory_root or vault_root).expanduser())
        return base / RUNBOOKS_SUBFOLDER_NAME


def _served_mounts(resolved_vault: Path, settings: Settings) -> tuple[dict[str, Path], Settings]:
    """Return the mounts of the served vault and the settings its notes can be read with.

    A mount of a locked disk keeps its spelling, so that the health scan fails on it, and
    is left out of the settings, so that the vault itself is still diagnosed.
    """
    try:
        return effective_extra_read_vaults(resolved_vault, settings=settings), settings
    except OSError:
        spelled = {
            prefix: resolve_or_keep_spelling(root.expanduser())
            for prefix, root in settings.extra_read_vaults.items()
        }
        return spelled, settings.model_copy(update={"extra_read_vaults": {}})


def _policy_keeps_runbook_vault(runbook_vault: Path | None, policy: Any) -> Path | None:
    """Apply the write rules of ``_policy_write_updates`` to a borrowed runbook vault."""
    if runbook_vault is None or policy is None:
        return runbook_vault
    if policy.force_read_only:
        return None
    roots = policy.allowed_write_roots
    if roots and not any(
        is_surely_within(runbook_vault, root) or is_surely_within(root, runbook_vault)
        for root in roots
    ):
        return None
    return runbook_vault


def _shell_memory_root(
    settings: Settings, resolved_vault: Path, memory_root: Path | None
) -> Path | None:
    """Return the memory root this shell provides, or ``None`` when it provides none.

    The shell provides one when the effective memory root (``memory_root``) is set.
    That value is None when the memory root equals the vault, so an explicit
    single-vault setting naming the vault itself still counts as given; a setting
    meant for another vault is dropped by the effective value and counts as unset.
    """
    if memory_root is not None:
        return memory_root.expanduser().resolve()
    if _resolved_or_none(settings.memory_root) == resolved_vault:
        return resolved_vault
    return None


_MountsKey = tuple[tuple[str, str], ...]
_PairKey = tuple[Path | None, Path | None, bool, _MountsKey | None]


def _mounts_key(mounts: Mapping[str, Path]) -> _MountsKey:
    """Return a comparison key for a mount mapping: prefixes fold case like the server."""
    return tuple(
        sorted((prefix.casefold(), os.path.normcase(str(root))) for prefix, root in mounts.items())
    )


def _entry_mounts(
    entry: RegisteredClientEntry, shell_mounts_key: _MountsKey
) -> tuple[Mapping[str, Path] | None, _MountsKey | None] | None:
    """Return the mounts a pair must carry for ``entry``, or ``None`` to skip the entry.

    The mounts are ``None`` when the entry sets none or sets the shell's own.
    """
    if entry.extra_read_vaults_invalid:
        return None
    if entry.extra_read_vaults is None:
        return None, None
    mounts = dict(entry.extra_read_vaults)
    key = _mounts_key(mounts)
    return (None, None) if key == shell_mounts_key else (mounts, key)


def _resolve_client_paths(
    entries: Sequence[RegisteredClientEntry] | None,
    settings: Settings,
    vault_root: Path,
    memory_root: Path | None,
    shell_mounts: Mapping[str, Path],
) -> _ClientPaths:
    """Return the runbook vault and memory root pairs the client entries give the server.

    ``doctor`` runs in a shell that rarely sets DATACRON_RUNBOOK_VAULT or
    DATACRON_MEMORY_ROOT, while each client launches its own server with the values
    ``datacron setup`` wrote into its entry. A field this shell sets itself (option or
    environment) wins; only entries that agree with it count. A policy that forbids the
    borrowed runbook vault drops it, as it does for the server. Nothing is borrowed when
    the entries are unreadable or the policy cannot be loaded.

    A client entry may carry its own DATACRON_EXTRA_READ_VAULTS, which the server it
    launches validates runbook folders against. Such mounts, when they differ from the
    shell's (``shell_mounts``), travel with the pair; an entry whose mounts cannot be
    read is ignored. Mounts alone never create a pair.
    """
    if not entries:
        return _ClientPaths()
    try:
        _, policy = load_system_policy()
    except SystemPolicyError:
        return _ClientPaths()
    shell_runbook = _resolved_or_none(settings.runbook_vault)
    resolved_vault = vault_root.expanduser().resolve()
    shell_memory = _shell_memory_root(settings, resolved_vault, memory_root)
    shell_mounts_key = _mounts_key(shell_mounts)
    grouped: dict[
        _PairKey, tuple[list[str], list[str], list[_EntryKey], Mapping[str, Path] | None]
    ] = {}
    for entry in entries:
        mounts = _entry_mounts(entry, shell_mounts_key)
        if mounts is None:
            continue
        entry_mounts, mounts_key = mounts
        entry_runbook = _resolved_or_none(entry.runbook_vault)
        entry_memory = _resolved_or_none(entry.memory_root)
        if shell_runbook is not None and entry_runbook != shell_runbook:
            continue
        if shell_memory is not None and entry_memory != shell_memory:
            continue
        borrowed_runbook = (
            _policy_keeps_runbook_vault(entry_runbook, policy) if shell_runbook is None else None
        )
        if shell_memory is not None:
            pair_memory = memory_root
            borrows_memory = False
        else:
            pair_memory = None if entry_memory == resolved_vault else entry_memory
            borrows_memory = pair_memory is not None
        if borrowed_runbook is None and not borrows_memory:
            continue
        pair_runbook = settings.runbook_vault if shell_runbook is not None else borrowed_runbook
        key = (pair_runbook, pair_memory, borrowed_runbook is not None, mounts_key)
        ids, names, keys, _ = grouped.setdefault(key, ([], [], [], entry_mounts))
        if entry.client_id not in ids:
            ids.append(entry.client_id)
        if (entry.client_id, entry.scope) not in keys:
            keys.append((entry.client_id, entry.scope))
        if entry.display_name not in names:
            names.append(entry.display_name)
    return _ClientPaths(
        pairs=tuple(
            _ClientPair(
                runbook_vault=runbook,
                memory_root=memory,
                runbook_vault_borrowed=runbook_borrowed,
                client_ids=tuple(ids),
                display_names=tuple(names),
                entry_keys=tuple(keys),
                extra_read_vaults=mounts,
            )
            for (runbook, memory, runbook_borrowed, _), (
                ids,
                names,
                keys,
                mounts,
            ) in grouped.items()
        )
    )


_MemoryConflict = Literal["disagree", "missing", "self_contained", "topology"]


@dataclass(frozen=True, slots=True)
class _MemoryBorrow:
    """Verdict on borrowing the memory root of the registered client entries.

    ``carries_root`` is true when at least one entry names a memory root this shell
    lacks; the ``memory_root`` check row exists only then. ``memory_root`` is set
    when every entry agrees and the root is usable, ``conflict`` names why not.
    """

    carries_root: bool = False
    memory_root: Path | None = None
    clients: tuple[str, ...] = ()
    conflict: _MemoryConflict | None = None
    detail: str = ""
    client_memory_roots: tuple[tuple[tuple[str, ...], Path | None], ...] = ()

    @property
    def conflicting_roots(self) -> tuple[Path, ...]:
        """Every distinct root named by the entries when the borrow was refused."""
        if self.memory_root is not None:
            return ()
        return tuple(root for _, root in self.client_memory_roots if root is not None)


def _doctor_memory_borrow(
    entries: Sequence[RegisteredClientEntry] | None,
    settings: Settings,
    resolved_vault: Path,
    memory_root: Path | None,
    extra_vaults: Mapping[str, Path],
) -> _MemoryBorrow:
    """Decide whether every check of ``doctor`` may use the memory root of the entries.

    The sidecar (``VAULT.yaml``, index) lives under the memory root, so a shell that
    lacks DATACRON_MEMORY_ROOT would look at the wrong folder. The root is borrowed
    only when this shell sets none, every entry names the same usable one and the
    vault carries no configuration of its own (the rule the CLI applies to the
    environment variable). Entries naming no root, or the vault itself, count as
    naming none.
    """
    foreign_vault = (
        settings.vault_root is not None and _resolved_or_none(settings.vault_root) != resolved_vault
    )
    if (
        not entries
        or foreign_vault
        or _shell_memory_root(settings, resolved_vault, memory_root) is not None
    ):
        return _MemoryBorrow()
    groups: dict[Path | None, list[str]] = {}
    for entry in entries:
        root = _resolved_or_none(entry.memory_root)
        key = None if root == resolved_vault else root
        names = groups.setdefault(key, [])
        if entry.display_name not in names:
            names.append(entry.display_name)
    named = [root for root in groups if root is not None]
    if not named:
        return _MemoryBorrow()
    roots = tuple((tuple(names), root) for root, names in groups.items())
    all_names = tuple(dict.fromkeys(name for names, _ in roots for name in names))
    base = _MemoryBorrow(carries_root=True, clients=all_names, client_memory_roots=roots)
    if len(named) > 1:
        return replace(base, conflict="disagree")
    root = named[0]
    if None in groups or not _is_answering_folder(root):
        return replace(base, conflict="missing")
    refusal = _memory_refusal(resolved_vault, root, extra_vaults)
    if refusal is not None:
        conflict, detail = refusal
        return replace(base, conflict=conflict, detail=detail)
    return replace(base, memory_root=root)


def _memory_refusal(
    resolved_vault: Path, root: Path, extra_vaults: Mapping[str, Path]
) -> tuple[_MemoryConflict, str] | None:
    """Return why ``root`` cannot serve ``resolved_vault`` as its memory vault, if so."""
    try:
        validate_root_topology(resolved_vault, root, dict(extra_vaults))
    except RootTopologyError as exc:
        return "topology", str(exc)
    if (resolved_vault / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).is_file():
        return "self_contained", ""
    return None


def _borrow_settings(settings: Settings, borrow: _MemoryBorrow) -> Settings:
    """Return the settings the sidecar-bound checks use: the borrowed root, when any."""
    if borrow.memory_root is None:
        return settings
    read_paths = (
        [*settings.read_paths, borrow.memory_root] if settings.read_paths else settings.read_paths
    )
    return settings.model_copy(update={"memory_root": borrow.memory_root, "read_paths": read_paths})


def _describe_entry_root(root: Path | None, *, locale: str) -> str:
    if root is None:
        return t("doctor_check.memory_root_entry_none", locale=locale)
    if not _is_answering_folder(root):
        return t("doctor_check.memory_root_entry_not_folder", locale=locale, memory_root=root)
    return str(root)


def _client_config_check(
    entries: Sequence[RegisteredClientEntry] | None, *, locale: str
) -> DoctorCheck | None:
    """Build the ``client_configs`` row, naming the client files that could not be read."""
    if not isinstance(entries, RegisteredClientEntries) or not entries.unreadable:
        return None
    files = [str(path) for path in entries.unreadable]
    return DoctorCheck(
        name="client_configs",
        status="warn",
        summary=t(
            "doctor_check.client_config_unreadable_summary",
            locale=locale,
            files=", ".join(files),
        ),
        remediation=t("doctor_check.client_config_unreadable_fix", locale=locale),
        details={"files": files},
    )


def _memory_root_check(borrow: _MemoryBorrow, *, locale: str) -> DoctorCheck | None:
    """Build the ``memory_root`` row, or ``None`` when the entries name no memory root."""
    if not borrow.carries_root:
        return None
    clients = ", ".join(borrow.clients)
    roots = [
        {"clients": list(names), "memory_root": str(root) if root is not None else None}
        for names, root in borrow.client_memory_roots
    ]
    details: dict[str, Any] = {
        "source": _WRITE_SOURCE_CLIENT_CONFIG,
        "memory_root": str(borrow.memory_root) if borrow.memory_root is not None else None,
        "client_memory_roots": roots,
    }
    if borrow.conflict is None:
        return DoctorCheck(
            name="memory_root",
            status="ok",
            summary=t("doctor_check.memory_root_client_summary", locale=locale, clients=clients),
            details=details,
        )
    details["conflict"] = borrow.conflict
    listing = "; ".join(
        f"{', '.join(names)}: {_describe_entry_root(root, locale=locale)}"
        for names, root in borrow.client_memory_roots
    )
    if borrow.conflict == "disagree":
        summary = t(
            "doctor_check.memory_root_clients_disagree_summary", locale=locale, details=listing
        )
        fix = t("doctor_check.memory_root_clients_disagree_fix", locale=locale)
    elif borrow.conflict == "missing":
        summary = t(
            "doctor_check.memory_root_client_missing_summary", locale=locale, details=listing
        )
        fix = t("doctor_check.memory_root_client_missing_fix", locale=locale)
    elif borrow.conflict == "self_contained":
        summary = t(
            "doctor_check.memory_root_self_contained_summary", locale=locale, clients=clients
        )
        fix = t("doctor_check.memory_root_self_contained_fix", locale=locale)
    else:
        summary = t(
            "doctor_check.memory_root_topology_summary",
            locale=locale,
            clients=clients,
            detail=borrow.detail,
        )
        fix = t("doctor_check.memory_root_client_missing_fix", locale=locale)
    return DoctorCheck(
        name="memory_root", status="warn", summary=summary, remediation=fix, details=details
    )


def _passes_scope(validate: Callable[[], object]) -> bool:
    """Return whether a runbook scope validation succeeds."""
    try:
        validate()
    except (RunbookScopeError, OSError):
        return False
    return True


def _runbook_boundary(
    vault_root: Path,
    runbook_vault: Path | None,
    memory_root: Path | None,
    extra_vaults: Mapping[str, Path],
    runbooks: RunbooksConfig | None,
    *,
    locale: str,
    confined: list[str],
    pair: _ClientPair | None = None,
    shell_extra_vaults: Mapping[str, Path] | None = None,
) -> tuple[str | None, DoctorCheck | None]:
    """Validate the runbook vault and domains; return ``(folder, failure)``.

    ``pair`` is set when the values come from a registered client entry: the
    remediation then names that client instead of this shell's options. A pair that
    carries its own mounts validates against them, as the server that client launches does;
    the mount remediation is used only when the shell's mounts would have passed
    (``shell_extra_vaults``), so an unrelated failure keeps its own remediation.
    """
    runbook_folder: str | None = None
    if runbook_vault is not None:
        try:
            runbook_folder = runbook_vault_folder(
                vault_root,
                runbook_vault,
                memory_root=memory_root,
                extra_read_vaults=extra_vaults,
            )
        # An unreadable disk fails the check, in the words the system gives.
        except (RunbookScopeError, OSError) as exc:
            if (
                pair is not None
                and pair.extra_read_vaults is not None
                and shell_extra_vaults is not None
                and _passes_scope(
                    lambda: runbook_vault_folder(
                        vault_root,
                        runbook_vault,
                        memory_root=memory_root,
                        extra_read_vaults=shell_extra_vaults,
                    )
                )
            ):
                remediation = t(
                    "doctor_check.write_runbook_client_mount_fix",
                    locale=locale,
                    clients=", ".join(pair.display_names),
                )
            elif pair is not None and pair.runbook_vault_borrowed:
                remediation = t(
                    "doctor_check.write_runbook_client_bad_fix",
                    locale=locale,
                    clients=", ".join(pair.display_names),
                    runbook_vault=runbook_vault,
                )
            else:
                remediation = t("doctor_check.write_runbook_bad_fix", locale=locale)
            return None, DoctorCheck(
                name="write_boundary",
                status="error",
                summary=t("doctor_check.write_runbook_bad_summary", locale=locale, detail=str(exc)),
                remediation=remediation,
                details={"read_only": False, "write_paths": confined},
            )
    if runbooks is not None and runbooks.domains is not None:
        # Without DATACRON_RUNBOOK_VAULT the server uses _runbooks beside _memory, so the
        # domains are validated against that vault. The locked policy is not applied here.
        domain_vault = runbook_vault or _default_runbook_folder(vault_root, memory_root)
        try:
            resolve_runbook_domains(
                vault_root,
                domain_vault,
                runbooks,
                memory_root=memory_root,
                extra_read_vaults=extra_vaults,
            )
        except (RunbookScopeError, OSError) as exc:
            is_default_vault = runbook_vault is None
            if (
                pair is not None
                and pair.extra_read_vaults is not None
                and shell_extra_vaults is not None
                and _passes_scope(
                    lambda: resolve_runbook_domains(
                        vault_root,
                        domain_vault,
                        runbooks,
                        memory_root=memory_root,
                        extra_read_vaults=shell_extra_vaults,
                    )
                )
            ):
                remediation = t(
                    "doctor_check.write_runbook_client_mount_fix",
                    locale=locale,
                    clients=", ".join(pair.display_names),
                )
            elif pair is not None and pair.runbook_vault_borrowed:
                remediation = t(
                    "doctor_check.write_runbook_client_bad_fix",
                    locale=locale,
                    clients=", ".join(pair.display_names),
                    runbook_vault=domain_vault,
                )
            elif is_default_vault and pair is not None:
                remediation = t(
                    "doctor_check.write_runbook_client_memory_fix",
                    locale=locale,
                    clients=", ".join(pair.display_names),
                    runbook_vault=domain_vault,
                )
            elif is_default_vault:
                remediation = t(
                    "doctor_check.write_runbook_domains_default_fix",
                    locale=locale,
                    runbook_vault=domain_vault,
                )
            else:
                remediation = t("doctor_check.write_runbook_domains_bad_fix", locale=locale)
            return runbook_folder, DoctorCheck(
                name="write_boundary",
                status="error",
                summary=t("doctor_check.write_runbook_bad_summary", locale=locale, detail=str(exc)),
                remediation=remediation,
                details={
                    "read_only": False,
                    "write_paths": confined,
                    "runbook_vault_source": "default" if is_default_vault else "configured",
                },
            )
    return runbook_folder, None


def _with_client_details(
    check: DoctorCheck, client_paths: _ClientPaths, vault_root: Path
) -> DoctorCheck:
    """Record the borrowed runbook vault and memory root pairs on a write boundary check."""
    if not client_paths.borrowed:
        return check
    details = dict(check.details)
    details["runbook_vault_source"] = _WRITE_SOURCE_CLIENT_CONFIG
    details["client_runbook_vaults"] = [
        {
            "clients": list(pair.client_ids),
            "client_names": list(pair.display_names),
            "runbook_vault": str(pair.effective_runbook_vault(vault_root)),
            "memory_root": str(pair.memory_root) if pair.memory_root is not None else None,
        }
        for pair in client_paths.pairs
    ]
    return replace(check, details=details)


def _borrowed_runbook_boundary(
    vault_root: Path,
    client_paths: _ClientPaths,
    extra_vaults: dict[str, Path],
    runbooks: RunbooksConfig | None,
    *,
    locale: str,
    confined: list[str],
) -> tuple[str | None, DoctorCheck | None]:
    """Validate every borrowed pair; return the first folder, or the first failure."""
    folders: list[str | None] = []
    failures: list[DoctorCheck] = []
    verdicts: list[str] = []
    for pair in client_paths.pairs:
        folder, failure = _runbook_boundary(
            vault_root,
            pair.runbook_vault,
            pair.memory_root,
            pair.extra_read_vaults if pair.extra_read_vaults is not None else extra_vaults,
            runbooks,
            locale=locale,
            confined=confined,
            pair=pair,
            shell_extra_vaults=extra_vaults,
        )
        folders.append(folder)
        if failure is not None:
            failures.append(failure)
        verdicts.append(
            f"{', '.join(pair.display_names)} "
            f"({'error' if failure is not None else 'ok'}): "
            f"{pair.effective_runbook_vault(vault_root)}"
        )
    if not failures:
        return next((folder for folder in folders if folder is not None), None), None
    first = failures[0]
    # Pairs that differ only by their mounts agree on the runbook vault: the failing
    # pair's own remediation names the client to correct.
    same_paths = len({(pair.runbook_vault, pair.memory_root) for pair in client_paths.pairs}) == 1
    if len(client_paths.pairs) == 1:
        return None, first
    if same_paths:
        remediations = dict.fromkeys(check.remediation for check in failures if check.remediation)
        return None, replace(first, remediation=" ".join(remediations))
    return None, replace(
        first,
        remediation=t(
            "doctor_check.write_runbook_clients_disagree_fix",
            locale=locale,
            details="; ".join(verdicts),
        ),
    )


def _check_write_boundary(
    vault_root: Path,
    settings: Settings,
    memory_root: Path | None,
    extra_vaults: dict[str, Path],
    *,
    locale: str = DEFAULT_LOCALE,
    inspect_clients: bool = True,
    runbooks: RunbooksConfig | None = None,
    client_entries: Sequence[RegisteredClientEntry] | None | _Unfetched = _UNFETCHED,
) -> DoctorCheck:
    if settings.read_only:
        return DoctorCheck(
            name="write_boundary",
            status="ok",
            summary=t("doctor_check.write_readonly_summary", locale=locale),
            details={"read_only": True, "write_paths": []},
        )
    resolved_writes = [resolve_or_keep_spelling(item.expanduser()) for item in settings.write_paths]
    confined = [
        str(path)
        for path in resolved_writes
        if is_surely_within(path, vault_root)
        or (memory_root is not None and is_surely_within(path, memory_root))
    ]
    fetched = None if isinstance(client_entries, _Unfetched) else client_entries
    client_paths = _resolve_client_paths(fetched, settings, vault_root, memory_root, extra_vaults)
    if client_paths.borrowed:
        runbook_folder, failure = _borrowed_runbook_boundary(
            vault_root, client_paths, extra_vaults, runbooks, locale=locale, confined=confined
        )
    else:
        runbook_folder, failure = _runbook_boundary(
            vault_root,
            settings.runbook_vault,
            memory_root,
            extra_vaults,
            runbooks,
            locale=locale,
            confined=confined,
        )
    if failure is not None:
        return _with_client_details(failure, client_paths, vault_root)
    # A runbook vault borrowed from a client entry must not hide that entry's write
    # verdict: only the shell's own runbook folder settles the boundary without it.
    own_folder = runbook_folder if settings.runbook_vault is not None else None
    if not confined and own_folder is None:
        registered = (
            (registered_client_entries(vault_root) if inspect_clients else None)
            if isinstance(client_entries, _Unfetched)
            else fetched
        )
        client_check = _client_write_boundary(
            registered or [],
            vault_root,
            memory_root,
            locale=locale,
            memory_roots={
                entry_key: pair.memory_root
                for pair in client_paths.pairs
                if pair.memory_root is not None
                for entry_key in pair.entry_keys
            },
        )
        if client_check is not None:
            return _with_client_details(client_check, client_paths, vault_root)
        if client_paths.borrowed and runbook_folder is not None:
            return _with_client_details(
                DoctorCheck(
                    name="write_boundary",
                    status="ok",
                    summary=t(
                        "doctor_check.write_runbook_client_ok_summary",
                        locale=locale,
                        clients=", ".join(client_paths.display_names),
                    ),
                    details={
                        "read_only": False,
                        "write_paths": confined,
                        "runbook_folder": runbook_folder,
                        "source": _WRITE_SOURCE_CLIENT_CONFIG,
                    },
                ),
                client_paths,
                vault_root,
            )
        return _with_client_details(
            DoctorCheck(
                name="write_boundary",
                status="warn",
                summary=t("doctor_check.write_empty_summary", locale=locale),
                remediation=t("doctor_check.write_empty_fix", locale=locale),
                details={"read_only": False, "write_paths": []},
            ),
            client_paths,
            vault_root,
        )
    return _with_client_details(
        DoctorCheck(
            name="write_boundary",
            status="ok",
            summary=t("doctor_check.write_ok_summary", locale=locale, count=len(confined)),
            details={
                "read_only": False,
                "write_paths": confined,
                "runbook_folder": runbook_folder,
                "source": _WRITE_SOURCE_ENVIRONMENT,
            },
        ),
        client_paths,
        vault_root,
    )


def _client_write_boundary(
    entries: Sequence[RegisteredClientEntry],
    vault_root: Path,
    memory_root: Path | None,
    *,
    locale: str,
    memory_roots: Mapping[_EntryKey, Path] | None = None,
) -> DoctorCheck | None:
    """Report the write boundary the registered MCP client entries give the server.

    ``doctor`` runs in a shell whose DATACRON_WRITE_PATHS is usually empty, while the
    server reads the client entry that ``datacron setup --enable-write`` wrote. One
    entry with a confined path is enough; read-only is reported only when every entry
    says so. ``None`` leaves the shell's verdict (writes blocked) standing. A path
    outside the policy allowed_write_roots does not count: the server refuses it.
    ``memory_roots`` maps an entry key ``(client_id, scope)`` to the memory root borrowed
    from that entry, which then confines that entry's paths as well. The scope is part
    of the key because one client can hold user and project entries with different roots.
    """
    try:
        _, policy = load_system_policy()
    except SystemPolicyError:
        return None
    ceiling = policy.allowed_write_roots if policy is not None else ()
    writable: list[RegisteredClientEntry] = []
    confined: list[str] = []
    for entry in entries:
        if entry.read_only:
            continue
        entry_memory = (memory_roots or {}).get((entry.client_id, entry.scope), memory_root)
        entry_paths = [
            str(resolved)
            for resolved in (
                resolve_or_keep_spelling(path.expanduser()) for path in entry.write_paths
            )
            # The ceiling comes first: a folder it cannot judge is compared no further.
            if (not ceiling or any(is_surely_within(resolved, root) for root in ceiling))
            and (
                is_surely_within(resolved, vault_root)
                or (entry_memory is not None and is_surely_within(resolved, entry_memory))
            )
        ]
        if entry_paths:
            writable.append(entry)
            confined.extend(item for item in entry_paths if item not in confined)
    if writable:
        names = ", ".join(sorted({entry.display_name for entry in writable}))
        return DoctorCheck(
            name="write_boundary",
            status="ok",
            summary=t(
                "doctor_check.write_client_summary",
                locale=locale,
                count=len(confined),
                clients=names,
            ),
            details={
                "read_only": False,
                "write_paths": confined,
                "runbook_folder": None,
                "source": _WRITE_SOURCE_CLIENT_CONFIG,
                "clients": sorted({entry.client_id for entry in writable}),
            },
        )
    if entries and all(entry.read_only for entry in entries):
        names = ", ".join(sorted({entry.display_name for entry in entries}))
        return DoctorCheck(
            name="write_boundary",
            status="ok",
            summary=t("doctor_check.write_client_readonly_summary", locale=locale, clients=names),
            details={
                "read_only": True,
                "write_paths": [],
                "source": _WRITE_SOURCE_CLIENT_CONFIG,
                "clients": sorted({entry.client_id for entry in entries}),
            },
        )
    return None


def _check_durability_and_regex(settings: Settings, *, locale: str = DEFAULT_LOCALE) -> DoctorCheck:
    resolution = effective_ripgrep_path(settings)
    rg_bin = shutil.which(resolution.path)
    if rg_bin is None:
        return DoctorCheck(
            name="durability_and_regex",
            status="warn",
            summary=t(
                "doctor_check.runtime_no_rg_summary",
                locale=locale,
                durability=settings.durability,
            ),
            remediation=t("doctor_check.runtime_no_rg_fix", locale=locale),
            details={
                "durability": settings.durability,
                "ripgrep_path": None,
                "ripgrep_source": resolution.source.value,
            },
        )
    return DoctorCheck(
        name="durability_and_regex",
        status="ok",
        summary=t(
            "doctor_check.runtime_ok_summary",
            locale=locale,
            durability=settings.durability,
            rg_bin=rg_bin,
        ),
        details={
            "durability": settings.durability,
            "ripgrep_path": rg_bin,
            "ripgrep_source": resolution.source.value,
        },
    )


def _check_client_protocols(
    clients: Sequence[str] | None, *, locale: str = DEFAULT_LOCALE
) -> DoctorCheck:
    targets = list(clients) if clients is not None else [PROTOCOL_ALL]
    rows: list[dict[str, Any]] = []
    try:
        for target in targets:
            rows.extend(protocol_status(target)["clients"])
    except (ProtocolInstallError, OSError, ValueError) as exc:
        return DoctorCheck(
            name="client_protocols",
            status="warn",
            summary=t("doctor_check.protocols_error_summary", locale=locale, detail=str(exc)),
            remediation=t("doctor_check.protocols_error_fix", locale=locale),
        )

    def _clients_in(state: str) -> list[str]:
        return [row["client"] for row in rows if row.get("distribution") == state]

    invalid = _clients_in("invalid")
    linked = [
        row["client"]
        for row in rows
        if row.get("distribution") == "invalid" and row.get("reason") == "linked"
    ]
    malformed = [client for client in invalid if client not in linked]
    outdated = _clients_in("outdated")
    current = _clients_in("current")
    manual = _clients_in("manual")
    details = {"current": current, "outdated": outdated, "invalid": invalid, "manual": manual}
    if invalid or outdated:
        summaries: list[str] = []
        fixes: list[str] = []
        if malformed:
            summaries.append(
                t(
                    "doctor_check.protocols_invalid_summary",
                    locale=locale,
                    clients=", ".join(malformed),
                )
            )
            fixes.append(t("doctor_check.protocols_invalid_fix", locale=locale))
        if linked:
            summaries.append(
                t(
                    "doctor_check.protocols_linked_summary",
                    locale=locale,
                    clients=", ".join(linked),
                )
            )
            fixes.append(t("doctor_check.protocols_linked_fix", locale=locale))
        if outdated:
            summaries.append(
                t(
                    "doctor_check.protocols_outdated_summary",
                    locale=locale,
                    clients=", ".join(outdated),
                )
            )
            fixes.append(t("doctor_check.protocols_outdated_fix", locale=locale))
        return DoctorCheck(
            name="client_protocols",
            status="warn",
            summary=" ".join(summaries),
            remediation=" ".join(fixes),
            details=details,
        )
    if not current:
        if manual:
            return DoctorCheck(
                name="client_protocols",
                status="ok",
                summary=t(
                    "doctor_check.protocols_none_manual_summary",
                    locale=locale,
                    clients=", ".join(manual),
                ),
                details=details,
            )
        return DoctorCheck(
            name="client_protocols",
            status="ok",
            summary=t("doctor_check.protocols_none_summary", locale=locale),
            details=details,
        )
    return DoctorCheck(
        name="client_protocols",
        status="ok",
        summary=t("doctor_check.protocols_ok_summary", locale=locale, count=len(current)),
        details=details,
    )


def _check_health_scan(
    vault_root: Path,
    memory_root: Path | None,
    extra_vaults: dict[str, Path],
    *,
    locale: str = DEFAULT_LOCALE,
) -> DoctorCheck:
    if not vault_root.is_dir():
        return DoctorCheck(
            name="health_scan",
            status="error",
            summary=t("doctor_check.health_missing_summary", locale=locale),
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
            summary=t(
                "doctor_check.health_failed_summary",
                locale=locale,
                detail=_format_error_detail(exc),
            ),
            remediation=t("doctor_check.health_failed_fix", locale=locale),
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
            summary=t(
                "doctor_check.health_issues_summary",
                locale=locale,
                issues=issues,
                notes_count=scan.notes_count,
            ),
            remediation=t("doctor_check.health_issues_fix", locale=locale),
            details=details,
        )
    return DoctorCheck(
        name="health_scan",
        status="ok",
        summary=t("doctor_check.health_ok_summary", locale=locale, notes_count=scan.notes_count),
        details=details,
    )


def _check_system_policy(*, locale: str = DEFAULT_LOCALE) -> DoctorCheck:
    try:
        policy_path, policy = load_system_policy()
    except SystemPolicyError as exc:
        return DoctorCheck(
            name="system_policy",
            status="error",
            summary=t("doctor_check.policy_error_summary", locale=locale, detail=str(exc)),
            remediation=t("doctor_check.policy_error_fix", locale=locale),
            details={"active": False, "valid": False},
        )
    if policy is None:
        return DoctorCheck(
            name="system_policy",
            status="ok",
            summary=t("doctor_check.policy_inactive_summary", locale=locale),
            details={"active": False, "policy_path": str(policy_path)},
        )
    return DoctorCheck(
        name="system_policy",
        status="ok",
        summary=t("doctor_check.policy_active_summary", locale=locale, policy_path=policy_path),
        details={
            "active": True,
            "policy_path": str(policy_path),
            "enforced": policy.enforced_summary(),
        },
    )


def _count_pending_batches(sidecar: Path) -> int:
    batches_pending_dir = sidecar / "oplog" / "batches" / "pending"
    if not batches_pending_dir.is_dir():
        return 0
    pending_batches = 0
    with os.scandir(batches_pending_dir) as scan:
        for entry in scan:
            if not is_os_metadata_file(Path(entry.path)):
                pending_batches += 1
    return pending_batches


def _check_recovery(
    vault_root: Path,
    settings: Settings,
    *,
    locale: str = DEFAULT_LOCALE,
) -> DoctorCheck:
    """Inspect pending write operations and organization batches strictly read-only."""
    sidecar = sidecar_dir(vault_root, settings=settings)
    if not sidecar.is_dir():
        return DoctorCheck(
            name="recovery",
            status="ok",
            summary=t("doctor_check.recovery_ok_summary", locale=locale),
            details={"pending_count": 0, "unexpected_count": 0, "pending_batches": 0},
        )
    journal = OperationJournal(sidecar.parent, retention_days=0, history_mode="redacted")
    try:
        pending_paths, unexpected = journal.scan_pending()
        pending_batches = _count_pending_batches(sidecar)
    except UnexpectedRecoveryEntryError as exc:
        count = len(exc.entries)
        return DoctorCheck(
            name="recovery",
            status="error",
            summary=t("doctor_check.recovery_unexpected_summary", locale=locale, count=count),
            remediation=t("doctor_check.recovery_fix", locale=locale),
            details={"pending_count": 0, "unexpected_count": count, "pending_batches": 0},
        )
    except (OperationLogError, OSError) as exc:
        return DoctorCheck(
            name="recovery",
            status="error",
            summary=t("doctor_check.recovery_error_summary", locale=locale, detail=str(exc)),
            remediation=t("doctor_check.recovery_fix", locale=locale),
            details={"pending_count": 0, "unexpected_count": 0, "pending_batches": 0},
        )
    details = {
        "pending_count": len(pending_paths),
        "unexpected_count": len(unexpected),
        "pending_batches": pending_batches,
    }
    if unexpected:
        return DoctorCheck(
            name="recovery",
            status="error",
            summary=t(
                "doctor_check.recovery_unexpected_summary",
                locale=locale,
                count=len(unexpected),
            ),
            remediation=t("doctor_check.recovery_fix", locale=locale),
            details=details,
        )
    if pending_paths or pending_batches:
        return DoctorCheck(
            name="recovery",
            status="error",
            summary=t(
                "doctor_check.recovery_pending_summary",
                locale=locale,
                pending=len(pending_paths),
                batches=pending_batches,
            ),
            remediation=t("doctor_check.recovery_fix", locale=locale),
            details=details,
        )
    return DoctorCheck(
        name="recovery",
        status="ok",
        summary=t("doctor_check.recovery_ok_summary", locale=locale),
        details=details,
    )


_BACKUP_CHECK: Final[str] = "backup"
_BACKUP_UNCONFIGURED_STATES: Final[frozenset[str]] = frozenset({"none", "unreadable"})
_BACKUP_WARNING_STATES: Final[frozenset[str]] = frozenset(
    {"moved", "unreadable", "failed", "incomplete", "late"}
)


def _has_archives(memory_base: Path) -> bool:
    """Whether the backup of the vault lists an archive; unreadable settings list none."""
    try:
        found = find_profile(memory_base)
    except (BackupError, OSError, ValueError):
        return False
    return found is not None and bool(found[1].archives)


def _check_backup(
    vault_root: Path,
    memory_root: Path | None,
    *,
    locale: str = DEFAULT_LOCALE,
    read_only: bool = False,
) -> DoctorCheck:
    """Report the regular backup of the memory vault, never as an error.

    A backup says nothing about whether the vault can be served, so it must not
    change the exit code of ``doctor``.
    """
    health = read_backup_health(memory_root or vault_root, vault_root)
    status = health.status
    details: dict[str, Any] = {"state": health.state}
    dual = memory_root is not None and memory_root != vault_root
    if health.state in {*_BACKUP_UNCONFIGURED_STATES, "moved"}:
        details["dual"] = dual
    values: dict[str, object] = {}
    if status is not None and health.state == "moved":
        values = {"old": printable(status.vault)}
    elif status is not None:
        never = t("doctor_check.backup_never", locale=locale)
        details.update(
            last_success=status.last_success,
            last_complete=status.last_complete,
            last_error=status.last_error,
        )
        values = {
            "date": status.last_complete or never,
            "complete": status.last_complete or never,
        }
        if health.state == "failed":
            values["date"] = status.last_error_at or never
            values["reason"] = describe_last_error(status, locale=locale)
        elif health.state == "incomplete":
            details["problems"] = health.problems
            values["date"] = status.last_success or never
            values["count"] = health.problems
    state = health.state
    # A folder chosen again has had no run, which is not to have saved nothing.
    said: str = state
    if state == "waiting" and _has_archives(memory_root or vault_root):
        said = "waiting_again"
    summary = t(f"doctor_check.backup_{said}_summary", locale=locale, **values)
    copy = None if status is None else status.covered_by
    # Not "up to date": a copy is why the backup is not late.
    if state == "ok" and copy is not None:
        details["covered_by"] = asdict(copy)
        key = f"doctor_check.backup_covered_{copy.kind}_summary"
        summary = t(key, locale=locale, copied=copy.created, **values)
    # An incomplete backup can also be late, and each needs saying.
    if state == "incomplete" and status is not None and status.late:
        summary += " " + t("doctor_check.backup_also_late", locale=locale)
    if health.state != "moved" and status is not None and status.emptied:
        sentences = describe_emptied(status, locale=locale or DEFAULT_LOCALE)
        details["emptied"] = sentences
        summary = " ".join([summary, *sentences])
    command = configure_command(vault_root, memory_root)
    fix_key = f"doctor_check.backup_{state}_fix"
    # Somebody who chose a delay is not told to run the backup every day.
    if state == "late" and health.chosen:
        fix_key = "doctor_check.backup_late_chosen_fix"
    # The Companion hides its reminder list in read-only mode: no advice may name it.
    elif state == "late" and read_only:
        fix_key = "doctor_check.backup_late_read_only_fix"
    if command is None and state in _BACKUP_UNCONFIGURED_STATES:
        fix_key = "backup.notice.invisible_name"
    return DoctorCheck(
        name=_BACKUP_CHECK,
        status="warn" if state in _BACKUP_WARNING_STATES else "ok",
        summary=summary,
        remediation=(None if state == "ok" else t(fix_key, locale=locale, command=command)),
        details=details,
    )


async def _load_client_entries(
    vault_root: Path, clients: Sequence[str] | None
) -> list[RegisteredClientEntry] | None:
    """Read the registered client entries once; ``None`` when unreadable or not inspected."""
    if clients is not None and len(clients) == 0:
        return None
    # Reading the MCP client configs probes installed clients: keep it off the event loop.
    return await asyncio.to_thread(registered_client_entries, vault_root)


async def run_doctor_async(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    clients: Sequence[str] | None = None,
    locale: str | None = None,
    prefetched_note_entries: Mapping[str, tuple[Path, int]] | None = None,
    client_entries: Sequence[RegisteredClientEntry] | None | _Unfetched = _UNFETCHED,
) -> DoctorReport:
    """Inspect a Datacron vault and client environment strictly read-only.

    ``client_entries`` lets a caller that already read the registered MCP client
    entries pass them in; left out, they are read here, once.
    """
    active_locale = locale or DEFAULT_LOCALE
    resolved_vault = vault_root.expanduser().resolve()
    active = settings or get_settings()
    memory_root = effective_memory_root(resolved_vault, settings=active)
    extra_vaults, readable = _served_mounts(resolved_vault, active)

    entries = (
        client_entries
        if not isinstance(client_entries, _Unfetched)
        else await _load_client_entries(resolved_vault, clients)
    )
    borrow = _doctor_memory_borrow(entries, active, resolved_vault, memory_root, extra_vaults)
    check_settings = _borrow_settings(readable, borrow)
    check_memory = borrow.memory_root or memory_root
    memory_check = _memory_root_check(borrow, locale=active_locale)
    client_config_check = _client_config_check(entries, locale=active_locale)

    vault_check = await _check_vault_directory(
        resolved_vault,
        check_settings,
        locale=active_locale,
        prefetched_note_entries=prefetched_note_entries,
    )
    cfg_check, loaded_config = _check_vault_config(
        resolved_vault, check_settings, locale=active_locale
    )
    cfg_check = _flag_read_only_line(
        cfg_check, resolved_vault, check_settings, locale=active_locale
    )
    index_check = await _check_search_index(resolved_vault, check_settings, locale=active_locale)
    write_check = await asyncio.to_thread(
        _check_write_boundary,
        resolved_vault,
        active,
        memory_root,
        extra_vaults,
        locale=active_locale,
        inspect_clients=clients is None or len(clients) > 0,
        runbooks=loaded_config.runbooks if loaded_config is not None else None,
        client_entries=entries,
    )
    runtime_check = _check_durability_and_regex(active, locale=active_locale)
    policy_check = _check_system_policy(locale=active_locale)
    protocol_check = _check_client_protocols(clients, locale=active_locale)
    health_check = await asyncio.to_thread(
        _check_health_scan,
        resolved_vault,
        check_memory,
        extra_vaults,
        locale=active_locale,
    )
    recovery_check = await asyncio.to_thread(
        _check_recovery,
        resolved_vault,
        check_settings,
        locale=active_locale,
    )
    backup_check = await asyncio.to_thread(
        _check_backup,
        resolved_vault,
        check_memory,
        locale=active_locale,
        read_only=active.read_only,
    )

    checks = (
        *((client_config_check,) if client_config_check is not None else ()),
        *((memory_check,) if memory_check is not None else ()),
        vault_check,
        cfg_check,
        index_check,
        write_check,
        runtime_check,
        policy_check,
        protocol_check,
        health_check,
        recovery_check,
        backup_check,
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
    locale: str | None = None,
) -> DoctorReport:
    """Synchronous wrapper around :func:`run_doctor_async`."""
    return asyncio.run(
        run_doctor_async(vault_root, settings=settings, clients=clients, locale=locale)
    )


_PSEUDONYMIZATION_SCHEME: Final[str] = "hmac-sha256-per-bundle"
_PSEUDONYM_KEY_BYTES: Final[int] = 32


@dataclass(frozen=True)
class _Pseudonymizer:
    """Keyed digests shared by every tag of ONE support bundle; the key is never exported."""

    key: bytes = field(repr=False)

    def _digest(self, raw: str) -> str:
        mac = hmac.new(self.key, raw.encode("utf-8"), hashlib.sha256)
        return mac.hexdigest()[:_HASH_PREFIX_CHARS]

    def path(self, raw: str) -> str:
        return f"<path:{self._digest(raw)}>"

    def tail(self, raw: str) -> str:
        """Tag a relative path tail so separator and Windows case spellings agree.

        Case folding follows the platform, not the spelling: deciding it from a
        backslash gave two tags to one tail written both ways on POSIX.
        """
        normalized = raw.replace("\\\\", "/").replace("\\", "/")
        if sys.platform == "win32":
            normalized = normalized.casefold()
        return self.path(normalized)

    def vault_id(self, raw: str) -> str:
        return f"<vault_id:{self._digest(raw)}>"

    def actor(self, raw: str) -> str:
        return f"<actor:{self._digest(raw)}>"

    def extra_vault(self, prefix: str) -> str:
        return f"<extra_vault:{self._digest(prefix)}>"


def _new_pseudonymizer() -> _Pseudonymizer:
    """Create the per-bundle pseudonymizer with a fresh random key."""
    return _Pseudonymizer(secrets.token_bytes(_PSEUDONYM_KEY_BYTES))


def _replace_case_insensitive(text: str, needle: str, tag: str) -> str:
    return re.sub(re.escape(needle), lambda _match: tag, text, flags=re.IGNORECASE)


def _scrub_username(text: str, username: str) -> str:
    """Replace ``username`` only as a whole token, never inside ``<...>`` tags."""
    pattern = re.compile(
        rf"({_SCRUB_TAG_RE})|(?<![\w-])(?<!\w\.){re.escape(username)}(?![\w-])(?!\.\w)",
        re.IGNORECASE,
    )
    return pattern.sub(lambda match: match.group(1) or _USER_TAG, text)


# Scope errors quote the masking folder as spelled in the path, which matches a mount
# prefix without regard to case, so the phrase is scrubbed whatever the platform.
_EXTRA_VAULT_PHRASE_RE: Final[re.Pattern[str]] = re.compile(
    r"(extra read vault (['\"])).*?\2", re.IGNORECASE
)


def _scrub_roots(
    text: str,
    replacements: Sequence[tuple[str, str]],
    pseudonymizer: _Pseudonymizer,
    *,
    username: str | None = None,
) -> str:
    cleaned = text
    fold = sys.platform == "win32"
    for raw_root, tag in replacements:
        if not raw_root:
            continue
        cleaned = (
            _replace_case_insensitive(cleaned, raw_root, tag)
            if fold
            else cleaned.replace(raw_root, tag)
        )
    if username:
        cleaned = _scrub_username(cleaned, username)
    cleaned = _USER_DIR_FALLBACK_RE.sub("<home>", cleaned)
    cleaned = _EXTRA_VAULT_PHRASE_RE.sub(r"\1<extra_vault>\2", cleaned)
    cleaned = _QUOTED_SINGLE_TAIL_RE.sub(
        lambda match: f"{match.group(1)}/{pseudonymizer.tail(match.group(2))}",
        cleaned,
    )
    cleaned = _QUOTED_DOUBLE_TAIL_RE.sub(
        lambda match: f"{match.group(1)}/{pseudonymizer.tail(match.group(2))}",
        cleaned,
    )
    return _TRAILING_REL_PATH_RE.sub(
        lambda match: f"{match.group(1)}/{pseudonymizer.tail(match.group(2))}",
        cleaned,
    )


def _path_spellings(path: Path) -> list[str]:
    """Return every textual form a path can take inside an exception message."""
    plain = str(path)
    # OSError messages embed the filename in repr form, with doubled backslashes.
    return [plain, path.as_posix(), plain.replace("\\", "\\\\")]


def _add_path_replacement(replacements: list[tuple[str, str]], path: Path, tag: str) -> None:
    replacements.extend((spelling, tag) for spelling in _path_spellings(path))
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return
    replacements.extend((spelling, tag) for spelling in _path_spellings(resolved))


def _add_pair_mount_replacements(
    replacements: list[tuple[str, str]], client_paths: _ClientPaths, pseudonymizer: _Pseudonymizer
) -> None:
    """Pseudonymise the mounts a client entry carries: their paths and masking prefixes."""
    for pair in client_paths.pairs:
        for prefix, extra_root in (pair.extra_read_vaults or {}).items():
            _add_path_replacement(replacements, extra_root, pseudonymizer.extra_vault(prefix))


def _anonymize_value(
    value: Any,
    *,
    replacements: Sequence[tuple[str, str]],
    pseudonymizer: _Pseudonymizer,
    username: str | None = None,
    key_name: str = "",
) -> Any:
    if isinstance(value, str):
        if value and key_name in _PATH_HASH_KEYS:
            tagged = pseudonymizer.path(value)
        elif value and key_name in _VAULT_ID_KEYS:
            tagged = pseudonymizer.vault_id(value)
        else:
            tagged = _scrub_roots(value, replacements, pseudonymizer, username=username)
        return tagged
    if isinstance(value, list):
        if key_name in _PATH_LIST_HASH_KEYS:
            return [
                pseudonymizer.path(item) if isinstance(item, str) and item else item
                for item in value
            ]
        return [
            _anonymize_value(
                item, replacements=replacements, pseudonymizer=pseudonymizer, username=username
            )
            for item in value
        ]
    if isinstance(value, dict):
        return {
            (pseudonymizer.actor(str(key)) if key_name in _ACTOR_MAP_KEYS else key): (
                item
                if key_name in _ACTOR_MAP_KEYS
                else _anonymize_value(
                    item,
                    replacements=replacements,
                    pseudonymizer=pseudonymizer,
                    username=username,
                    key_name=str(key),
                )
            )
            for key, item in value.items()
        }
    return value


def _add_borrow_replacements(
    replacements: list[tuple[str, str]], borrow: _MemoryBorrow, pseudonymizer: _Pseudonymizer
) -> None:
    """Scrub the borrowed memory root, and every root a refused borrow names."""
    if borrow.memory_root is not None:
        _add_path_replacement(replacements, borrow.memory_root, "<memory>")
    for conflicting in borrow.conflicting_roots:
        _add_path_replacement(replacements, conflicting, pseudonymizer.path(str(conflicting)))


def _add_runtime_bundle_replacements(
    replacements_list: list[tuple[str, str]],
    *,
    vault_root: Path,
    memory_root: Path | None,
    active: Settings,
    pseudonymizer: _Pseudonymizer,
) -> None:
    """Scrub active write roots, log dir, policy allowed roots, and symlink targets."""
    for write_root in active.write_paths:
        _add_path_replacement(replacements_list, write_root, pseudonymizer.path(str(write_root)))
    _add_path_replacement(
        replacements_list, active.log_dir, pseudonymizer.path(str(active.log_dir))
    )
    try:
        _, loaded_policy = load_system_policy()
    except SystemPolicyError:
        loaded_policy = None
    if loaded_policy is not None:
        for allowed_root in loaded_policy.allowed_write_roots:
            _add_path_replacement(
                replacements_list, allowed_root, pseudonymizer.path(str(allowed_root))
            )
    for maybe_linked in (vault_root, memory_root, *active.write_paths):
        try:
            if maybe_linked is None or not maybe_linked.is_symlink():
                continue
            link_target = maybe_linked.resolve()
        except OSError:
            continue
        _add_path_replacement(replacements_list, link_target, pseudonymizer.path(str(link_target)))


def _without_backup_paths(report: DoctorReport, *, locale: str | None) -> DoctorReport:
    """Strip the folders of the backup check from a bundle that leaves the computer.

    A failure sentence can hold the destination folder, which is under none of the
    roots the bundle knows how to pseudonymize, and a quoted folder of the command
    can escape that replacement.
    """
    active_locale = locale or DEFAULT_LOCALE

    def _strip(check: DoctorCheck) -> DoctorCheck:
        # The sentences about emptied folders name them.
        named = check.details.get("emptied", [])
        summary = check.summary
        for sentence in named:
            summary = summary.replace(f" {sentence}", "")
        details = {key: value for key, value in check.details.items() if key != "emptied"}
        check = replace(check, summary=summary, details=details)
        state = check.details.get("state")
        if state == "failed":
            return replace(
                check,
                summary=t(
                    "doctor_check.backup_failed_bundle",
                    locale=active_locale,
                    reason=check.details["last_error"],
                ),
            )
        memory = "<memory>" if check.details.get("dual") else None
        if state == "moved":
            return replace(
                check,
                summary=t("doctor_check.backup_moved_bundle", locale=active_locale),
                remediation=t(
                    "doctor_check.backup_moved_fix",
                    locale=active_locale,
                    command=configure_command("<vault>", memory),
                ),
            )
        if state in _BACKUP_UNCONFIGURED_STATES:
            return replace(
                check,
                remediation=t(
                    f"doctor_check.backup_{state}_fix",
                    locale=active_locale,
                    command=configure_command("<vault>", memory),
                ),
            )
        return check

    checks = tuple(
        _strip(check) if check.name == _BACKUP_CHECK else check for check in report.checks
    )
    return replace(report, checks=checks)


async def build_support_bundle_async(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    clients: Sequence[str] | None = None,
    locale: str | None = None,
) -> dict[str, Any]:
    """Assemble a pseudonymized, content-free JSON diagnostic bundle for support.

    Paths and actor ids become short HMAC-SHA256 digests keyed with a random per-bundle
    key that is never exported: a support reader cannot read them back nor confirm a
    guessed value, and tags are comparable only inside one bundle.
    """
    pseudonymizer = _new_pseudonymizer()
    resolved_vault = vault_root.expanduser().resolve()
    active = settings or get_settings()
    memory_root = effective_memory_root(resolved_vault, settings=active)
    extra_vaults, readable = _served_mounts(resolved_vault, active)

    client_entries = await _load_client_entries(resolved_vault, clients)
    borrow = _doctor_memory_borrow(
        client_entries, active, resolved_vault, memory_root, extra_vaults
    )
    check_settings = _borrow_settings(readable, borrow)

    prefetched_entries: Mapping[str, tuple[Path, int]] | None = None
    if resolved_vault.is_dir():
        try:
            prefetched_entries = await build_configured_reader(
                resolved_vault, read_only=True, settings=check_settings
            ).stat_notes()
        except (OSError, ValueError, ValidationError, yaml.YAMLError):
            prefetched_entries = None

    client_paths = _resolve_client_paths(
        client_entries, active, resolved_vault, memory_root, extra_vaults
    )
    doctor_report = await run_doctor_async(
        resolved_vault,
        settings=active,
        clients=clients,
        locale=locale,
        prefetched_note_entries=prefetched_entries,
        client_entries=client_entries,
    )
    doctor_report = _without_backup_paths(doctor_report, locale=locale)
    stats_report = await compute_vault_stats_async(
        resolved_vault,
        settings=check_settings,
        prefetched_note_entries=prefetched_entries,
    )

    replacements_list: list[tuple[str, str]] = []
    _add_path_replacement(replacements_list, vault_root, "<vault>")
    _add_path_replacement(replacements_list, Path.home(), "<home>")
    if memory_root is not None:
        _add_path_replacement(replacements_list, memory_root, "<memory>")
    _add_borrow_replacements(replacements_list, borrow, pseudonymizer)
    if active.runbook_vault is not None:
        _add_path_replacement(replacements_list, active.runbook_vault, "<runbook_vault>")
    for pair in client_paths.pairs:
        if pair.memory_root is not None:
            _add_path_replacement(replacements_list, pair.memory_root, "<memory>")
        _add_path_replacement(
            replacements_list, pair.effective_runbook_vault(resolved_vault), "<runbook_vault>"
        )
    for prefix, extra_root in extra_vaults.items():
        _add_path_replacement(replacements_list, extra_root, pseudonymizer.extra_vault(prefix))
    _add_pair_mount_replacements(replacements_list, client_paths, pseudonymizer)
    _add_runtime_bundle_replacements(
        replacements_list,
        vault_root=vault_root,
        memory_root=memory_root,
        active=active,
        pseudonymizer=pseudonymizer,
    )
    for check in doctor_report.checks:
        for detail_key in ("policy_path", "ripgrep_path"):
            raw_val = check.details.get(detail_key)
            if isinstance(raw_val, str) and raw_val:
                _add_path_replacement(replacements_list, Path(raw_val), pseudonymizer.path(raw_val))
    for candidate_path in (
        resolve_system_policy_path()[0],
        default_system_policy_path(),
    ):
        hashed = pseudonymizer.path(str(candidate_path))
        _add_path_replacement(replacements_list, candidate_path, hashed)
    if active.ripgrep_path and active.ripgrep_path != "rg":
        hashed_rg = pseudonymizer.path(active.ripgrep_path)
        _add_path_replacement(replacements_list, Path(active.ripgrep_path), hashed_rg)
    username = Path.home().name
    scrub_username: str | None = (
        username
        if len(username) >= _MIN_USERNAME_SCRUB_CHARS
        and username.casefold() not in _GENERIC_USERNAMES
        else None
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
    anonymized = _anonymize_value(
        raw_bundle,
        replacements=replacements_list,
        pseudonymizer=pseudonymizer,
        username=scrub_username,
    )
    anonymized_dict = anonymized if isinstance(anonymized, dict) else {}
    redacted = SecretRedactor.from_settings(active).redact_value(anonymized_dict)
    result = dict(redacted) if isinstance(redacted, dict) else anonymized_dict
    result["pseudonymization"] = _PSEUDONYMIZATION_SCHEME
    return result


def build_support_bundle(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    clients: Sequence[str] | None = None,
    locale: str | None = None,
) -> dict[str, Any]:
    """Synchronous wrapper around :func:`build_support_bundle_async`."""
    return asyncio.run(
        build_support_bundle_async(vault_root, settings=settings, clients=clients, locale=locale)
    )
