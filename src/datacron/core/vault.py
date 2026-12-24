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
"""Vault reader implementation (``core.VaultReader``).

The reader walks a Markdown vault, parses frontmatter via
:mod:`datacron.core.frontmatter`, computes canonical content hashes via
:mod:`datacron.core.hashing`, and assigns ULID identifiers without ever
mutating the user's notes -- IDs are stored in a JSON sidecar at
``.datacron/ulids.json``.
"""

from __future__ import annotations

import asyncio
import enum
import json
import os
import re
import unicodedata
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
    contextmanager,
    nullcontext,
    suppress,
)
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Final, final

from datacron.core.config import (
    BATCH_PENDING_DIR_NAME,
    BATCHES_DIR_NAME,
    DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    MEMORY_ROOT_SUBFOLDERS,
    OPLOG_DIR_NAME,
    SIDECAR_DIR_NAME,
    Settings,
    VaultConfig,
    get_settings,
    load_vault_config,
)
from datacron.core.durability import (
    IDENTITY_LOCK_KEY,
    VaultLockBusyError,
    atomic_durable_write,
    hold_advisory_lock,
    read_bytes_with_windows_retry,
    single_attempt_reads,
)
from datacron.core.frontmatter import (
    FrontmatterError,
    build_tiered_alias_index,
    coerce_string_list,
    extract_tags,
    parse,
    resolve_note_title,
    strict_frontmatter_block,
)
from datacron.core.hashing import NOTE_ID_LENGTH, derive_note_id, sha256_bytes
from datacron.core.logger import get_logger
from datacron.core.models import Note
from datacron.core.paths import (
    effective_extra_read_vaults,
    effective_memory_root,
    is_link_stat,
    is_memory_root_folder,
    is_memory_root_rel_path,
    read_ulid_mappings,
    sidecar_dir,
    sidecar_vault_config,
)

__all__ = [
    "H1_PATTERN",
    "NO_MEMORY_ROOT",
    "FilesystemVaultReader",
    "IdentitySidecarError",
    "JsonIdStore",
    "NoMemoryRoot",
    "NoteAdmissionPolicy",
    "build_configured_reader",
]

_LOGGER = get_logger(__name__)

MARKDOWN_GLOB: Final[str] = "*.md"
_MARKDOWN_SUFFIX: Final[str] = ".md"
SKIPPED_FOLDERS: Final[frozenset[str]] = frozenset(
    {SIDECAR_DIR_NAME, ".git", ".obsidian", ".hg", ".svn", "node_modules"}
)
ULID_SIDECAR_FILENAME: Final[str] = "ulids.json"
MIGRATED_ULID_SIDECAR_FILENAME: Final[str] = "ulids.json.migrated"
# The first-level ATX heading a note title falls back to when its frontmatter has no
# title: the same rule for the reader and for every other module that derives a title.
H1_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\s{0,3}#\s+(.+?)\s*$", re.MULTILINE)
_H1_PATTERN: Final[re.Pattern[str]] = H1_PATTERN
# The writer's rule for an ``id:`` line in a frontmatter block YAML cannot load.
_FRONTMATTER_ID_PATTERN: Final[re.Pattern[str]] = re.compile(
    rf"(?m)^id:[ \t]*['\"]?([0-9A-HJKMNP-TV-Z]{{{NOTE_ID_LENGTH}}})['\"]?[ \t]*$"
)


class DuplicateNoteIdentityError(ValueError):
    """Multiple paths claim one note identity; refuse index replacement."""

    code = "duplicate_note_identity"

    def __init__(self, note_id: str, first: str, second: str) -> None:
        paths = sorted((first, second))
        self.note_id = note_id
        self.paths = (paths[0], paths[1])
        super().__init__(f"note ID {note_id} is claimed by {paths[0]!r} and {paths[1]!r}")


@final
class NoMemoryRoot(enum.Enum):
    """Explicit answer that a reader serves no distinct memory vault.

    ``memory_root=None`` keeps its historical meaning of "not given", which lets
    the reader derive the root from the process settings. A caller that already
    resolved its own settings to no memory vault must say so with
    :data:`NO_MEMORY_ROOT`: passing ``None`` there let the process-global
    ``DATACRON_MEMORY_ROOT`` bind an unrelated vault to the real memory vault.
    """

    NO_MEMORY_ROOT = "no_memory_root"


NO_MEMORY_ROOT: Final = NoMemoryRoot.NO_MEMORY_ROOT


_UNREADABLE_NOTES: ContextVar[list[str] | None] = ContextVar(
    "datacron_unreadable_notes", default=None
)


@contextmanager
def collect_unreadable_notes() -> Iterator[list[str]]:
    """Collect the paths a listing inside this scope skipped as unreadable."""
    found: list[str] = []
    token = _UNREADABLE_NOTES.set(found)
    try:
        yield found
    finally:
        _UNREADABLE_NOTES.reset(token)


def _admission_key(name: str) -> str:
    """Return the comparison key for an exclusion name: NFC then casefold.

    macOS filesystems list names in NFD while configuration is typically NFC;
    both spellings must meet at the same key.
    """
    return unicodedata.normalize("NFC", name).casefold()


