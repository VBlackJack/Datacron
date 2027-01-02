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
"""Offline full-index rebuild with validation and one atomic publication swap."""

from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Final, TypedDict
from uuid import uuid4

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

from datacron.backup.leftovers import remove_leftovers
from datacron.core.config import Settings, VaultConfig
from datacron.core.durability import WritePolicy, probe_directory_durability, single_attempt_reads
from datacron.core.logger import get_logger
from datacron.core.paths import resolve_sidecar_root, sidecar_index_db
from datacron.core.protocols import VaultReader
from datacron.core.sqlite_uri import read_only_uri
from datacron.core.vault import build_configured_reader
from datacron.core.vault_writer import durable_flush_directory
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store, is_index_damaged
from datacron.indexing.reconcile import IndexProgress, reconcile

__all__ = [
    "REBUILD_FAULT_POINTS",
    "IndexRebuildError",
    "RebuildStats",
    "has_sqlite_sidecars",
    "rebuild_index_atomic",
    "remove_rebuild_leftovers",
]

_LOGGER = get_logger(__name__)
# ERROR_SHARING_VIOLATION and ERROR_LOCK_VIOLATION only. ERROR_ACCESS_DENIED (5) is
# deliberately absent: MoveFileEx reports it for a denied ACL or a read-only attribute,
# and also for a destination another process holds open, so the code alone names no
# cause. The exclusive-open probe (``_windows_index_is_held``) tells them apart.
_WINDOWS_SHARING_ERRORS: Final[frozenset[int]] = frozenset({32, 33})
_INDEX_HELD_MESSAGE: Final[str] = (
    "the live index at {db_path} is held open by another process, so it cannot be "
    "replaced. A running `datacron mcp serve` holds it open for as long as it serves. "
    "Stop every MCP client and server on this vault, then run the rebuild again. "
    "Nothing was published and the existing index is untouched."
)

FaultInjector = Callable[[str], None]
REBUILD_FAULT_POINTS: Final[tuple[str, ...]] = (
    "after_temp_build",
    "after_validation",
    "before_swap",
    "after_swap",
)


class IndexRebuildError(RuntimeError):
    """Raised when an offline rebuild cannot be validated or safely published."""


class RebuildStats(TypedDict):
    """Published rebuild evidence."""

    checked_notes: int
    reindexed_notes: int
    chunk_count: int
    generation: int
    db_path: str


async def _live_note_identities(reader: VaultReader) -> dict[str, tuple[str, str]]:
    """Read the vault once more, keeping only the two fields the check compares.

    The validation proves the temp index matches the vault as it is right now, which
    is what makes publishing it safe. Getting there through ``list_notes`` held every
    note of the vault in memory at once, each carrying both its body and the whole
    file, to build a mapping of two short strings per note. ``reconcile`` goes out of
    its way to avoid exactly that, keeping identities instead of notes and saying so
    in its docstring, and this undid it three statements later.

    The identities are not taken from ``reconcile`` instead, although that would also
    remove the third read of the vault. The check exists to compare the index against
    the vault independently of the pass that built it, and a note edited while the
    rebuild ran is precisely what it has to catch; comparing the index against the
    data that produced it would stop catching it.

    The enumeration walks the vault without stat()ing each file. It is the same walk,
    with the same exclusions, that ``reconcile`` and ``stat_notes`` use, so the three
    agree on which notes exist; the mtimes ``stat_notes`` collects are what this pass
    does not need, and paying for them cost a second sweep of the whole vault.

    A note that cannot be read or decoded is left out, as ``reconcile`` leaves it
    out of the temp index: comparing it here made one legacy-encoded file fail
    every rebuild, the one command meant to repair the index.
    """
    identities: dict[str, tuple[str, str]] = {}
    with single_attempt_reads():
        for rel_path, path in (await reader.note_paths()).items():
            try:
                note = await reader.read_note(path)
            except (OSError, ValueError) as exc:
                _LOGGER.warning("Rebuild check skips unreadable note %s: %s", path, exc)
                continue
            identities[rel_path] = (note.id, note.content_hash)
            del note
    return identities


