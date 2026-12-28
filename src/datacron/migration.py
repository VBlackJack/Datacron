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
"""Atomic single-vault to Dual-Vault migration (`datacron migrate-memory`)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import unicodedata
from collections.abc import AsyncIterator, Sequence
from contextlib import ExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final
from uuid import uuid4

import yaml

from datacron.bootstrap import initialize_vault
from datacron.core.config import (
    COMPANION_STATE_DIR_NAME,
    HISTORY_DIR_NAME,
    INDEX_DIR_NAME,
    MEMORY_ROOT_SUBFOLDERS,
    MEMORY_SUBFOLDER_NAME,
    OPLOG_DIR_NAME,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    Settings,
    VaultConfig,
    enforce_system_policy,
    get_settings,
    load_vault_config,
)
from datacron.core.durability import (
    UnexpectedRecoveryEntryError,
    atomic_durable_write,
    is_os_metadata_file,
)
from datacron.core.logger import get_logger
from datacron.core.operation_log import OperationJournal
from datacron.core.paths import PathConfinementError, is_link_stat, sidecar_vault_config
from datacron.core.policy import is_surely_within, load_system_policy
from datacron.core.vault import ULID_SIDECAR_FILENAME
from datacron.core.vault_writer import FilesystemVaultWriter, VaultLockBusyError
from datacron.i18n import DEFAULT_LOCALE, t
from datacron.indexing.rebuild import rebuild_index_atomic
from datacron.installers.mcp_clients import SERVER_NAME
from datacron.setup_wizard import (
    CLIENT_NONE,
    INSTALL_SCOPE_BOTH,
    SetupPlan,
    clients_using_source,
    default_write_paths,
    run_setup,
)

if TYPE_CHECKING:
    from datacron.installers.mcp_clients import InstallOutcome

__all__ = [
    "COPY_MANIFEST_FILENAME",
    "MigrationError",
    "MigrationResult",
    "SymlinkDetectedError",
    "client_reconfiguration_failed",
    "migrate_memory_to_dedicated_vault",
    "migrate_vault_to_dual",
]

_EXCLUDED_SIDECAR_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".lock", ".db", ".db-wal", ".db-shm", ".rebuild"}
)
# Sidecar entries that belong to this machine's process state, never to the migrated vault.
_LOCKS_DIR_NAME: Final[str] = "locks"
_INDEX_DIR_NAME: Final[str] = INDEX_DIR_NAME
_LOGS_DIR_NAME: Final[str] = "logs"
_SCRUBBER_DIR_NAME: Final[str] = "scrubber"
# Suffix JsonIdStore gives the identity file it merges after a vault migration.
_MIGRATED_SUFFIX: Final[str] = ".migrated"
_EXCLUDED_SIDECAR_DIRS: Final[frozenset[str]] = frozenset({_INDEX_DIR_NAME, _LOCKS_DIR_NAME})
# The writer-wide lock every note transaction takes first (see FilesystemVaultWriter).
_MUTATION_LOCK_KEY: Final[str] = "mutation"
# Kept in the destination sidecar: the SHA-256 of every file a previous run wrote, so a
# retry can tell its own earlier copy from a file somebody else put there.
COPY_MANIFEST_FILENAME: Final[str] = "migration-manifest.json"
_COPY_MANIFEST_VERSION: Final[int] = 1
_LOGGER = get_logger(__name__)
# Manifest key set once a copy pass has put every file it lists in the destination.
_COPY_COMPLETE_KEY: Final[str] = "complete"
# Destination sidecar folder that receives copies taken out of the memory vault.
_BACKUPS_DIR_NAME: Final[str] = "backups"
_VANISHED_BACKUP_PREFIX: Final[str] = "vanished-"
_BACKUP_TIMESTAMP: Final[str] = "%Y%m%dT%H%M%S%fZ"
# Enough to tell two backups apart, short enough to keep long note paths usable on Windows.
_BACKUP_SUFFIX_LENGTH: Final[int] = 8
# Source entries are renamed under this prefix inside the source sidecar before deletion.
TOMBSTONE_PREFIX: Final[str] = "migration-tombstone-"
# Sidecar entries whose source copy legitimately diverges from the memory vault once the
# clients write there: a cleanup-only run does not compare them.
_DIVERGING_SIDECAR_ENTRIES: Final[frozenset[str]] = frozenset(
    {
        OPLOG_DIR_NAME,
        HISTORY_DIR_NAME,
        COMPANION_STATE_DIR_NAME,
        INDEX_DIR_NAME,
        _LOCKS_DIR_NAME,
        _LOGS_DIR_NAME,
        _SCRUBBER_DIR_NAME,
        ULID_SIDECAR_FILENAME,
        f"{ULID_SIDECAR_FILENAME}{_MIGRATED_SUFFIX}",
    }
)
# Error and warning messages list at most this many paths.
_MAX_LISTED_PATHS: Final[int] = 10


class MigrationError(ValueError):
    """Raised when a Dual-Vault migration preflight or verification check fails."""


class SymlinkDetectedError(MigrationError, PathConfinementError):
    """Raised when a symlink or Windows reparse point is encountered during migration."""


@dataclass(frozen=True, slots=True)
class MigrationResult:
    """Verified outcome of splitting a single vault into Docs + Memory vaults."""

    vault_path: Path
    memory_vault_path: Path
    copied_sidecar_files: int
    copied_memory_files: int
    verified_files: int
    indexed_notes: int
    indexed_chunks: int
    source_cleaned: bool
    client_installs: list[InstallOutcome] = field(default_factory=list)
    client_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    resumed_files: int = 0
    # True when a requested cleanup was refused because an MCP client entry still uses the source.
    cleanup_blocked_by_clients: bool = False


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def should_skip_sidecar_file(rel_path: Path) -> bool:
    if rel_path.parts and rel_path.parts[0] in _EXCLUDED_SIDECAR_DIRS:
        return True
    if rel_path.parts and rel_path.parts[0].startswith(TOMBSTONE_PREFIX):
        return True
    if rel_path.as_posix() == COPY_MANIFEST_FILENAME:
        return True
    return any(rel_path.name.endswith(suffix) for suffix in _EXCLUDED_SIDECAR_SUFFIXES)


def holds_notes(tombstone: Path) -> bool:
    """Return whether a tombstone still holds at least one memory file.

    A tombstone swept into a later one is looked into as well. Note paths mirrored
    elsewhere in a sidecar, such as in its history, do not count.
    """
    for root_str, _dirnames, filenames in os.walk(
        tombstone, onerror=_raise_walk_error, followlinks=False
    ):
        parts = list(Path(root_str).relative_to(tombstone).parts)
        while parts and parts[0].startswith(TOMBSTONE_PREFIX):
            del parts[0]
        if filenames and parts and parts[0] in MEMORY_ROOT_SUBFOLDERS:
            return True
    return False


def _refuse_stranded_notes(resolved_vault: Path, *, locale: str = DEFAULT_LOCALE) -> None:
    """Refuse while an earlier tombstone may hold the only copy of a note.

    The next quarantine would move that tombstone into the new one and delete it
    without comparing it: an undo that failed, or a crash between the move and the
    comparison, leaves the notes nowhere else.
    """
    sidecar = resolved_vault / SIDECAR_DIR_NAME
    for tombstone in sorted(sidecar.glob(f"{TOMBSTONE_PREFIX}*")):
        if tombstone.is_dir() and holds_notes(tombstone):
            raise MigrationError(
                t(
                    "migration.error.stranded_notes",
                    locale=locale,
                    path=tombstone,
                    vault=resolved_vault,
                )
            )


def _validate_migration_roots(
    vault_root: Path,
    memory_root: Path,
    *,
    locale: str = DEFAULT_LOCALE,
) -> tuple[Path, Path]:
    resolved_vault = vault_root.expanduser().resolve()
    resolved_memory = memory_root.expanduser().resolve()
    home_root = Path.home().expanduser().resolve()
    if home_root in {resolved_vault, resolved_memory}:
        raise MigrationError(t("cli.migrate_memory.error.unsafe_home_root", locale=locale))
    if not resolved_vault.is_dir():
        raise NotADirectoryError(
            t("cli.migrate_memory.error.vault_not_found", locale=locale, path=str(resolved_vault))
        )
    if resolved_vault == resolved_memory:
        raise MigrationError(t("cli.migrate_memory.same_root", locale=locale, path=resolved_vault))
    if resolved_memory.is_relative_to(resolved_vault) or resolved_vault.is_relative_to(
        resolved_memory
    ):
        raise MigrationError(
            t(
                "cli.migrate_memory.overlapping_roots",
                locale=locale,
                vault=resolved_vault,
                memory_vault=resolved_memory,
            )
        )
    # Checked before the source is judged: after an interrupted cleanup the sidecar
    # and the notes may both sit in the tombstone.
    _refuse_stranded_notes(resolved_vault, locale=locale)
    has_sidecar = (resolved_vault / SIDECAR_DIR_NAME / "VAULT.yaml").exists()
    has_memory = (resolved_vault / MEMORY_SUBFOLDER_NAME).exists()
    if not has_sidecar and not has_memory:
        raise MigrationError(
            t("cli.migrate_memory.missing_source", locale=locale, vault=resolved_vault)
        )
    return resolved_vault, resolved_memory


def _raise_walk_error(error: OSError) -> None:
    """Fail on a folder that cannot be listed: ``os.walk`` would skip it silently.

    A skipped subfolder was neither copied nor compared, then deleted with the source.
    """
    raise error


def _collect_tree_pairs(
    src_dir: Path,
    dst_dir: Path,
    prefix_name: str,
    *,
    skip_sidecar_excludes: bool,
    locale: str = DEFAULT_LOCALE,
) -> list[tuple[Path, Path, str]]:
    try:
        dir_stat = os.lstat(src_dir)
    except FileNotFoundError:
        return []
    if is_link_stat(dir_stat):
        raise SymlinkDetectedError(t("migration.error.symlink", locale=locale, path=src_dir))
    if not stat.S_ISDIR(dir_stat.st_mode):
        return []

    pairs: list[tuple[Path, Path, str]] = []
    for root_str, dirnames, filenames in os.walk(
        src_dir, onerror=_raise_walk_error, followlinks=False
    ):
        root_path = Path(root_str)
        dirnames.sort()
        for dirname in dirnames:
            dir_entry = root_path / dirname
            if is_link_stat(os.lstat(dir_entry)):
                raise SymlinkDetectedError(
                    t("migration.error.symlink", locale=locale, path=dir_entry)
                )
        for filename in sorted(filenames):
            file_entry = root_path / filename
            file_stat = os.lstat(file_entry)
            if is_link_stat(file_stat):
                raise SymlinkDetectedError(
                    t("migration.error.symlink", locale=locale, path=file_entry)
                )
            if not stat.S_ISREG(file_stat.st_mode):
                continue
            rel_in_dir = file_entry.relative_to(src_dir)
            if skip_sidecar_excludes and should_skip_sidecar_file(rel_in_dir):
                continue
            rel_label = (Path(prefix_name) / rel_in_dir).as_posix()
            dst_file = dst_dir / rel_in_dir
            pairs.append((file_entry, dst_file, rel_label))
    return pairs


def _collect_migration_pairs(
    resolved_vault: Path,
    resolved_memory: Path,
    *,
    locale: str = DEFAULT_LOCALE,
) -> tuple[list[tuple[Path, Path, str]], list[tuple[Path, Path, str]]]:
    sidecar_pairs = _collect_tree_pairs(
        resolved_vault / SIDECAR_DIR_NAME,
        resolved_memory / SIDECAR_DIR_NAME,
        SIDECAR_DIR_NAME,
        skip_sidecar_excludes=True,
        locale=locale,
    )
    # Every folder the memory vault holds moves with it: a _runbooks left in the
    # docs vault would be masked by the memory vault's, and so become invisible.
    memory_pairs = [
        pair
        for subfolder in MEMORY_ROOT_SUBFOLDERS
        for pair in _collect_tree_pairs(
            resolved_vault / subfolder,
            resolved_memory / subfolder,
            subfolder,
            skip_sidecar_excludes=False,
            locale=locale,
        )
    ]
    return sidecar_pairs, memory_pairs


def _copy_manifest_path(resolved_memory: Path) -> Path:
    return resolved_memory / SIDECAR_DIR_NAME / COPY_MANIFEST_FILENAME


def _read_copy_manifest(resolved_memory: Path) -> dict[str, str]:
    """Return the per-file hashes a previous run wrote, or nothing when unreadable."""
    manifest_path = _copy_manifest_path(resolved_memory)
    try:
        decoded = json.loads(manifest_path.read_bytes().decode("utf-8"))
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(decoded, dict) or decoded.get("version") != _COPY_MANIFEST_VERSION:
        return {}
    files = decoded.get("files")
    if not isinstance(files, dict):
        return {}
    return {str(key): str(value) for key, value in files.items() if isinstance(value, str)}


def _copy_completion(resolved_memory: Path) -> bool | None:
    """Return whether the last copy pass finished; ``None`` when the manifest predates that."""
    try:
        decoded = json.loads(_copy_manifest_path(resolved_memory).read_bytes().decode("utf-8"))
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    mark = decoded.get(_COPY_COMPLETE_KEY) if isinstance(decoded, dict) else None
    return mark if isinstance(mark, bool) else None


def _write_copy_manifest(resolved_memory: Path, files: dict[str, str], *, complete: bool) -> None:
    manifest_path = _copy_manifest_path(resolved_memory)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": _COPY_MANIFEST_VERSION,
        _COPY_COMPLETE_KEY: complete,
        "files": dict(sorted(files.items())),
    }
    atomic_durable_write(manifest_path, (json.dumps(payload, indent=2) + "\n").encode("utf-8"))


def _copy_and_verify_pairs(
    pairs: list[tuple[Path, Path, str]],
    resolved_memory: Path,
    *,
    locale: str = DEFAULT_LOCALE,
) -> tuple[int, int]:
    """Copy every pair and verify it, resuming over a previous run's unchanged copy.

    A destination file is overwritable only when it already holds the source bytes or
    the exact bytes a previous run recorded in the copy manifest. Anything else was
    written by somebody else and stops the migration before a single byte is copied.
    The manifest is written before the copy, so a run interrupted mid-copy can resume,
    and is marked complete only once every file has reached the destination. A file
    about to be overwritten keeps its recorded digest until the new bytes are verified:
    the manifest never vouches for bytes the destination has not held.
    """
    previous = _read_copy_manifest(resolved_memory)
    interrupted = _copy_completion(resolved_memory) is False
    planned: dict[str, str] = dict(previous)
    resumed = 0
    for src_file, dst_file, rel_label in pairs:
        source_digest = _sha256_file(src_file)
        if not dst_file.exists():
            planned[rel_label] = source_digest
            continue
        if not dst_file.is_file():
            raise MigrationError(
                t("cli.migrate_memory.target_conflict", locale=locale, rel_path=rel_label)
            )
        dest_digest = _sha256_file(dst_file)
        if dest_digest == source_digest:
            planned[rel_label] = source_digest
            resumed += 1
            continue
        if previous.get(rel_label) != dest_digest:
            raise MigrationError(
                t("cli.migrate_memory.target_conflict", locale=locale, rel_path=rel_label)
            )
    if pairs:
        _write_copy_manifest(resolved_memory, planned, complete=False)
    verified = 0
    try:
        for src_file, dst_file, rel_label in pairs:
            raw_bytes = src_file.read_bytes()
            expected_digest = hashlib.sha256(raw_bytes).hexdigest()
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            if not dst_file.is_file() or _sha256_file(dst_file) != expected_digest:
                atomic_durable_write(dst_file, raw_bytes)
            if _sha256_file(dst_file) != expected_digest:
                raise MigrationError(
                    t("cli.migrate_memory.hash_mismatch", locale=locale, rel_path=rel_label)
                )
            planned[rel_label] = expected_digest
            verified += 1
    except BaseException:
        # Keep what was verified, so a rerun still recognizes those files as ours.
        if pairs:
            with suppress(OSError):
                _write_copy_manifest(resolved_memory, planned, complete=False)
        raise
    if pairs:
        # A label with no destination file was never copied by this pass: forget it, so
        # the mark never vouches for a file an interrupted run only planned. After an
        # interrupted pass, a label this one did not copy must also still hold the
        # recorded bytes: another file may have appeared where the copy never arrived.
        current = {rel_label for _src_file, _dst_file, rel_label in pairs}
        arrived = {
            label: digest
            for label, digest in planned.items()
            if (resolved_memory / label).is_file()
            and (
                not interrupted
                or label in current
                or _sha256_file(resolved_memory / label) == digest
            )
        }
        _write_copy_manifest(resolved_memory, arrived, complete=True)
    return verified, resumed


def _name_key(rel_label: str) -> str:
    """Fold what a filesystem may fold in a file name: case and Unicode form."""
    return unicodedata.normalize("NFC", rel_label).casefold()


def _vanished_labels(
    resolved_vault: Path,
    resolved_memory: Path,
    recorded: dict[str, str],
    memory_pairs: list[tuple[Path, Path, str]],
) -> list[str]:
    """Return the recorded copies, still unchanged, of files the source no longer has."""
    current = {rel_label for _src_file, _dst_file, rel_label in memory_pairs}
    folded: dict[str, list[Path]] = {}
    for _src_file, dst_file, rel_label in memory_pairs:
        folded.setdefault(_name_key(rel_label), []).append(dst_file)
    vanished: list[str] = []
    for rel_label, digest in recorded.items():
        rel_path = Path(rel_label)
        if rel_label in current or rel_path.parts[0] not in MEMORY_ROOT_SUBFOLDERS:
            continue
        # lexists, not the label set: a rename that only changes case is the same file.
        if ".." in rel_path.parts or os.path.lexists(resolved_vault / rel_path):
            continue
        destination = resolved_memory / rel_path
        if not destination.is_file() or destination.is_symlink():
            continue
        # A case-only rename from a case-sensitive source: on this destination the old
        # name and the file just copied are one and the same.
        if any(
            dst_file.is_file() and os.path.samefile(destination, dst_file)
            for dst_file in folded.get(_name_key(rel_label), [])
        ):
            continue
        if _sha256_file(destination) == digest:
            vanished.append(rel_label)
    return vanished


def _remove_vanished_copies(
    resolved_vault: Path,
    resolved_memory: Path,
    memory_pairs: list[tuple[Path, Path, str]],
    warnings: list[str],
    *,
    locale: str = DEFAULT_LOCALE,
) -> None:
    """Set aside copies of notes that were renamed or deleted in the source since a run.

    A renamed note left its old copy beside the new one, two files with one
    identity, and the rebuild then failed for good. Only a file the manifest
    recorded and that still holds exactly those bytes is moved, into a dated backup
    folder: nothing is unlinked. The source must still be the vault that was copied:
    once cleaned, a ``_memory`` folder recreated there says nothing about what the
    memory vault should hold. A source with no memory file at all is taken for an
    empty, unsynced or unmounted one, not for a deletion of everything.
    """
    source_id = _vault_identity(resolved_vault)
    if source_id is None or source_id != _vault_identity(resolved_memory):
        return
    recorded = _read_copy_manifest(resolved_memory)
    vanished = _vanished_labels(resolved_vault, resolved_memory, recorded, memory_pairs)
    if not vanished:
        return
    if not memory_pairs:
        warnings.append(
            t(
                "migration.warning.source_without_memory",
                locale=locale,
                vault=resolved_vault,
                count=len(vanished),
            )
        )
        return
    stamp = datetime.now(UTC).strftime(_BACKUP_TIMESTAMP)
    backup = (
        resolved_memory
        / SIDECAR_DIR_NAME
        / _BACKUPS_DIR_NAME
        / f"{_VANISHED_BACKUP_PREFIX}{stamp}-{uuid4().hex[:_BACKUP_SUFFIX_LENGTH]}"
    )
    for rel_label in vanished:
        target = backup / rel_label
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(resolved_memory / rel_label, target)
        del recorded[rel_label]
    _write_copy_manifest(resolved_memory, recorded, complete=True)
    warnings.append(
        t(
            "migration.warning.vanished_copies_removed",
            locale=locale,
            count=len(vanished),
            paths=", ".join(vanished[:_MAX_LISTED_PATHS]),
            backup=backup,
        )
    )


def _vault_identity(root: Path) -> str | None:
    """Return the ``vault_id`` of the sidecar under ``root``, or ``None``."""
    try:
        config = load_vault_config(root / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME)
    except (ValueError, TypeError, OSError, yaml.YAMLError):
        return None
    return None if config is None or config.vault_id is None else str(config.vault_id)


def _record_destination_hashes(
    pairs: list[tuple[Path, Path, str]],
    resolved_memory: Path,
) -> None:
    """Record the destination bytes as left by this run (initialization and rebuild included)."""
    recorded = _read_copy_manifest(resolved_memory)
    for _src_file, dst_file, rel_label in pairs:
        if dst_file.is_file():
            recorded[rel_label] = _sha256_file(dst_file)
    if pairs:
        _write_copy_manifest(resolved_memory, recorded, complete=True)


def _source_settings(base: Settings, resolved_vault: Path) -> Settings:
    return base.model_copy(
        update={
            "vault_root": resolved_vault,
            "memory_root": None,
            "read_paths": [resolved_vault],
            "write_paths": [resolved_vault],
            "read_only": False,
        }
    )


def _load_source_vault_config(resolved_vault: Path, settings: Settings) -> VaultConfig:
    try:
        return load_vault_config(sidecar_vault_config(resolved_vault, settings=settings)) or (
            VaultConfig()
        )
    except (ValueError, TypeError, OSError):
        return VaultConfig()


async def _refuse_pending_operations(
    writer: FilesystemVaultWriter,
    resolved_vault: Path,
    vault_cfg: VaultConfig,
    *,
    locale: str = DEFAULT_LOCALE,
) -> None:
    journal = OperationJournal(
        resolved_vault,
        retention_days=vault_cfg.history_retention_days,
        history_mode=vault_cfg.history_mode,
    )
    try:
        pending_paths, stray = journal.scan_pending()
        pending_batches = await writer.has_pending_organization_batches()
    except UnexpectedRecoveryEntryError as exc:
        raise MigrationError(
            t(
                "migration.error.pending_operations",
                locale=locale,
                vault=resolved_vault,
                count=len(exc.entries),
            )
        ) from exc
    count = len(pending_paths) + len(stray) + (1 if pending_batches else 0)
    if count:
        raise MigrationError(
            t(
                "migration.error.pending_operations",
                locale=locale,
                vault=resolved_vault,
                count=count,
            )
        )


@asynccontextmanager
async def _source_write_lock(
    resolved_vault: Path,
    base: Settings,
    *,
    locale: str = DEFAULT_LOCALE,
) -> AsyncIterator[None]:
    """Hold the source vault's writer-wide mutation lock for the whole migration window.

    Every note transaction of a single-vault server takes this lock first, so no write
    can land in the source between the copy, its verification and the cleanup. A source
    with pending operation-journal entries is refused: those entries would be copied as
    pending into the memory vault and replayed against a layout they were not written for.
    """
    settings = _source_settings(base, resolved_vault)
    vault_cfg = _load_source_vault_config(resolved_vault, settings)
    writer = FilesystemVaultWriter(resolved_vault, settings, vault_cfg)
    with ExitStack() as stack:
        try:
            # The writer exposes no public lock for maintenance spanning many files;
            # this is the exact lock its own transactions take first.
            stack.enter_context(writer._advisory_lock(_MUTATION_LOCK_KEY))
        except VaultLockBusyError as exc:
            raise MigrationError(
                t("migration.error.lock_busy", locale=locale, vault=resolved_vault)
            ) from exc
        await _refuse_pending_operations(writer, resolved_vault, vault_cfg, locale=locale)
        yield


def _quarantine_source(
    resolved_vault: Path, *, locale: str = DEFAULT_LOCALE
) -> tuple[Path, list[tuple[Path, Path]]]:
    """Move the source sidecar, `_memory/` and `_runbooks/` into one tombstone, or move nothing.

    Each move is a same-volume rename, so it either happens whole or not at all. The
    index directory goes first: an index database held open by a running server makes
    that rename fail before anything else has moved. On any failure every completed move
    is undone, so the source is left exactly as it was; a move that cannot be undone is
    named in the error, with where its content now lives.
    """
    src_sidecar = resolved_vault / SIDECAR_DIR_NAME
    src_sidecar.mkdir(parents=True, exist_ok=True)
    # Again, under the write lock: a run that held it may have just stranded notes.
    _refuse_stranded_notes(resolved_vault, locale=locale)
    tombstone = src_sidecar / f"{TOMBSTONE_PREFIX}{uuid4().hex}"
    tombstone.mkdir()
    entries = sorted(
        (
            entry
            for entry in src_sidecar.iterdir()
            if entry.name not in {_LOCKS_DIR_NAME, tombstone.name}
        ),
        key=lambda entry: (entry.name != _INDEX_DIR_NAME, entry.name),
    )
    moves = [(entry, tombstone / entry.name) for entry in entries]
    for subfolder in MEMORY_ROOT_SUBFOLDERS:
        src_memory = resolved_vault / subfolder
        if os.path.lexists(src_memory):
            moves.append((src_memory, tombstone / subfolder))
    completed: list[tuple[Path, Path]] = []
    for original, target in moves:
        try:
            os.replace(original, target)
        except OSError as exc:
            stranded = _undo_moves(completed)
            if stranded:
                raise MigrationError(
                    t(
                        "migration.error.cleanup_rollback_incomplete",
                        locale=locale,
                        path=original,
                        detail=exc,
                        stranded="; ".join(stranded),
                    )
                ) from exc
            with suppress(OSError):
                tombstone.rmdir()
            raise MigrationError(
                t("migration.error.cleanup_blocked", locale=locale, path=original, detail=exc)
            ) from exc
        completed.append((original, target))
    return tombstone, completed


def _undo_moves(completed: list[tuple[Path, Path]]) -> list[str]:
    """Undo every completed move, newest first; return ``original <- current`` for failures."""
    stranded: list[str] = []
    for done_original, done_target in reversed(completed):
        try:
            # A writer may have recreated the entry since the move: never replace it.
            if os.path.lexists(done_original):
                raise FileExistsError(done_original)
            os.replace(done_target, done_original)
        except OSError:
            stranded.append(f"{done_original} <- {done_target}")
    return stranded


def _delete_tree(root: Path) -> list[str]:
    """Delete ``root`` bottom-up, clearing read-only bits; return the paths left behind."""
    left: list[str] = []

    def _remove(path: Path, *, directory: bool) -> None:
        try:
            if directory:
                path.rmdir()
            else:
                path.unlink()
        except PermissionError:
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
                if directory:
                    path.rmdir()
                else:
                    path.unlink()
            except OSError:
                left.append(str(path))
        except OSError:
            left.append(str(path))

    for current, dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
        current_path = Path(current)
        for filename in filenames:
            _remove(current_path / filename, directory=False)
        for dirname in dirnames:
            child = current_path / dirname
            if os.path.lexists(child):
                _remove(child, directory=not os.path.islink(child))
    if os.path.lexists(root):
        _remove(root, directory=True)
    return left


def _remove_lock_leftovers(resolved_vault: Path) -> None:
    """Remove the emptied source sidecar once the lock is released, if nothing else remains."""
    src_sidecar = resolved_vault / SIDECAR_DIR_NAME
    locks_dir = src_sidecar / _LOCKS_DIR_NAME
    try:
        if locks_dir.is_dir():
            for lock_file in locks_dir.iterdir():
                lock_file.unlink()
            locks_dir.rmdir()
        src_sidecar.rmdir()
    except OSError:
        return


def _memory_file_is_copied(
    src_file: Path,
    dst_file: Path,
    rel_label: str,
    manifest: dict[str, str],
    complete: bool | None,
) -> bool:
    """Return whether deleting a source memory file loses nothing.

    It is byte-identical to its destination copy, or still holds the exact bytes a
    finished pass copied (the destination copy may have been edited, renamed or
    deleted since). The manifest is written before the copy, so after an interrupted
    pass it vouches for nothing; a manifest from before the completion mark only
    vouches for a file the destination has.
    """
    source_digest = _sha256_file(src_file)
    if dst_file.is_file():
        if _sha256_file(dst_file) == source_digest:
            return True
        return complete is not False and manifest.get(rel_label) == source_digest
    return complete is True and manifest.get(rel_label) == source_digest


def _changed_since_copy(
    tombstone: Path,
    resolved_memory: Path,
    *,
    locale: str = DEFAULT_LOCALE,
) -> list[str]:
    """Return the quarantined memory files the memory vault does not hold.

    The write lock stops Datacron only: an editor or a sync tool can add or change a
    note between the copy and the quarantine, and deleting it then would lose it.
    Sidecar files are not compared, running servers rewrite them.
    """
    manifest = _read_copy_manifest(resolved_memory)
    complete = _copy_completion(resolved_memory)
    changed: list[str] = []
    for subfolder in MEMORY_ROOT_SUBFOLDERS:
        pairs = _collect_tree_pairs(
            tombstone / subfolder,
            resolved_memory / subfolder,
            subfolder,
            skip_sidecar_excludes=False,
            locale=locale,
        )
        changed.extend(
            rel_label
            for src_file, dst_file, rel_label in pairs
            if not _memory_file_is_copied(src_file, dst_file, rel_label, manifest, complete)
        )
    return changed


def _clean_source(
    resolved_vault: Path,
    resolved_memory: Path,
    warnings: list[str],
    *,
    locale: str = DEFAULT_LOCALE,
) -> bool:
    """Quarantine, verify then delete the source; return whether the source is fully gone.

    A refusal to move (the source is intact), a note that changed since the copy (the
    move is undone) or an incomplete deletion is reported as a warning: by then the
    copy, the reindex and the client reconfiguration have succeeded, and failing the
    whole call would hide that.
    """
    try:
        tombstone, moves = _quarantine_source(resolved_vault, locale=locale)
    except MigrationError as exc:
        warnings.append(str(exc))
        return False
    try:
        changed = _changed_since_copy(tombstone, resolved_memory, locale=locale)
        detail = ", ".join(changed[:_MAX_LISTED_PATHS])
    except (MigrationError, OSError) as exc:
        # Unverifiable is treated as changed: keeping the source loses nothing.
        changed, detail = [str(tombstone)], str(exc)
    if changed:
        stranded = _undo_moves(moves)
        kept = "; ".join(stranded[:_MAX_LISTED_PATHS])
        if any((tombstone / name).exists() for name in MEMORY_ROOT_SUBFOLDERS):
            warnings.append(
                t(
                    "migration.warning.source_not_restored",
                    locale=locale,
                    count=len(changed),
                    paths=detail,
                    path=tombstone,
                    stranded=kept,
                )
            )
            return False
        warnings.append(
            t("migration.warning.source_changed", locale=locale, count=len(changed), paths=detail)
        )
        if stranded:
            warnings.append(
                t(
                    "migration.warning.quarantine_kept",
                    locale=locale,
                    path=tombstone,
                    stranded=kept,
                )
            )
        else:
            with suppress(OSError):
                tombstone.rmdir()
        return False
    left = _delete_tree(tombstone)
    if left:
        warnings.append(
            t(
                "migration.warning.tombstone_left",
                locale=locale,
                path=tombstone,
                detail="; ".join(left[:_MAX_LISTED_PATHS]),
            )
        )
        return False
    return True


def _verify_cleanup_matches_destination(
    resolved_vault: Path,
    resolved_memory: Path,
    *,
    locale: str = DEFAULT_LOCALE,
) -> list[str]:
    """Refuse a cleanup-only run unless deleting the source loses nothing.

    Returns the source memory files the memory vault no longer has, renamed or deleted
    there since a finished copy. A memory vault with no memory file left at all is
    refused: that is a lost or unsynced folder rather than editing.

    Every source `_memory/` file must be byte-identical to its destination copy, or still
    hold the exact bytes a previous run copied (the destination copy may have been edited
    since the switch). Sidecar state that legitimately diverges after the switch (journal,
    history, index, identities, logs) is ignored; any other sidecar file must have been
    copied at least once.
    """
    manifest = _read_copy_manifest(resolved_memory)
    if not manifest or not (resolved_memory / SIDECAR_DIR_NAME / "VAULT.yaml").is_file():
        raise MigrationError(
            t("migration.error.cleanup_without_copy", locale=locale, memory_vault=resolved_memory)
        )
    sidecar_pairs, memory_pairs = _collect_migration_pairs(
        resolved_vault, resolved_memory, locale=locale
    )
    complete = _copy_completion(resolved_memory)
    differing = [
        rel_label
        for src_file, dst_file, rel_label in memory_pairs
        if not _memory_file_is_copied(src_file, dst_file, rel_label, manifest, complete)
    ]
    for _src_file, dst_file, rel_label in sidecar_pairs:
        if rel_label.split("/")[1] in _DIVERGING_SIDECAR_ENTRIES:
            continue
        if not dst_file.is_file() and not (complete is True and rel_label in manifest):
            differing.append(rel_label)
    if differing:
        shown = ", ".join(differing[:_MAX_LISTED_PATHS])
        raise MigrationError(
            t(
                "migration.error.cleanup_source_differs",
                locale=locale,
                count=len(differing),
                paths=shown,
            )
        )
    notes = [pair for pair in memory_pairs if not is_os_metadata_file(pair[0])]
    if notes and not _holds_memory_files(resolved_memory):
        raise MigrationError(
            t(
                "migration.error.cleanup_memory_vault_empty",
                locale=locale,
                memory_vault=resolved_memory,
                count=len(notes),
            )
        )
    return [rel_label for _src_file, dst_file, rel_label in notes if not dst_file.is_file()]


def _holds_memory_files(resolved_memory: Path) -> bool:
    """Return whether any file is left under the memory folders of the memory vault.

    Files a file manager or a sync client drops there do not count.
    """
    return any(
        not is_os_metadata_file(Path(root) / filename)
        for subfolder in MEMORY_ROOT_SUBFOLDERS
        for root, _dirnames, filenames in os.walk(resolved_memory / subfolder, followlinks=False)
        for filename in filenames
    )


def _absent_notes_message(absent: list[str], *, locale: str = DEFAULT_LOCALE) -> str:
    """Name the source notes the memory vault no longer has, saying when the list is cut."""
    shown = absent[:_MAX_LISTED_PATHS]
    key = "cleanup_absent_in_memory" if len(shown) == len(absent) else "cleanup_absent_cut"
    return t(
        f"migration.warning.{key}",
        locale=locale,
        count=len(absent),
        shown=len(shown),
        paths=", ".join(shown),
    )


def _clients_on_source_message(
    resolved_vault: Path,
    resolved_memory: Path,
    *,
    locale: str = DEFAULT_LOCALE,
) -> str | None:
    """Return the localized refusal naming the MCP clients that still use the source.

    ``None`` means no client configuration found on this computer uses it, or could not
    be checked, so removing it loses no client's memory.
    """
    uses = clients_using_source(resolved_vault)
    if not uses:
        return None
    items: list[str] = []
    for use in uses:
        reason = t(f"migration.client_reason.{use.reason}", locale=locale)
        if use.config_path is None:
            label = t("migration.client_reason.all_clients", locale=locale)
            items.append(f"{label} [{reason}]")
            continue
        server = "" if use.server_name == SERVER_NAME else f' "{use.server_name}"'
        items.append(f"{use.display_name} ({use.scope}){server}: {use.config_path} [{reason}]")
    return t(
        "migration.warning.cleanup_clients_on_source",
        locale=locale,
        vault=resolved_vault,
        memory_vault=resolved_memory,
        clients="; ".join(items),
    )


async def _cleanup_source_only(
    resolved_vault: Path,
    resolved_memory: Path,
    base: Settings,
    *,
    locale: str = DEFAULT_LOCALE,
) -> MigrationResult:
    warnings: list[str] = []
    async with _source_write_lock(resolved_vault, base, locale=locale):
        absent = _verify_cleanup_matches_destination(resolved_vault, resolved_memory, locale=locale)
        blocked = _clients_on_source_message(resolved_vault, resolved_memory, locale=locale)
        if blocked is not None:
            raise MigrationError(blocked)
        if absent:
            # Said before anything is deleted, so an interrupted deletion leaves a trace.
            message = _absent_notes_message(absent, locale=locale)
            _LOGGER.warning("%s", message)
            warnings.append(message)
        cleaned = _clean_source(resolved_vault, resolved_memory, warnings, locale=locale)
    if cleaned:
        _remove_lock_leftovers(resolved_vault)
    return MigrationResult(
        vault_path=resolved_vault,
        memory_vault_path=resolved_memory,
        copied_sidecar_files=0,
        copied_memory_files=0,
        verified_files=0,
        indexed_notes=0,
        indexed_chunks=0,
        source_cleaned=cleaned,
        warnings=warnings,
    )


def client_reconfiguration_failed(
    installs: Sequence[InstallOutcome],
    errors: Sequence[str],
) -> bool:
    """Return whether reconfiguring the MCP clients failed, so the source must stay.

    A client that was not detected leaves no install row and only a warning, so it
    never counts; an error, or an install row that was not written, does.
    """
    return bool(errors) or any(not install.installed for install in installs)


async def migrate_vault_to_dual(
    vault_root: Path,
    memory_root: Path,
    *,
    keep_source: bool = False,
    client: str = CLIENT_NONE,
    install_scope: str = INSTALL_SCOPE_BOTH,
    enable_write: bool = True,
    settings: Settings | None = None,
    cleanup_only: bool = False,
    locale: str = DEFAULT_LOCALE,
    keep_client_write: bool = False,
) -> MigrationResult:
    """Copy `.datacron/`, `_memory/` and `_runbooks/` to `memory_root`, verify, reindex, then clean.

    The whole copy, verification, reindex, client reconfiguration and cleanup run under
    the source vault's write lock. Cleanup moves the source entries into a tombstone
    first and deletes only that tombstone, so it never stops halfway through the user's
    notes. A run that stopped earlier can be rerun: files already copied are verified
    and kept, and files a previous run wrote are refreshed from the source.

    ``cleanup_only`` finishes a migration whose source was kept: nothing is copied,
    reindexed or reconfigured; the source is removed once every source `_memory/` file is
    proven to be in the memory vault and no client entry still uses it. It works after the
    memory vault has been written to, when a full rerun would refuse the diverged sidecar.

    Removing the source is refused while an MCP client configuration found on this
    computer still uses it, or cannot be checked: a full run keeps the source, names those
    clients in a warning and sets ``MigrationResult.cleanup_blocked_by_clients``; a
    cleanup-only run raises ``MigrationError`` before anything is moved.

    ``locale`` selects the catalog language of the messages this call produces (errors,
    warnings and the setup plan it builds); only the CLI sets it.

    ``keep_client_write`` makes each client entry keep its own write folders and
    read-only mode instead of receiving ``enable_write``: the plan then carries no write
    choice, and a client config that cannot be read is left untouched and reported as
    failed, which keeps the source.
    """
    resolved_vault, resolved_memory = _validate_migration_roots(
        vault_root, memory_root, locale=locale
    )
    base = enforce_system_policy(settings or get_settings())
    if base.read_only:
        raise MigrationError(t("migration.error.read_only_blocked", locale=locale))
    _, active_policy = load_system_policy()
    if active_policy is not None and active_policy.allowed_write_roots:
        allowed_roots = active_policy.allowed_write_roots
        if not cleanup_only and not any(
            is_surely_within(resolved_memory, root) for root in allowed_roots
        ):
            raise MigrationError(t("migration.error.target_outside_allowed_roots", locale=locale))
        if (cleanup_only or not keep_source) and not any(
            is_surely_within(resolved_vault, root) for root in allowed_roots
        ):
            raise MigrationError(t("migration.error.source_outside_allowed_roots", locale=locale))
    if cleanup_only:
        return await _cleanup_source_only(resolved_vault, resolved_memory, base, locale=locale)
    warnings: list[str] = []
    client_installs: list[InstallOutcome] = []
    client_errors: list[str] = []
    source_cleaned = False
    cleanup_blocked_by_clients = False

    async with _source_write_lock(resolved_vault, base, locale=locale):
        sidecar_pairs, memory_pairs = _collect_migration_pairs(
            resolved_vault, resolved_memory, locale=locale
        )

        resolved_memory.mkdir(parents=True, exist_ok=True)
        (resolved_memory / MEMORY_SUBFOLDER_NAME).mkdir(parents=True, exist_ok=True)

        all_pairs = [*sidecar_pairs, *memory_pairs]
        verified_files, resumed_files = _copy_and_verify_pairs(
            all_pairs, resolved_memory, locale=locale
        )

        _remove_vanished_copies(
            resolved_vault, resolved_memory, memory_pairs, warnings, locale=locale
        )
        initialize_vault(resolved_memory, force=False)

        write_roots = default_write_paths(resolved_vault, resolved_memory)
        dual_settings = base.model_copy(
            update={
                "vault_root": resolved_vault,
                "memory_root": resolved_memory,
                "read_paths": [resolved_vault, resolved_memory],
                "write_paths": [resolved_vault, resolved_memory],
                "read_only": False,
            }
        )
        vault_cfg = (
            load_vault_config(sidecar_vault_config(resolved_vault, settings=dual_settings))
            or VaultConfig()
        )
        rebuilt = await rebuild_index_atomic(resolved_vault, dual_settings, vault_cfg)
        _record_destination_hashes(all_pairs, resolved_memory)

        # Clients are pointed at the new layout before the source disappears, so a
        # failed reconfiguration never leaves a client bound to a cleaned vault.
        if client != CLIENT_NONE:
            setup_res = await run_setup(
                SetupPlan(
                    vault_path=resolved_vault,
                    memory_vault_path=resolved_memory,
                    build_index=False,
                    enable_write=None if keep_client_write else enable_write,
                    write_paths=[] if keep_client_write or not enable_write else write_roots,
                    client=client,
                    install_scope=install_scope,
                    locale=locale,
                    claude_clients_as_detected=True,
                    keep_client_write=keep_client_write,
                )
            )
            client_installs = list(setup_res.client_installs)
            client_errors = list(setup_res.client_errors)
            warnings.extend(setup_res.warnings)

        if not keep_source and client_reconfiguration_failed(client_installs, client_errors):
            warnings.append(t("migration.warning.cleanup_skipped_client_errors", locale=locale))
        elif not keep_source:
            blocked = _clients_on_source_message(resolved_vault, resolved_memory, locale=locale)
            if blocked is not None:
                warnings.append(blocked)
                cleanup_blocked_by_clients = True
            else:
                source_cleaned = _clean_source(
                    resolved_vault, resolved_memory, warnings, locale=locale
                )

    if source_cleaned:
        _remove_lock_leftovers(resolved_vault)

    return MigrationResult(
        vault_path=resolved_vault,
        memory_vault_path=resolved_memory,
        copied_sidecar_files=len(sidecar_pairs),
        copied_memory_files=len(memory_pairs),
        verified_files=verified_files,
        indexed_notes=int(rebuilt["reindexed_notes"]),
        indexed_chunks=int(rebuilt["chunk_count"]),
        source_cleaned=source_cleaned,
        client_installs=client_installs,
        client_errors=client_errors,
        warnings=warnings,
        resumed_files=resumed_files,
        cleanup_blocked_by_clients=cleanup_blocked_by_clients,
    )


migrate_memory_to_dedicated_vault = migrate_vault_to_dual