@final
@dataclass(frozen=True)
class NoteAdmissionPolicy:
    """Immutable effective exclusions shared by the vault reader and scope."""

    excluded_folders: frozenset[str]
    excluded_files: frozenset[str]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "excluded_folders",
            frozenset(_admission_key(item) for item in self.excluded_folders),
        )
        object.__setattr__(
            self,
            "excluded_files",
            frozenset(_admission_key(item) for item in self.excluded_files),
        )

    def excludes_folder(self, name: str) -> bool:
        """Return whether ``name`` is an excluded folder (Unicode-normalization safe)."""
        return _admission_key(name) in self.excluded_folders

    def excludes_file(self, name: str) -> bool:
        """Return whether ``name`` is an excluded file (Unicode-normalization safe)."""
        return _admission_key(name) in self.excluded_files


def build_configured_reader(
    vault_root: Path,
    *,
    id_store: JsonIdStore | None = None,
    read_only: bool = False,
    admission_policy: NoteAdmissionPolicy | None = None,
    memory_root: Path | None = None,
    extra_read_vaults: Mapping[str, Path] | None = None,
    settings: Settings | None = None,
) -> FilesystemVaultReader:
    """Build a reader honoring vault exclusions from ``.datacron/VAULT.yaml``."""
    resolved_root = vault_root.expanduser().resolve()
    resolved_memory = effective_memory_root(
        resolved_root,
        memory_root=memory_root,
        settings=settings,
    )
    resolved_extras = effective_extra_read_vaults(
        resolved_root,
        extra_read_vaults=extra_read_vaults,
        settings=settings,
    )
    effective_policy = admission_policy
    if effective_policy is None:
        config_path = sidecar_vault_config(
            resolved_root,
            memory_root=resolved_memory,
            settings=settings,
        )
        config = load_vault_config(config_path) or VaultConfig()
        effective_policy = NoteAdmissionPolicy(
            excluded_folders=SKIPPED_FOLDERS | frozenset(config.excluded_folders),
            excluded_files=frozenset(config.excluded_files),
        )
    return FilesystemVaultReader(
        resolved_root,
        id_store=id_store,
        read_only=read_only,
        admission_policy=effective_policy,
        memory_root=NO_MEMORY_ROOT if resolved_memory is None else resolved_memory,
        extra_read_vaults=resolved_extras,
        settings=settings,
    )


def _normalize_rel_path(path: Path, vault_root: Path) -> str:
    """Return ``path`` relative to ``vault_root`` with POSIX separators."""
    rel = path.resolve().relative_to(vault_root.resolve())
    return str(PurePosixPath(*rel.parts))


def _walked_rel_path(path: Path, resolved_vault_root: Path) -> str:
    """Return the vault-relative POSIX path of a file the vault walk produced.

    The walk starts at an already-resolved root, so the answer is arithmetic on
    strings. :func:`_normalize_rel_path` resolves both sides instead, which is two
    filesystem round trips for something already known. Its callers here run once
    per note in the vault, so that pair dominated a sweep that otherwise only stats.
    """
    return str(PurePosixPath(*path.relative_to(resolved_vault_root).parts))


def _is_linked_directory(path: Path) -> bool:
    """Return whether ``path`` is a symlink, junction or mount point, by ``lstat``."""
    try:
        return is_link_stat(os.lstat(path))
    except OSError:
        return False