async def _advance_empty_rebuild_generation(
    store: SQLiteFTS5Store,
    *,
    checked_notes: int,
) -> None:
    """Advance publication generation when a complete rebuild contains no rows."""
    if checked_notes == 0:
        await store.increment_generation()


def _prepare_rebuild_roots(vault_root: Path, settings: Settings) -> tuple[Path, Path]:
    root = vault_root.expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"vault root does not exist: {root}")
    sidecar_root = resolve_sidecar_root(root, settings=settings)
    if not sidecar_root.is_dir():
        raise FileNotFoundError(f"sidecar root does not exist: {sidecar_root}")
    durability = probe_directory_durability(sidecar_root)
    WritePolicy(settings, durability).ensure_writable()
    db_path = sidecar_index_db(root, settings=settings)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _assert_no_sqlite_sidecars(db_path)
    _assert_index_replaceable(db_path)
    return root, db_path


async def rebuild_index_atomic(
    vault_root: Path,
    settings: Settings,
    vault_config: VaultConfig,
    *,
    fault_injector: FaultInjector | None = None,
    progress: IndexProgress | None = None,
    unreadable_paths: set[str] | None = None,
    undecodable_paths: set[str] | None = None,
) -> RebuildStats:
    """Build a complete temp index, validate it, then atomically replace live DB."""
    root, db_path = _prepare_rebuild_roots(vault_root, settings)
    remove_rebuild_leftovers(db_path, settings)
    previous_generation = await _read_generation(db_path)
    temp_path = _temporary_db_path(db_path)
    temp_store = SQLiteFTS5Store(
        term_map=vault_config.query_expansion, archive_tags=vault_config.archive_tags
    )
    reader = build_configured_reader(root, read_only=True, settings=settings)
    chunker = MarkdownChunker(max_tokens=settings.chunk_max_tokens)
    published = False

    try:
        await temp_store.open(temp_path, sidecar_writeback=False)
        await temp_store.set_generation(previous_generation)
        reconcile_stats = await reconcile(
            temp_store,
            reader,
            chunker,
            mtime_gate=False,
            progress=progress,
            unreadable_paths=unreadable_paths,
            undecodable_paths=undecodable_paths,
        )
        # The temp index is private until published, so the generations its batches
        # went through mean nothing: the published one is the next after the live one.
        if reconcile_stats["reindexed_notes"] or reconcile_stats["deleted_notes"]:
            await temp_store.set_generation(previous_generation + 1)
        # Publishing a complete empty index is still a new generation. Reconcile
        # advances only when it inserts or deletes a row.
        await _advance_empty_rebuild_generation(
            temp_store,
            checked_notes=reconcile_stats["checked_notes"],
        )
        stats = await temp_store.stats()
        indexed = await temp_store.list_indexed_notes()
        live = await _live_note_identities(reader)
        if indexed != live:
            divergent = sorted(
                rel_path
                for rel_path in indexed.keys() | live.keys()
                if indexed.get(rel_path) != live.get(rel_path)
            )
            raise IndexRebuildError(
                f"temp index differs from live byte-exact notes at {len(divergent)} paths"
            )
        expected_generation = previous_generation + 1
        if stats.generation != expected_generation:
            raise IndexRebuildError(
                "temp index generation mismatch: "
                f"expected {expected_generation}, found {stats.generation}"
            )
        if stats.note_count != len(live):
            raise IndexRebuildError(
                f"temp index note count mismatch: {stats.note_count} != {len(live)}"
            )
        await temp_store.close()
        await asyncio.to_thread(_validate_sqlite_integrity, temp_path)
        await asyncio.to_thread(_fsync_file, temp_path)
        _inject(fault_injector, "after_temp_build")
        _inject(fault_injector, "after_validation")
        _assert_no_sqlite_sidecars(db_path)
        _inject(fault_injector, "before_swap")
        _publish_index(temp_path, db_path)
        published = True
        _inject(fault_injector, "after_swap")
        durable_flush_directory(db_path.parent)
        _LOGGER.info(
            "Atomic index rebuild published (vault=%s notes=%d chunks=%d generation=%d)",
            root,
            stats.note_count,
            stats.chunk_count,
            stats.generation,
        )
        return {
            "checked_notes": reconcile_stats["checked_notes"],
            "reindexed_notes": reconcile_stats["reindexed_notes"],
            "chunk_count": stats.chunk_count,
            "generation": stats.generation,
            "db_path": str(db_path),
        }
    finally:
        await temp_store.close()
        if not published:
            _cleanup_sqlite_family(temp_path)


async def _read_generation(db_path: Path) -> int:
    """Return the live index's generation, or zero when it cannot be had from it.

    The rebuild is the way out of a damaged index, so it must not need one that reads.
    Every other failure, a lock or a refused access, is raised as it came.
    """
    if not db_path.is_file():
        return 0
    store = SQLiteFTS5Store()
    try:
        await store.open(db_path, read_only=True)
        # A negative value could only come from damage, and would be refused.
        return max(0, await store.get_generation())
    except ValueError:
        return 0
    except sqlite3.DatabaseError as exc:
        if is_index_damaged(exc):
            return 0
        raise
    finally:
        await store.close()


def _publish_index(temp_path: Path, db_path: Path) -> None:
    """Swap the validated rebuild over the live index, or say why it could not.

    The up-front probe cannot close the race: a server may open the index while the
    rebuild runs. Reporting the same actionable message here beats surfacing a bare
    `WinError 5` from a call site the reader has to go and look up.
    """
    try:
        os.replace(temp_path, db_path)
    except PermissionError as exc:
        # POSIX replaces open files: a refusal there is never a held index. On Windows,
        # MoveFileEx reports a destination another process holds open as
        # ERROR_ACCESS_DENIED, the same code as a denied ACL or a read-only attribute
        # (measured 2026-10-01: a SQLite connection on the live index, which is what a
        # running server keeps, fails the swap with WinError 5, never 32). The code
        # alone cannot tell them apart, so the exclusive-open probe decides: only a
        # sharing violation names the servers, anything else is re-raised as it came.
        if sys.platform != "win32" or not (
            exc.winerror in _WINDOWS_SHARING_ERRORS or _windows_index_is_held(db_path)
        ):
            raise
        raise IndexRebuildError(_INDEX_HELD_MESSAGE.format(db_path=db_path)) from exc


def _assert_index_replaceable(db_path: Path) -> None:
    """Refuse before the rebuild when the live index cannot be replaced.

    Windows refuses to replace a file another process holds open, and a running
    `datacron mcp serve` holds the index open for as long as it serves. The check
    costs one handle here; discovering it at publication costs the entire rebuild,
    which is minutes of work on a real vault and reports a bare `WinError 5` from a
    call site the reader has to go and look up.

    POSIX replaces an open file happily, so there is nothing to detect there.

    The probe asks for exactly the access ``os.replace`` needs and no more.
    ``MoveFileEx`` requires ``DELETE`` on the target, not write access, so asking for
    ``GENERIC_WRITE`` would refuse a rebuild that a denied write ACL cannot actually
    stop -- a refusal with no way past it, since ``reindex`` has no ``--force``.
    """
    if not db_path.exists():
        return
    if sys.platform == "win32":
        _assert_windows_index_replaceable(db_path)


if sys.platform == "win32":
    _WIN32_DELETE_ACCESS: Final[int] = 0x00010000
    _WIN32_GENERIC_READ: Final[int] = 0x80000000
    _WIN32_OPEN_EXISTING: Final[int] = 3

    def _assert_windows_index_replaceable(db_path: Path) -> None:
        """Refuse only when another process is genuinely holding the index open."""
        if _windows_index_is_held(db_path):
            raise IndexRebuildError(_INDEX_HELD_MESSAGE.format(db_path=db_path))
        # Any other reason to fail an exclusive open is not this defect -- a denied ACL
        # is not a held file. Let the rebuild proceed and report its own error.

    def _windows_index_is_held(db_path: Path) -> bool:
        """Return whether an exclusive open of the index fails on a sharing violation."""
        delete_and_read = _WIN32_DELETE_ACCESS | _WIN32_GENERIC_READ
        open_existing = _WIN32_OPEN_EXISTING
        invalid_handle = ctypes.c_void_p(-1).value

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        handle = kernel32.CreateFileW(
            str(db_path),
            delete_and_read,
            0,  # no sharing: this is exactly what os.replace needs and cannot get
            None,
            open_existing,
            0,
            None,
        )
        if handle != invalid_handle:
            kernel32.CloseHandle(handle)
            return False
        return ctypes.get_last_error() in _WINDOWS_SHARING_ERRORS