def _coerce_datetime(value: object, fallback: datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return fallback
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return fallback


class IdentitySidecarError(ValueError):
    """Raised when the ULID sidecar holds bytes that are not a valid mapping.

    It is state a note depends on, not part of the note: every note without a
    frontmatter id fails to resolve its identity while the sidecar is damaged.
    A dedicated type lets reconcile keep those notes' index rows, where a
    ValueError from the note itself is a reason to drop them.
    """


class _BatchPendingError(Exception):
    """The identity sidecar must stay as it is while a batch is pending."""


def has_pending_batch_receipt(sidecar: Path) -> bool:
    """Return whether an organization batch receipt is pending under ``sidecar``.

    The receipt holds the identity sidecars as they were, and recovery refuses
    the batch for good once one of them changed. So nothing that reads may write
    them meanwhile. A listing that fails counts as pending.
    """
    pending = sidecar / OPLOG_DIR_NAME / BATCHES_DIR_NAME / BATCH_PENDING_DIR_NAME
    try:
        with os.scandir(pending) as entries:
            return any(entry.name.endswith(".json") for entry in entries)
    except FileNotFoundError:
        return False
    except OSError:
        return True


@final
class JsonIdStore:
    """JSON-backed mapping from vault-relative paths to ULIDs.

    The store is lazy: it reads ``ulids.json`` on first access and persists after
    every mutation, or once per pass inside :meth:`deferred_writes`. The FTS5
    ``ulid_paths`` table becomes the source of truth after indexing; the JSON file
    remains as a fallback bootstrap.
    """

    def __init__(
        self,
        path: Path,
        *,
        read_only: bool = False,
        lock_timeout_seconds: float = DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    ) -> None:
        self._path = path
        self._read_only = read_only
        self._lock_timeout_seconds = lock_timeout_seconds
        self._cache: dict[str, str] | None = None
        # Mappings learned in this process that the sidecar does not hold yet. They
        # survive a busy identity lock and are merged into the next flush.
        self._pending: dict[str, str] = {}
        self._lock = asyncio.Lock()
        # Serializes this process's flushes without holding ``_lock`` while the
        # cross-process lock is awaited.
        self._persist_lock = asyncio.Lock()
        # Bumped by invalidate_cache so a flush that raced with it never restores
        # a snapshot the invalidation just dropped.
        self._generation = 0
        # What the last unlocked look at the sidecar saw: its stat fingerprint and
        # content, so a cache miss re-reads the file only when it changed.
        self._disk_fingerprint: tuple[int, int] | None = None
        self._disk_view: dict[str, str] = {}
        # Mappings the migrated sidecar holds and the primary one lacks. The load
        # must not take the identity lock, so the repair is flushed afterwards.
        self._repair_additions: dict[str, str] = {}
        self._needs_flush = False
        # True while a pass is staging identities to be written once at its end.
        self._deferring = False
        self._deferred_dirty = False

    @property
    def path(self) -> Path:
        return self._path

    def _load_sync(self) -> dict[str, str]:
        primary_exists = self._path.exists()
        try:
            primary = read_ulid_mappings(self._path) if primary_exists else {}
        except OSError as exc:
            _LOGGER.error("Failed to read ULID sidecar %s: %s", self._path, exc)
            raise
        except ValueError as exc:
            _LOGGER.error("ULID sidecar %s is damaged: %s", self._path, exc)
            raise IdentitySidecarError(f"ULID sidecar {self._path} is damaged: {exc}") from exc

        migrated_path = self._path.with_name(MIGRATED_ULID_SIDECAR_FILENAME)
        if not migrated_path.exists():
            return primary

        try:
            migrated = read_ulid_mappings(migrated_path)
        except OSError as exc:
            _LOGGER.error("Failed to read migrated ULID sidecar %s: %s", migrated_path, exc)
            raise
        except ValueError as exc:
            _LOGGER.error("Migrated ULID sidecar %s is damaged: %s", migrated_path, exc)
            raise IdentitySidecarError(
                f"migrated ULID sidecar {migrated_path} is damaged: {exc}"
            ) from exc
        if not migrated:
            return primary

        merged = dict(primary)
        merged.update(migrated)
        if merged != primary:
            if self._read_only:
                _LOGGER.info(
                    "Using migrated ULID mappings without repairing read-only sidecar %s",
                    self._path,
                )
            else:
                self._repair_additions = {
                    key: value for key, value in merged.items() if key not in primary
                }
        return merged

    def _write_sync(self, data: Mapping[str, str]) -> dict[str, str]:
        """Add the mappings the sidecar lacks and return what it holds afterwards.

        The identity lock is held across the read and the write, and the sidecar is
        re-read under it: another process may have committed mappings (a batch move
        keeps a note's identity at its new path) that this process never loaded. A
        mapping already on disk is never overwritten or removed. Identity of a note
        without a stored mapping is derived from its path, so skipping the write
        when the lock is busy changes nothing a reader returns.

        Raises ``_BatchPendingError``, having written nothing, while an
        organization batch is pending.
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lock = (
            hold_advisory_lock(
                self._path.parent,
                key=IDENTITY_LOCK_KEY,
                timeout_seconds=self._lock_timeout_seconds,
            )
            if self._path.parent.name.casefold() == SIDECAR_DIR_NAME.casefold()
            else nullcontext()
        )
        with lock:
            # Asked under the identity lock, which apply and recovery hold.
            if self._path.parent.name.casefold() == SIDECAR_DIR_NAME.casefold() and (
                has_pending_batch_receipt(self._path.parent)
            ):
                raise _BatchPendingError
            try:
                on_disk = read_ulid_mappings(self._path) if self._path.exists() else {}
            except ValueError as exc:
                raise IdentitySidecarError(f"ULID sidecar {self._path} is damaged: {exc}") from exc
            merged = dict(on_disk)
            for key, value in data.items():
                merged.setdefault(key, value)
            if merged != on_disk:
                serialized = json.dumps(merged, indent=2, sort_keys=True, ensure_ascii=False)
                atomic_durable_write(self._path, (serialized + "\n").encode("utf-8"))
            return merged

    async def _ensure_loaded(self) -> dict[str, str]:
        if self._cache is None:
            self._repair_additions = {}
            loaded = await asyncio.to_thread(self._load_sync)
            if self._repair_additions:
                self._pending.update(
                    {k: v for k, v in self._repair_additions.items() if k not in self._pending}
                )
                self._repair_additions = {}
                self._needs_flush = True
            for key, value in self._pending.items():
                loaded.setdefault(key, value)
            self._cache = loaded
        return self._cache

    async def _flush_if_repair_pending(self) -> None:
        if self._needs_flush and not self._deferring and not self._read_only:
            self._needs_flush = False
            await self._flush_pending()

    async def get(self, rel_path: str) -> str | None:
        async with self._lock:
            cache = await self._ensure_loaded()
            found = cache.get(rel_path)
        await self._flush_if_repair_pending()
        return found

    def _read_disk_view_sync(self) -> dict[str, str]:
        """Return the sidecar as it is now, without the identity lock.

        Only a reader of whole-file atomic replacements, so it never sees a partial
        file. Anything unreadable reads as empty: this is a hint for picking up an
        identity another process already stored, and the locked write re-checks.
        """
        try:
            stat = self._path.stat()
        except OSError:
            return {}
        fingerprint = (stat.st_mtime_ns, stat.st_size)
        if fingerprint != self._disk_fingerprint:
            try:
                self._disk_view = read_ulid_mappings(self._path)
            except (OSError, ValueError):
                return {}
            self._disk_fingerprint = fingerprint
        return self._disk_view

    async def set(self, rel_path: str, note_id: str) -> str:
        """Record ``note_id`` for ``rel_path`` and return the id actually stored.

        An id another process already stored for the path wins: the caller must use
        the returned value, or a note would have two identities within one pass.
        """
        if self._read_only:
            raise PermissionError("read-only ULID store refuses mutation")
        on_disk = await asyncio.to_thread(self._read_disk_view_sync)
        async with self._lock:
            cache = await self._ensure_loaded()
            stored = on_disk.get(rel_path)
            if stored is not None:
                cache[rel_path] = stored
                self._pending.pop(rel_path, None)
                return stored
            cache[rel_path] = note_id
            self._pending[rel_path] = note_id
            if self._deferring:
                self._deferred_dirty = True
                return note_id
        await self._flush_pending()
        async with self._lock:
            return (self._cache or {}).get(rel_path, note_id)

    async def _flush_pending(self) -> None:
        """Merge the pending mappings into the sidecar, outside the cache lock.

        A busy identity lock is not an error on this read-driven path: the mappings
        stay pending and ride along with the next flush.
        """
        async with self._persist_lock:
            async with self._lock:
                additions = dict(self._pending)
                generation = self._generation
            if not additions:
                return
            try:
                merged = await asyncio.to_thread(self._write_sync, additions)
            except VaultLockBusyError:
                _LOGGER.info(
                    "ULID sidecar %s not updated: identity lock is busy; %s mappings stay pending",
                    self._path,
                    len(additions),
                )
                return
            except _BatchPendingError:
                _LOGGER.debug(
                    "ULID sidecar %s left as is while a batch is pending; %s mappings stay pending",
                    self._path,
                    len(additions),
                )
                return
            async with self._lock:
                if generation == self._generation:
                    refreshed = dict(merged)
                    for key, value in self._pending.items():
                        if key not in additions:
                            refreshed.setdefault(key, value)
                    self._cache = refreshed
                self._pending = {
                    key: value for key, value in self._pending.items() if key not in additions
                }

    @asynccontextmanager
    async def deferred_writes(self) -> AsyncIterator[None]:
        """Stage identity writes in memory and persist them once, on exit.

        Every write reserialized the whole mapping and replaced the file, so a pass
        that resolves N new identities wrote the file N times and its total bytes grew
        with the square of the vault. That is the shipped cold index: nothing else
        resolves identities in bulk.

        Deferring loses nothing on a crash. The identity of a note with no frontmatter
        id is a pure function of its vault-relative path, so a pass that dies before
        the flush recomputes exactly the same identities on the next run. The flush
        also runs when the body raises, for the same reason it is safe to skip: the
        file is a cache of a derivation, and leaving it closer to the truth is never
        worse. A flush that fails there is logged rather than allowed to replace the
        error that is already on its way out.
        """
        if self._read_only:
            # A read-only store never writes, so there is nothing to defer. The scope
            # stays usable because the pass that opens it does not know, and must not
            # have to know, whether its reader can persist identities.
            yield
            return
        if self._deferring:
            raise RuntimeError("identity writes are already deferred")
        self._deferring = True
        self._deferred_dirty = False
        try:
            yield
        except BaseException:
            with suppress(OSError, VaultLockBusyError):
                await self._flush_deferred()
            raise
        else:
            await self._flush_deferred()
        finally:
            self._deferring = False
            self._deferred_dirty = False

    async def _flush_deferred(self) -> None:
        """Write the staged mappings once, if anything was staged."""
        async with self._lock:
            if not self._deferred_dirty:
                return
            self._deferred_dirty = False
        await self._flush_pending()

    async def invalidate_cache(self) -> None:
        """Drop the lazy snapshot after an out-of-band sidecar mutation."""
        async with self._lock:
            self._cache = None
            self._generation += 1

    async def snapshot(self) -> dict[str, str]:
        async with self._lock:
            cache = await self._ensure_loaded()
            copied = dict(cache)
        await self._flush_if_repair_pending()
        return copied


@dataclass(frozen=True)
class _AliasRecord:
    """What one note contributes to the alias index, and nothing more.

    The alias tiers read an identity, a title, a filename stem and a list of
    aliases. Carrying a whole :class:`Note` instead meant reading, hashing and
    parsing every note in the vault to build them.
    """

    note_id: str
    title: str
    rel_path: str
    aliases: list[str]
    fingerprint: tuple[int, int]
    """The note file's ``(st_mtime_ns, st_size)`` when this record was read."""


@final
class FilesystemVaultReader:
    """Filesystem-backed implementation of the :class:`VaultReader` protocol.

    A reader is bound to a single ``vault_root`` at construction (contracts
    section 2.6 amendment fe5dbc6). All methods operate on that bound root; there
    is no per-call override.

    The concrete class deliberately differs in name from the Protocol so
    that consumers can write ``reader: VaultReader = FilesystemVaultReader(...)``
    without a self-shadowing import. Structural conformance is checked at the
    bottom of this module.
    """

    def __init__(
        self,
        vault_root: Path,
        *,
        id_store: JsonIdStore | None = None,
        read_only: bool = False,
        excluded_folders: frozenset[str] | None = None,
        excluded_files: frozenset[str] | None = None,
        admission_policy: NoteAdmissionPolicy | None = None,
        memory_root: Path | NoMemoryRoot | None = None,
        extra_read_vaults: Mapping[str, Path] | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._vault_root = vault_root.expanduser().resolve()
        # ``settings`` carries the caller's binding, and the sentinel says "no memory vault"
        # explicitly: either way the process environment's memory root is never adopted.
        self._memory_root = (
            None
            if isinstance(memory_root, NoMemoryRoot)
            else effective_memory_root(
                self._vault_root,
                memory_root=memory_root,
                settings=settings,
            )
        )
        self._extra_read_vaults = effective_extra_read_vaults(
            self._vault_root,
            extra_read_vaults=extra_read_vaults,
            settings=settings,
        )
        self._extra_read_by_folded: dict[str, tuple[str, Path]] = {
            _admission_key(prefix): (prefix, root)
            for prefix, root in self._extra_read_vaults.items()
        }
        # The memory root is settled by now. Passing ``None`` on would make the path
        # helper consult the process settings again; naming the vault root itself is
        # how it is told "no distinct memory vault".
        sidecar = (
            sidecar_dir(
                self._vault_root,
                memory_root=self._memory_root or self._vault_root,
                settings=settings,
            )
            / ULID_SIDECAR_FILENAME
        )
        self._read_only = read_only
        self._id_store = id_store or JsonIdStore(
            sidecar,
            read_only=read_only,
            lock_timeout_seconds=(settings or get_settings()).vault_lock_timeout_seconds,
        )
        if admission_policy is not None and (
            excluded_folders is not None or excluded_files is not None
        ):
            raise ValueError(
                "admission_policy cannot be combined with excluded_folders or excluded_files"
            )
        self._admission_policy = admission_policy or NoteAdmissionPolicy(
            excluded_folders=SKIPPED_FOLDERS | frozenset(excluded_folders or ()),
            excluded_files=frozenset(excluded_files or ()),
        )
        self._alias_cache: dict[str, str | None] | None = None
        self._path_link_cache: dict[str, str | None] = {}
        # Survives an alias-cache invalidation on purpose: dropping the resolved index
        # is how a write is noticed, and re-reading the notes that did not move is
        # what made noticing it cost the whole vault.
        self._alias_records: dict[str, _AliasRecord] = {}
        # Notes the cached alias map was built without: they were held just then.
        self._alias_skipped: list[str] = []
        self._alias_lock = asyncio.Lock()

    @property
    def vault_root(self) -> Path:
        return self._vault_root

    @property
    def memory_root(self) -> Path | None:
        return self._memory_root

    @property
    def id_store(self) -> JsonIdStore:
        return self._id_store

    @property
    def admission_policy(self) -> NoteAdmissionPolicy:
        """Return the immutable note policy used by filesystem discovery."""
        return self._admission_policy

    def _rel_path_for_resolved(self, resolved: Path) -> str:
        for prefix, extra_root in self._extra_read_vaults.items():
            if resolved.is_relative_to(extra_root):
                rel = resolved.relative_to(extra_root)
                return str(PurePosixPath(prefix, *rel.parts))
        if self._memory_root is not None and resolved.is_relative_to(self._memory_root):
            rel = resolved.relative_to(self._memory_root)
            if rel.parts and is_memory_root_folder(rel.parts[0]):
                return str(PurePosixPath(*rel.parts))
            raise ValueError(
                f"Path {resolved} is outside the memory vault folders in {self._memory_root}."
            )
        if resolved.is_relative_to(self._vault_root):
            rel = resolved.relative_to(self._vault_root)
            if self._memory_root is not None and rel.parts and is_memory_root_folder(rel.parts[0]):
                raise ValueError(
                    f"Path {resolved} in docs vault is masked by memory vault {self._memory_root}."
                )
            if rel.parts and _admission_key(rel.parts[0]) in self._extra_read_by_folded:
                raise ValueError(
                    f"Path {resolved} in docs vault is masked by extra read vault {rel.parts[0]!r}."
                )
            return str(PurePosixPath(*rel.parts))
        raise ValueError(f"Path {resolved} is outside the vault root {self._vault_root}.")

    # ------------------------------------------------------------------ read

    def defer_identity_writes(self) -> AbstractAsyncContextManager[None]:
        """Stage the identities resolved in this scope and persist them once at its end.

        Resolving an identity rewrote the whole sidecar, so a pass over a vault of
        id-less notes wrote it once per note. See :meth:`JsonIdStore.deferred_writes`
        for why deferring cannot lose anything.
        """
        return self._id_store.deferred_writes()

    async def read_note(self, path: Path) -> Note:
        resolved = path.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Note not found: {resolved}")
        if not self._is_inside_vault(resolved):
            raise ValueError(f"Path {resolved} is outside the vault root {self._vault_root}.")

        raw_bytes = await asyncio.to_thread(read_bytes_with_windows_retry, resolved)
        return await self.parse_note_bytes(resolved, raw_bytes)

    async def parse_note_bytes(self, resolved: Path, raw_bytes: bytes) -> Note:
        """Decode, parse, and normalize an already-read vault note buffer."""
        raw_text = raw_bytes.decode("utf-8", errors="strict")
        stat = await asyncio.to_thread(resolved.stat)
        metadata: dict[str, Any]
        body: str
        unparsed: str | None
        try:
            metadata, body = parse(raw_text)
        except FrontmatterError as exc:
            _LOGGER.warning(
                "Invalid YAML frontmatter in %s; reading note with empty metadata: %s",
                resolved,
                exc,
            )
            metadata = {}
            body = raw_text
            unparsed = raw_text
        else:
            unparsed = None

        rel_path = self._rel_path_for_resolved(resolved)
        note_id = await self._resolve_id(metadata, rel_path, unparsed_raw=unparsed)
        title = resolve_note_title(
            metadata,
            body,
            resolved,
            h1_pattern=_H1_PATTERN,
            empty_h1_falls_back=True,
        )
        tags = extract_tags(metadata, body)
        aliases = coerce_string_list(metadata.get("aliases"), keep_empty_scalar=True)

        fs_ctime = datetime.fromtimestamp(stat.st_ctime, tz=UTC)
        fs_mtime = datetime.fromtimestamp(stat.st_mtime, tz=UTC)
        created = _coerce_datetime(metadata.get("created"), fs_ctime)
        updated = _coerce_datetime(metadata.get("updated"), fs_mtime)

        return Note(
            id=note_id,
            path=resolved,
            rel_path=rel_path,
            title=title,
            frontmatter=metadata,
            content=body,
            raw_content=raw_text,
            created=created,
            updated=updated,
            content_hash=sha256_bytes(raw_bytes),
            tags=tags,
            aliases=aliases,
        )

    async def list_notes(
        self,
        folder: str | None = None,
        limit: int | None = None,
    ) -> list[Note]:
        root = self._scope_root(folder)
        if not root.exists():
            return []
        paths = await asyncio.to_thread(self._collect_markdown_paths, root)
        if limit is not None:
            paths = paths[:limit]
        notes: list[Note] = []
        with single_attempt_reads():
            for path in paths:
                try:
                    notes.append(await self.read_note(path))
                except (OSError, ValueError) as exc:
                    _LOGGER.warning("Skipping unreadable note %s: %s", path, exc)
                    collector = _UNREADABLE_NOTES.get()
                    if collector is not None:
                        collector.append(self._rel_path_for_resolved(path))
        return notes

    async def note_paths(self) -> dict[str, Path]:
        """Return ``rel_path -> absolute_path`` for every live note, without stat()."""
        return await asyncio.to_thread(self._walk_markdown_paths)

    def _walk_markdown_paths(self) -> dict[str, Path]:
        return {
            self._rel_path_for_resolved(path): path
            for path in self._collect_markdown_paths(self._vault_root)
        }

    async def stat_notes(self) -> dict[str, tuple[Path, int]]:
        """Return ``rel_path -> (absolute_path, st_mtime_ns)`` for every live note.

        Mirrors :meth:`list_notes` enumeration (same exclusions) but only
        ``stat()``s each file. The read-repair uses this to skip the read+hash
        of notes whose filesystem mtime is unchanged.
        """
        return await asyncio.to_thread(self._stat_markdown_paths)

    def _stat_markdown_paths(self) -> dict[str, tuple[Path, int]]:
        result: dict[str, tuple[Path, int]] = {}
        for path in self._collect_markdown_paths(self._vault_root):
            rel_path = self._rel_path_for_resolved(path)
            try:
                mtime_ns = path.stat().st_mtime_ns
            except FileNotFoundError:
                # Deleted or renamed between the walk and this stat: the note is
                # simply no longer live, and the sweep must not abort over it.
                continue
            result[rel_path] = (path, mtime_ns)
        return result

    async def resolve_alias(self, alias: str) -> str | None:
        normalized = alias.strip().lower()
        if not normalized:
            return None
        index = await self._build_alias_index()
        if normalized in index:
            return index[normalized]
        # A wikilink may name its target by vault path or with the .md suffix, which
        # Obsidian writes whenever two notes share a stem and the documentation
        # recommends. Those forms reached no tier, so the note vanished from its own
        # backlinks with truncated=False. They are tried only after every tier has
        # missed, so the title -> stem -> alias precedence is unchanged.
        without_suffix = normalized.removesuffix(_MARKDOWN_SUFFIX)
        if without_suffix in index:
            return index[without_suffix]
        return self._path_link_cache.get(without_suffix.lstrip("/"))

    async def invalidate_alias_cache(self) -> None:
        async with self._alias_lock:
            self._alias_cache = None
            await self._id_store.invalidate_cache()

    # -------------------------------------------------------------- internals

    def _is_inside_vault(self, path: Path) -> bool:
        if any(path.is_relative_to(extra_root) for extra_root in self._extra_read_vaults.values()):
            return True
        if self._memory_root is not None and path.is_relative_to(self._memory_root):
            rel = path.relative_to(self._memory_root)
            return not rel.parts or is_memory_root_folder(rel.parts[0])
        if not path.is_relative_to(self._vault_root):
            return False
        rel = path.relative_to(self._vault_root)
        if not rel.parts:
            return True
        top_folded = _admission_key(rel.parts[0])
        if top_folded in self._extra_read_by_folded:
            return False
        return not (self._memory_root is not None and is_memory_root_folder(top_folded))

    def _scope_root(self, folder: str | None) -> Path:
        if folder is None:
            return self._vault_root
        normalized = folder.strip().replace("\\", "/").lstrip("/")
        parts = PurePosixPath(normalized).parts if normalized else ()
        if parts and _admission_key(parts[0]) in self._extra_read_by_folded:
            _, extra_root = self._extra_read_by_folded[_admission_key(parts[0])]
            target = extra_root.joinpath(*parts[1:]).resolve()
            if not self._is_inside_vault(target):
                raise ValueError(f"Folder {folder!r} escapes vault root {self._vault_root}.")
            return target
        base_root = (
            self._memory_root
            if self._memory_root is not None and is_memory_root_rel_path(folder)
            else self._vault_root
        )
        target = (base_root / folder).resolve()
        if not self._is_inside_vault(target):
            raise ValueError(f"Folder {folder!r} escapes vault root {self._vault_root}.")
        return target

    def _collect_markdown_paths(self, root: Path) -> list[Path]:
        """Walk the vault in ``os.walk`` order, skipping symlinked files and folders.

        A symlinked note used to be keyed by its link path and its target path at
        once, and two keys for one identity made reconcile raise
        DuplicateNoteIdentityError, which failed every index-backed tool for the
        whole vault. ``os.walk`` already never descends into a linked folder; the
        linked file is skipped the same way, and the note is still reached under
        its real path. ``os.scandir`` gives the link bit with the entry, so this
        costs no system call per note.
        """
        results: list[Path] = []
        self._collect_markdown_paths_into(root, results)
        if root == self._vault_root:
            if self._memory_root is not None:
                for subfolder in MEMORY_ROOT_SUBFOLDERS:
                    memory_subtree = self._memory_root / subfolder
                    if memory_subtree.is_dir() and not _is_linked_directory(memory_subtree):
                        self._collect_markdown_paths_into(memory_subtree, results)
            for extra_root in self._extra_read_vaults.values():
                if extra_root.is_dir() and not _is_linked_directory(extra_root):
                    self._collect_markdown_paths_into(extra_root, results)
        return results

    def _collect_markdown_paths_into(self, directory: Path, results: list[Path]) -> None:
        try:
            with os.scandir(directory) as scanned:
                entries = sorted(scanned, key=lambda entry: entry.name)
        except OSError:
            return
        subdirectories: list[Path] = []
        for entry in entries:
            if entry.is_symlink():
                continue
            try:
                is_directory = entry.is_dir(follow_symlinks=False)
                # A Windows junction is not a symlink to ``DirEntry`` and reads as
                # a plain directory, so the walk descended into it and listed its
                # notes under a second path: twice in a fallback listing, and a
                # DuplicateNoteIdentityError for the whole vault on the index
                # path. The writer refuses the same links through this predicate.
                # ``scandir`` carries the attributes and the reparse tag with the
                # entry on Windows, so this asks the filesystem nothing new.
                if is_directory and is_link_stat(entry.stat(follow_symlinks=False)):
                    continue
            except OSError:
                continue
            if is_directory:
                if directory == self._vault_root and (
                    (self._memory_root is not None and is_memory_root_folder(entry.name))
                    or _admission_key(entry.name) in self._extra_read_by_folded
                ):
                    continue
                if not self._should_skip_dir(entry.name):
                    subdirectories.append(Path(entry.path))
                continue
            is_markdown = entry.name.lower().endswith(_MARKDOWN_SUFFIX)
            if is_markdown and not self._should_skip_file(entry.name):
                results.append(Path(entry.path))
        for subdirectory in subdirectories:
            self._collect_markdown_paths_into(subdirectory, results)

    def _should_skip_dir(self, name: str) -> bool:
        return self._admission_policy.excludes_folder(name) or name.startswith(".")

    def _should_skip_file(self, name: str) -> bool:
        return self._admission_policy.excludes_file(name)

    async def _resolve_id(
        self,
        metadata: dict[str, object],
        rel_path: str,
        *,
        unparsed_raw: str | None = None,
    ) -> str:
        """Return the note's identity: frontmatter id, sidecar mapping, then path.

        ``unparsed_raw`` is the note text when its frontmatter could not be parsed.
        The writer still finds an ``id:`` line in such a block by pattern, so the
        reader does too: deriving and storing a path identity there gave the note
        two identities, one per side.
        """
        front_id = metadata.get("id")
        if isinstance(front_id, str) and len(front_id) == NOTE_ID_LENGTH:
            return front_id
        if unparsed_raw is not None:
            block = strict_frontmatter_block(unparsed_raw)
            match = _FRONTMATTER_ID_PATTERN.search(block) if block is not None else None
            if match is not None:
                return match.group(1)
        existing = await self._id_store.get(rel_path)
        if existing:
            return existing
        new_id = derive_note_id(rel_path)
        if self._read_only:
            return new_id
        return await self._id_store.set(rel_path, new_id)

    async def _read_alias_record(self, path: Path, fingerprint: tuple[int, int]) -> _AliasRecord:
        """Read only the four values the alias tiers are built from.

        The index is rebuilt whenever a write invalidates it, which in the normal
        loop of writing a note and then asking for its backlinks means once per
        write. Reading every note in full to get four fields made that rebuild cost
        the whole vault: the hash, the tag extraction, the timestamps and the note
        object itself are all discarded immediately.

        Identity, title and aliases are resolved by the same helpers
        :meth:`read_note` uses, so the two cannot answer differently. What is skipped
        is only what the tiers never look at.
        """
        raw_bytes = await asyncio.to_thread(read_bytes_with_windows_retry, path)
        raw_text = raw_bytes.decode("utf-8", errors="strict")
        try:
            metadata, body = parse(raw_text)
        except FrontmatterError as exc:
            _LOGGER.warning(
                "Invalid YAML frontmatter in %s; reading note with empty metadata: %s",
                path,
                exc,
            )
            metadata, body = {}, raw_text
            unparsed: str | None = raw_text
        else:
            unparsed = None
        rel_path = self._rel_path_for_resolved(path)
        return _AliasRecord(
            note_id=await self._resolve_id(metadata, rel_path, unparsed_raw=unparsed),
            title=resolve_note_title(
                metadata,
                body,
                path,
                h1_pattern=_H1_PATTERN,
                empty_h1_falls_back=True,
            ),
            rel_path=rel_path,
            aliases=coerce_string_list(metadata.get("aliases"), keep_empty_scalar=True),
            fingerprint=fingerprint,
        )

    async def _collect_alias_records(self) -> list[_AliasRecord]:
        """Return one record per note, re-reading only the notes that moved.

        The resolved index is dropped after every write, so this runs once per write
        in the loop of writing a note and then asking for its backlinks. Re-reading
        the whole vault each time made that loop cost the whole vault; a note whose
        file has not moved cannot have changed the four values a record holds.

        The gate is the note's ``(st_mtime_ns, st_size)``, which is the gate
        ``reconcile`` already applies to decide whether to re-read a note, so this
        trusts nothing the index does not trust already. Unlike ``reconcile`` there is
        no stored hash to fall back on, so an in-place edit that leaves both the
        nanosecond mtime and the size untouched is not seen here until something else
        drops the records. Writes through Datacron do not rely on that: they update
        the mtime.
        """
        paths = await asyncio.to_thread(self._collect_markdown_paths, self._vault_root)
        held: list[Path] = []
        fingerprints = await asyncio.to_thread(self._fingerprint_notes, paths, held)
        reused = self._alias_records
        records: dict[str, _AliasRecord] = {}
        with single_attempt_reads():
            for path, fingerprint in fingerprints.items():
                rel_path = self._rel_path_for_resolved(path)
                known = reused.get(rel_path)
                if known is not None and known.fingerprint == fingerprint:
                    records[rel_path] = known
                    continue
                try:
                    records[rel_path] = await self._read_alias_record(path, fingerprint)
                except (OSError, ValueError) as exc:
                    _LOGGER.warning("Alias index: skipping %s: %s", path, exc)
                    # A refusal may pass; undecodable bytes are the note's own.
                    if isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError):
                        held.append(path)
        self._alias_records = records
        self._alias_skipped = [self._rel_path_for_resolved(path) for path in held]
        return list(records.values())

    @staticmethod
    def _fingerprint_notes(paths: list[Path], held: list[Path]) -> dict[Path, tuple[int, int]]:
        """Stat every note once, dropping the ones that vanished mid-sweep."""
        fingerprints: dict[Path, tuple[int, int]] = {}
        for path in paths:
            try:
                stat = path.stat()
            except OSError as exc:
                _LOGGER.warning("Alias index: skipping %s: %s", path, exc)
                if not isinstance(exc, FileNotFoundError):
                    held.append(path)
                continue
            fingerprints[path] = (stat.st_mtime_ns, stat.st_size)
        return fingerprints

    async def _build_alias_index(self) -> dict[str, str | None]:
        async with self._alias_lock:
            if self._alias_cache is not None:
                self._report_alias_skips()
                return self._alias_cache

            records = await self._collect_alias_records()

            # Strict global priority per contracts section 2.6: title -> filename stem
            # -> aliases. A higher tier shadows lower tiers entirely. Within a
            # tier, multiple notes claiming the same key resolve to None
            # (ambiguous within that tier).
            self._alias_cache = build_tiered_alias_index(
                records,
                identity=lambda record: record.note_id,
                title=lambda record: (record.title,),
                stem=lambda record: (Path(record.rel_path).stem,),
                aliases=lambda record: record.aliases,
                normalize=lambda value: value.strip().lower(),
            )
            path_links: dict[str, str | None] = {}
            for record in records:
                key = record.rel_path.lower().removesuffix(_MARKDOWN_SUFFIX)
                path_links[key] = None if key in path_links else record.note_id
            self._path_link_cache = path_links
            for key, value in self._alias_cache.items():
                if value is None:
                    _LOGGER.warning(
                        "Alias %r ambiguous within priority tier; marking unresolved.",
                        key,
                    )
            self._report_alias_skips()
            return self._alias_cache

    def _report_alias_skips(self) -> None:
        """Tell the caller's collector which notes the alias map is missing.

        A caller that collects any drops the map once it has answered, so that a
        note held for a moment is looked for again.
        """
        found = _UNREADABLE_NOTES.get()
        if found is not None:
            found.extend(self._alias_skipped)


# ---------------------------------------------------------------------------
# Structural conformance check
# ---------------------------------------------------------------------------
#
# mypy validates that FilesystemVaultReader satisfies the VaultReader Protocol.
# Drift in either direction (Protocol method renamed, concrete class signature
# changed) fails type-check before runtime. No cost at import time beyond the
# variable assignment.

from datacron.core.protocols import VaultReader as _VaultReaderProtocol  # noqa: E402


def _conformance_check(reader: _VaultReaderProtocol) -> _VaultReaderProtocol:
    """Force mypy to verify :class:`FilesystemVaultReader` <-> Protocol parity."""
    return reader


def _assert_conformance() -> None:
    """Static check only -- never invoked at runtime."""
    _conformance_check(FilesystemVaultReader(Path()))