else:

    def _assert_windows_index_replaceable(db_path: Path) -> None:
        """POSIX replaces an open file happily, so there is nothing to detect."""

    def _windows_index_is_held(db_path: Path) -> bool:
        """POSIX has no sharing violation: an open file is never held against a swap."""
        return False


def _assert_no_sqlite_sidecars(db_path: Path) -> None:
    active = [path for path in _sqlite_sidecars(db_path) if path.exists()]
    if active:
        rendered = ", ".join(path.name for path in active)
        raise IndexRebuildError(
            f"atomic reindex requires an offline index without sidecars; found {rendered}"
        )


def has_sqlite_sidecars(db_path: Path) -> bool:
    """Say whether SQLite left a file beside the index, which refuses a rebuild."""
    return any(path.exists() for path in _sqlite_sidecars(db_path))


def _sqlite_sidecars(db_path: Path) -> tuple[Path, ...]:
    """Every file SQLite may keep beside the database, whatever the journal mode.

    The guard used to list only ``-wal`` and ``-shm``, which nothing here
    creates: no PRAGMA sets a journal mode, so the store runs in the default
    delete mode and writes ``-journal`` for the length of each transaction. The
    check could therefore only ever see files this configuration does not
    produce, and passed over a concurrent writer and over a hot rollback
    journal left by a crashed one - after which a brand new database is put in
    place beside a journal belonging to an unrelated transaction.
    """
    return (
        db_path.with_name(f"{db_path.name}-wal"),
        db_path.with_name(f"{db_path.name}-shm"),
        db_path.with_name(f"{db_path.name}-journal"),
    )


def _temporary_db_path(db_path: Path) -> Path:
    return db_path.with_name(f".{db_path.name}.{uuid4().hex}.rebuild")


def remove_rebuild_leftovers(db_path: Path, settings: Settings) -> None:
    """Delete the old temporary databases that killed rebuilds of ``db_path`` left.

    They hold the text of notes. Only where writes are allowed, and never raising:
    cleaning up must not stop an indexing command. A running rebuild keeps writing,
    so its file is not a day old. One suspended that long only fails to publish,
    and the live index stays.
    """
    try:
        durability = probe_directory_durability(db_path.parent)
    except OSError:
        return
    if not WritePolicy(settings, durability).writes_allowed:
        return
    # The name given by _temporary_db_path, alone or with a SQLite side file suffix.
    name = re.compile(
        rf"\.{re.escape(db_path.name)}\.[0-9a-f]{{32}}\.rebuild(?:-wal|-shm|-journal)?"
    )
    remove_leftovers(db_path.parent, name)


def longest_rebuild_path(db_path: Path) -> Path:
    """Return the longest path a rebuild of ``db_path`` has SQLite open."""
    return max(_sqlite_sidecars(_temporary_db_path(db_path)), key=lambda path: len(path.name))


def _cleanup_sqlite_family(db_path: Path) -> None:
    db_path.unlink(missing_ok=True)
    for sidecar in _sqlite_sidecars(db_path):
        sidecar.unlink(missing_ok=True)


def _validate_sqlite_integrity(db_path: Path) -> None:
    uri = read_only_uri(db_path.resolve(), immutable=True)
    connection = sqlite3.connect(uri, uri=True)
    try:
        rows = connection.execute("PRAGMA integrity_check;").fetchall()
    finally:
        connection.close()
    if rows != [("ok",)]:
        raise IndexRebuildError(f"temp index integrity_check failed: {rows!r}")


def _fsync_file(path: Path) -> None:
    with path.open("r+b") as file_handle:
        file_handle.flush()
        os.fsync(file_handle.fileno())


def _inject(fault_injector: FaultInjector | None, point: str) -> None:
    if fault_injector is not None:
        fault_injector(point)
