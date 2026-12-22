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
"""The archive format: a consistent copy of a live vault, written and verified as a ZIP.

A backup is taken while clients keep writing. The bulk is copied without a lock; the
writer locks are then held only long enough to stat every file again and recopy what
moved, plus the journal and the recovery state. An archive is published only after it
was reopened and proven restorable by the very checks ``import`` applies.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import os
import re
import shutil
import stat
import tempfile
import time
import unicodedata
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Final
from uuid import uuid4

from datacron import __version__
from datacron.backup import BackupError, Notice, printable
from datacron.backup.layout import (
    DOCS_ROLE,
    LAYOUT_DUAL,
    LAYOUT_SINGLE,
    MEMORY_ROLE,
    REASON_CHANGING,
    REASON_DAMAGED_HISTORY,
    REASON_DAMAGED_JOURNAL,
    REASON_EMPTIED_MEMORY,
    REASON_EMPTY_FOLDER,
    REASON_LEFT_BY_MIGRATION,
    REASON_MISSING_FOLDER,
    REASON_PENDING_OUTSIDE,
    REASON_UNREADABLE,
    REASON_UNSAFE_NAME,
    REASONS,
    Listed,
    VaultSources,
    count_documents_left_out,
    iter_documents,
    iter_history,
    iter_vault_files,
    still_listed,
)
from datacron.backup.leftovers import (
    new_temporary_folder,
    remove_leftovers,
    remove_temporary_folders,
    temporary_folder,
)
from datacron.backup.rotation import INCOMPLETE_KEPT
from datacron.core.config import (
    DEFAULT_HISTORY_RETENTION_DAYS,
    DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    HISTORY_DIR_NAME,
    MEMORY_ROOT_SUBFOLDERS,
    OPLOG_DIR_NAME,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    load_vault_config,
)
from datacron.core.durability import (
    is_os_metadata_file,
    read_bytes_with_windows_retry,
    replace_with_windows_retry,
)
from datacron.core.operation_log import OperationJournal, OperationLogError
from datacron.core.paths import read_ulid_mappings
from datacron.core.vault import MIGRATED_ULID_SIDECAR_FILENAME, ULID_SIDECAR_FILENAME
from datacron.core.vault_writer import VaultLockBusyError, hold_sidecar_lock
from datacron.migration import TOMBSTONE_PREFIX, holds_notes

__all__ = [
    "FORMAT_NAME",
    "FORMAT_VERSION",
    "MANIFEST_NAME",
    "ArchiveEntry",
    "Manifest",
    "Problem",
    "Snapshot",
    "archive_readable",
    "extract_archive",
    "publish_file",
    "remove_partial_copies",
    "snapshot_vault",
    "validate_entry_path",
    "verify_archive",
    "write_archive",
]

FORMAT_NAME: Final[str] = "datacron-backup"
FORMAT_VERSION: Final[int] = 1
MANIFEST_NAME: Final[str] = "manifest.json"
_PARTIAL_SUFFIX: Final[str] = ".partial"
# A manifest folder that is the root of its vault.
_ROOT_FOLDER: Final[str] = "."
# The day of an ISO 8601 timestamp.
_DATE_CHARS: Final[int] = 10

# Ceilings an archive must stay within, applied when it is written and when it is read.
MAX_ENTRIES: Final[int] = 1_000_000
MAX_TOTAL_BYTES: Final[int] = 64 * 1024**3
MAX_MANIFEST_BYTES: Final[int] = 256 * 1024**2
MAX_COMPRESSION_RATIO: Final[int] = 200
# Files below this size cannot do harm however well they compress.
RATIO_CHECK_MIN_BYTES: Final[int] = 1024**2
_MAX_NAME_PART_BYTES: Final[int] = 255
_CHUNK_BYTES: Final[int] = 1024 * 1024
# Above this size a file is streamed instead of being held in memory at once.
_STREAM_ABOVE_BYTES: Final[int] = 8 * 1024**2
_RATIO_PROBE_MIN_BYTES: Final[int] = 1024
_STABLE_READ_ATTEMPTS: Final[int] = 5
_STABLE_READ_PAUSE_SECONDS: Final[float] = 0.05
# Modification times are kept inside what a ZIP date can hold: 1980 to 2107.
_MIN_MTIME_NS: Final[int] = 315_619_200 * 10**9
_MAX_MTIME_NS: Final[int] = 4_354_732_800 * 10**9
# How long the writer locks may be held. A writer gives up after its own five seconds.
LOCKED_BUDGET_SECONDS: Final[float] = 2.0
LOCKED_ATTEMPTS: Final[int] = 3
# The last attempt may hold longer, still under what a writer waits.
LOCKED_LAST_FACTOR: Final[float] = 1.5
# Longer than the pause of a waiting writer between two tries, so that it gets in.
LOCKED_PAUSE_SECONDS: Final[float] = 0.25
_ZIP_ENCRYPTED_FLAG: Final[int] = 0x1
# One journal record; the journal itself may grow as large as the vault needs.
MAX_JOURNAL_LINE_BYTES: Final[int] = 16 * 1024**2
# A cloud placeholder: opening it would download the whole archive.
_CLOUD_ONLY_ATTRIBUTES: Final[int] = 0x1000 | 0x40000 | 0x400000
_MAX_LISTED: Final[int] = 10

_WINDOWS_FORBIDDEN_CHARS: Final[frozenset[str]] = frozenset('<>:"\\|?*')
_WINDOWS_RESERVED_NAMES: Final[frozenset[str]] = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"{prefix}{digit}" for prefix in ("com", "lpt") for digit in "0123456789\u00b9\u00b2\u00b3"}
)

_OPLOG_PREFIX: Final[str] = f"{SIDECAR_DIR_NAME}/{OPLOG_DIR_NAME}/"
_JOURNAL_PATH: Final[str] = f"{_OPLOG_PREFIX}operations.jsonl"
_HISTORY_PREFIX: Final[str] = f"{SIDECAR_DIR_NAME}/{HISTORY_DIR_NAME}/"
_CONFIG_PATH: Final[str] = f"{SIDECAR_DIR_NAME}/{VAULT_CONFIG_FILENAME}"
_ULID_PATHS: Final[tuple[str, ...]] = (
    f"{SIDECAR_DIR_NAME}/{ULID_SIDECAR_FILENAME}",
    f"{SIDECAR_DIR_NAME}/{MIGRATED_ULID_SIDECAR_FILENAME}",
)
# Never skipped: without one of these an archive cannot be restored faithfully.
_ESSENTIAL_PATHS: Final[tuple[str, ...]] = (_CONFIG_PATH, _JOURNAL_PATH, *_ULID_PATHS)
_PENDING_PREFIXES: Final[tuple[str, ...]] = (
    f"{_OPLOG_PREFIX}pending/",
    f"{_OPLOG_PREFIX}batches/pending/",
    f"{_OPLOG_PREFIX}batches/stage/",
)
# The receipts of operations and batches not finished yet, and what they name notes by.
_RECEIPT_PREFIXES: Final[tuple[str, ...]] = _PENDING_PREFIXES[:2]
_RECEIPT_PATH_KEYS: Final[frozenset[str]] = frozenset(
    {"rel_path", "source_rel_path", "target_rel_path"}
)
_SHA256: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")
# Read only while the writer locks are held: an open handle on a pending or staged
# file makes the writer's own replace fail, and these are the state being committed.
_LOCKED_ONLY: Final[tuple[str, ...]] = (
    *_PENDING_PREFIXES,
    _JOURNAL_PATH,
    *_ULID_PATHS,
    _CONFIG_PATH,
)

PhaseHook = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class ArchiveEntry:
    """One file of an archive, as the manifest describes it."""

    role: str
    path: str
    size: int
    sha256: str
    mtime_ns: int

    @property
    def name(self) -> str:
        return f"{self.role}/{self.path}"


@dataclass(frozen=True, slots=True)
class Problem:
    """One file or folder an archive could not hold, and why."""

    role: str
    path: str
    reason: str


@dataclass(frozen=True, slots=True)
class Emptied:
    """A folder that gave files to the last complete archive and is now empty."""

    role: str
    path: str
    files: int
    # When the last complete archive that held those files was made.
    since: str

    @property
    def label(self) -> str:
        return f"{self.role}/{self.path}"

    @property
    def notice(self) -> Notice:
        return Notice(
            "backup.notice.folder_emptied",
            {"path": self.label, "date": self.since[:_DATE_CHARS], "files": self.files},
        )


@dataclass(frozen=True, slots=True)
class Manifest:
    """The description every archive carries, readable without Datacron."""

    format_version: int
    datacron_version: str
    created: str
    set_id: str
    layout: str
    history_included: bool
    pending_operation: bool
    journal_torn_tail: bool
    missing_history: int
    write_folders: tuple[tuple[str, str], ...]
    runbook_vault: tuple[str, str] | None
    files: tuple[ArchiveEntry, ...]
    problems: tuple[Problem, ...] = ()
    emptied: tuple[Emptied, ...] = ()

    @property
    def incomplete(self) -> bool:
        return bool(self.problems)

    def to_bytes(self) -> bytes:
        payload = {
            "format": FORMAT_NAME,
            "format_version": self.format_version,
            "datacron_version": self.datacron_version,
            "created": self.created,
            "set_id": self.set_id,
            "layout": self.layout,
            "history_included": self.history_included,
            "pending_operation": self.pending_operation,
            "journal_torn_tail": self.journal_torn_tail,
            "missing_history": self.missing_history,
            "incomplete": self.incomplete,
            "problems": [
                {"role": item.role, "path": item.path, "reason": item.reason}
                for item in self.problems
            ],
            "emptied": [
                {"role": i.role, "path": i.path, "files": i.files, "since": i.since}
                for i in self.emptied
            ],
            "write_folders": [{"role": role, "path": path} for role, path in self.write_folders],
            "runbook_vault": None
            if self.runbook_vault is None
            else {"role": self.runbook_vault[0], "path": self.runbook_vault[1]},
            "files": [
                {
                    "role": entry.role,
                    "path": entry.path,
                    "size": entry.size,
                    "sha256": entry.sha256,
                    "mtime_ns": entry.mtime_ns,
                }
                for entry in self.files
            ],
        }
        return (json.dumps(payload, indent=1) + "\n").encode("ascii")


@dataclass(slots=True)
class _Staged:
    entry: ArchiveEntry
    offset: int
    source: Path
    source_size: int
    source_mtime_ns: int


@dataclass(slots=True)
class Snapshot:
    """A consistent copy of a vault, held in a local staging folder."""

    sources: VaultSources
    created: datetime
    set_id: str
    spool: Path
    # Taken outside the writer locks and never looked at again under them.
    documents: set[tuple[str, str]] = field(default_factory=set)
    files: dict[tuple[str, str], _Staged] = field(default_factory=dict)
    problems: dict[tuple[str, str], str] = field(default_factory=dict)
    held_folders: tuple[Path, ...] = ()
    held_mounts: tuple[Path, ...] = ()
    held_files: dict[str, int] = field(default_factory=dict)
    held_since: dict[str, str] = field(default_factory=dict)
    emptied: list[Emptied] = field(default_factory=list)
    emptied_folders: list[Path] = field(default_factory=list)
    pending_operation: bool = False
    notices: list[Notice] = field(default_factory=list)
    documents_left_out: int = 0
    locked_seconds: float = 0.0
    # One handle for every read: opening a file is what costs under an antivirus.
    reader: IO[bytes] | None = None

    def chunks(self, item: _Staged) -> Iterator[bytes]:
        """Yield the staged bytes of one file."""
        if self.reader is None:
            self.reader = self.spool.open("rb")
        offset, left = item.offset, item.entry.size
        while left:
            self.reader.seek(offset)
            chunk = self.reader.read(min(left, _CHUNK_BYTES))
            if not chunk:
                return
            offset += len(chunk)
            left -= len(chunk)
            yield chunk

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
            self.reader = None

    def read(self, item: _Staged) -> bytes:
        return b"".join(self.chunks(item))

    def listed_problems(self) -> tuple[Problem, ...]:
        return tuple(
            Problem(role, path, reason) for (role, path), reason in sorted(self.problems.items())
        )


def validate_entry_path(path: str) -> None:
    """Refuse a relative path that could escape a target or not exist on Windows."""
    for part in path.split("/"):
        stem = part.split(".", 1)[0].rstrip(" ").casefold()
        if (
            not part
            or part in {".", ".."}
            or part.endswith((".", " "))
            or stem in _WINDOWS_RESERVED_NAMES
            or any(char in _WINDOWS_FORBIDDEN_CHARS for char in part)
            or any(unicodedata.category(char) in {"Cc", "Cs"} for char in part)
            or len(part.encode("utf-8", "surrogatepass")) > _MAX_NAME_PART_BYTES
        ):
            raise BackupError("backup.error.unsafe_name", path=ascii(path)[1:-1])


def _validate_inventory(entries: tuple[ArchiveEntry, ...]) -> None:
    """Refuse a name that is unsafe or listed twice, and a file that is also a folder.

    Names that differ only by case or Unicode form are legitimate: an import onto a
    filesystem that cannot hold both gives the second a suffix.
    """
    files: set[tuple[str, str]] = set()
    folders: set[tuple[str, str]] = set()
    for entry in entries:
        if entry.role not in {MEMORY_ROLE, DOCS_ROLE}:
            raise BackupError("backup.error.invalid_manifest", detail=ascii(entry.role))
        validate_entry_path(entry.path)
        parts = entry.path.split("/")
        if entry.role == DOCS_ROLE and parts[0].casefold() == SIDECAR_DIR_NAME:
            raise BackupError("backup.error.unsafe_name", path=entry.name)
        folders.update((entry.role, "/".join(parts[:depth])) for depth in range(1, len(parts)))
        if (entry.role, entry.path) in files:
            raise BackupError("backup.error.name_collision", path=entry.name)
        files.add((entry.role, entry.path))
    clashes = files & folders
    if clashes:
        raise BackupError("backup.error.name_collision", path=min(clashes)[1])


def _file_chunks(path: Path, size: int) -> Iterator[bytes]:
    if size <= _STREAM_ABOVE_BYTES:
        yield read_bytes_with_windows_retry(path)
        return
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            yield chunk


def _no_check() -> None:
    """Nobody is waiting: read on."""


def _stable_read(
    path: Path, sink: IO[bytes], check: Callable[[], None] = _no_check
) -> tuple[int, str, os.stat_result] | None:
    """Append to ``sink`` the bytes of a file that did not change while read.

    Return their size, hash and the status of the file, or ``None`` if it vanished.
    Raises :class:`BlockingIOError` when it keeps changing.
    """
    start = sink.seek(0, os.SEEK_END)
    for _attempt in range(_STABLE_READ_ATTEMPTS):
        sink.seek(start)
        sink.truncate()
        digest = hashlib.sha256()
        size = 0
        try:
            before = os.stat(path)
            for chunk in _file_chunks(path, before.st_size):
                check()
                sink.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            after = os.stat(path)
        except FileNotFoundError:
            return None
        unchanged = (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
        if unchanged and size == after.st_size:
            return size, digest.hexdigest(), after
        time.sleep(_STABLE_READ_PAUSE_SECONDS)
    sink.seek(start)
    sink.truncate()
    raise BlockingIOError(str(path))


def _is_essential(role: str, relative: str) -> bool:
    """Return whether ``relative`` is, or contains, a file no archive may lack."""
    return role == MEMORY_ROLE and any(
        path == relative or path.startswith(f"{relative}/") for path in _ESSENTIAL_PATHS
    )


class _Stager:
    """Append source files to one spool file, kept beside no name of the vault."""

    def __init__(self, sink: IO[bytes], snapshot: Snapshot) -> None:
        self._sink = sink
        self._snapshot = snapshot
        # Called between chunks, so that one large file cannot keep the writer locks.
        self.check: Callable[[], None] = _no_check

    def report(self, role: str, relative: str, reason: str) -> None:
        """Label one entry left aside; refuse when the archive cannot do without it."""
        if _is_essential(role, relative):
            raise BackupError("backup.error.essential_unreadable", path=relative, reason=reason)
        self.drop((role, relative))
        self._snapshot.problems[(role, relative)] = reason

    def drop(self, key: tuple[str, str]) -> None:
        self._snapshot.files.pop(key, None)

    def copy(self, role: str, relative: str, source: Path, listed: Listed | None = None) -> None:
        """Take one file, or label why it could not be taken.

        With ``listed``, no writer can be replacing the file: one that cannot be
        found while its folder still lists it is labelled, not taken for deleted.
        Raises :class:`BlockingIOError` when it keeps changing.
        """
        key = (role, relative)
        try:
            validate_entry_path(relative)
        except BackupError:
            self.report(role, relative, REASON_UNSAFE_NAME)
            return
        offset = self._sink.seek(0, os.SEEK_END)
        try:
            read = _stable_read(source, self._sink, self.check)
        except BlockingIOError:
            self.drop(key)
            raise
        except OSError:
            self.report(role, relative, REASON_UNREADABLE)
            return
        self.drop(key)
        self._snapshot.problems.pop(key, None)
        if read is None:
            if listed is not None and still_listed(source, listed):
                self.report(role, relative, REASON_UNREADABLE)
            return
        size, digest, source_stat = read
        self._sink.flush()
        mtime_ns = min(max(source_stat.st_mtime_ns, _MIN_MTIME_NS), _MAX_MTIME_NS)
        entry = ArchiveEntry(role, relative, size, digest, mtime_ns)
        self._snapshot.files[key] = _Staged(
            entry, offset, source, source_stat.st_size, source_stat.st_mtime_ns
        )

    def copy_blob(self, relative: str, source: Path, listed: Listed | None = None) -> None:
        try:
            self.copy(MEMORY_ROLE, relative, source, listed)
        except BlockingIOError:
            self.report(MEMORY_ROLE, relative, REASON_CHANGING)
            return
        held = self._snapshot.files.get((MEMORY_ROLE, relative))
        if held is not None and held.entry.sha256 != source.name:
            # A damaged blob is left out, so that the rest stays restorable.
            self.report(MEMORY_ROLE, relative, REASON_DAMAGED_HISTORY)
            notice = Notice("backup.notice.corrupt_history", {"name": source.name})
            if notice not in self._snapshot.notices:
                self._snapshot.notices.append(notice)


@contextmanager
def _writer_locks(sources: VaultSources, timeout_seconds: float) -> Iterator[None]:
    """Hold the writer's mutation then oplog locks, in the order the writer takes them."""
    try:
        with (
            hold_sidecar_lock(
                sources.sidecar,
                anchor=sources.memory_base,
                key="mutation",
                timeout_seconds=timeout_seconds,
            ),
            hold_sidecar_lock(
                sources.sidecar,
                anchor=sources.memory_base,
                key="oplog",
                timeout_seconds=timeout_seconds,
            ),
        ):
            yield
    except VaultLockBusyError as exc:
        raise BackupError("backup.error.lock_busy", path=str(sources.memory_base)) from exc


class _OverBudgetError(Exception):
    """The locked pass took too long: release the writer and start it again."""


def _forget_gone(
    stager: _Stager,
    snapshot: Snapshot,
    present: set[tuple[str, str]],
    odd: set[tuple[str, str]],
) -> None:
    """Drop the files and labels of entries that are no longer there."""
    for key in list(snapshot.files):
        outside = key in snapshot.documents or key[1].startswith(_HISTORY_PREFIX)
        if key not in present and not outside:
            stager.drop(key)
    for key, reason in list(snapshot.problems.items()):
        gone = key not in present and key not in odd and key not in snapshot.documents
        if gone and not key[1].startswith(_HISTORY_PREFIX) and reason != REASON_DAMAGED_JOURNAL:
            del snapshot.problems[key]


def _strings_under(value: object, key: str) -> Iterator[tuple[str, str]]:
    """Yield every ``(key, string)`` of a parsed receipt, however deep."""
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _strings_under(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _strings_under(item, key)
    elif isinstance(value, str):
        yield key, value


def _pending_needs(snapshot: Snapshot) -> tuple[set[str], set[str]]:
    """Return the history blobs and the note paths the pending receipts name.

    Recovery needs those blobs, so even an archive without history keeps them. Every
    hash a receipt holds counts, whichever field carries it: batches and single
    operations alike.
    """
    blobs: set[str] = set()
    paths: set[str] = set()
    for key, item in snapshot.files.items():
        if not key[1].startswith(_RECEIPT_PREFIXES):
            continue
        try:
            payload = json.loads(snapshot.read(item).decode("utf-8"))
            found = list(_strings_under(payload, ""))
        except (ValueError, RecursionError):
            continue  # recovery refuses such a receipt, whatever it names
        blobs.update(value for _name, value in found if _SHA256.fullmatch(value))
        paths.update(value for name, value in found if name in _RECEIPT_PATH_KEYS)
    return blobs, paths


def _check_pending_reach(sources: VaultSources, snapshot: Snapshot) -> None:
    """Report the notes a pending operation touches that this archive does not cover.

    Restored elsewhere, the vault could not finish the operation.
    """
    covered = [*sources.tracked, sources.sidecar]
    if sources.include_documents:
        covered.append(sources.vault_root)
    for relative in sorted(_pending_needs(snapshot)[1]):
        reserved = relative.split("/", 1)[0] in (*MEMORY_ROOT_SUBFOLDERS, SIDECAR_DIR_NAME)
        role, root = (
            (MEMORY_ROLE, sources.memory_base) if reserved else (DOCS_ROLE, sources.vault_root)
        )
        target = root / relative
        if not any(target.is_relative_to(folder) for folder in covered):
            snapshot.problems[(role, relative)] = REASON_PENDING_OUTSIDE


def _check_tombstones(sources: VaultSources, snapshot: Snapshot) -> None:
    """Report the folders where a memory migration left notes: they are not archived."""
    roots = {MEMORY_ROLE: sources.memory_base}
    if sources.memory_root is not None:
        roots[DOCS_ROLE] = sources.vault_root
    for role, root in roots.items():
        for folder in sorted((root / SIDECAR_DIR_NAME).glob(f"{TOMBSTONE_PREFIX}*")):
            try:
                left = folder.is_dir() and holds_notes(folder)
            except OSError:
                left = True
            if left:
                relative = folder.relative_to(root).as_posix()
                snapshot.problems[(role, relative)] = REASON_LEFT_BY_MIGRATION


def _needs_copy(
    snapshot: Snapshot, key: tuple[str, str], status: os.stat_result, *, locked: bool
) -> bool:
    if key[1].startswith(_LOCKED_ONLY):
        return locked
    held = snapshot.files.get(key)
    if held is not None:
        return (status.st_size, status.st_mtime_ns) != (held.source_size, held.source_mtime_ns)
    # Under the lock, what already failed without it is not retried: the writer waits.
    return not (locked and key in snapshot.problems)


def _synchronise(
    sources: VaultSources,
    stager: _Stager,
    snapshot: Snapshot,
    *,
    history: bool,
    deadline: float | None,
) -> None:
    """Copy what moved, drop what vanished, add what appeared.

    With a ``deadline`` the writer locks are held: the state being committed is
    copied too, and the pass stops as soon as the deadline is past.
    """
    locked = deadline is not None
    listed: Listed | None = {} if locked else None

    def check_budget() -> None:
        if deadline is not None and time.monotonic() > deadline:
            raise _OverBudgetError

    stager.check = check_budget
    present: set[tuple[str, str]] = set()
    odd: set[tuple[str, str]] = set()

    def report(role: str, relative: str, reason: str) -> None:
        stager.report(role, relative, reason)
        odd.add((role, relative))

    changed: list[tuple[str, str, Path]] = []
    for role, relative, source, status in iter_vault_files(sources, report):
        check_budget()
        present.add((role, relative))
        if _needs_copy(snapshot, (role, relative), status, locked=locked):
            changed.append((role, relative, source))
    for role, relative, source in changed:
        check_budget()
        try:
            stager.copy(role, relative, source, listed)
        except BlockingIOError:
            if locked:
                stager.report(role, relative, REASON_CHANGING)
    _forget_gone(stager, snapshot, present, odd)
    if locked:
        snapshot.pending_operation = any(
            relative.startswith(_PENDING_PREFIXES)
            and not is_os_metadata_file(sources.memory_base / relative)
            for _role, relative in present
        )
    # Without history, only the blobs a pending receipt names, read under the lock.
    wanted = _pending_needs(snapshot)[0] if locked and not history else set()
    if history or (locked and snapshot.pending_operation):
        for _role, relative, source in iter_history(sources):
            if not history and source.name not in wanted:
                continue
            check_budget()
            key = (MEMORY_ROLE, relative)
            if key not in snapshot.files and key not in snapshot.problems:
                stager.copy_blob(relative, source, listed)


def _copy_documents(sources: VaultSources, stager: _Stager, snapshot: Snapshot) -> None:
    """Take the rest of the documents vault, without ever holding the writer for it."""
    listed: Listed = {}  # documents are read once: a missing one is judged at once
    for role, relative, source in iter_documents(sources, stager.report):
        key = (role, relative)
        if key in snapshot.files:
            continue
        snapshot.documents.add(key)
        try:
            stager.copy(role, relative, source, listed)
        except BlockingIOError:
            stager.report(role, relative, REASON_CHANGING)


def _check_folders(sources: VaultSources, snapshot: Snapshot) -> None:
    """Judge every expected folder that gave no file, and remember those that did.

    An emptied folder is a loss when it was a mount point and is one no longer, or
    when the memory vault reserves it. Any other may be emptied by its owner: it is
    named, and remembered until it holds files again.
    """
    given: Counter[str] = Counter()
    for item in snapshot.files.values():
        given.update(os.path.normcase(parent) for parent in item.source.parents)
    now = snapshot.created.isoformat(timespec="seconds")
    with_files = [folder for folder in sources.tracked if os.path.normcase(folder) in given]
    mounts = [folder for folder in with_files if os.path.ismount(folder)]
    files = {str(folder): given[os.path.normcase(folder)] for folder in with_files}
    since = dict.fromkeys(files, now)

    held = {os.path.normcase(folder) for folder in sources.held}
    mounted = {os.path.normcase(folder) for folder in sources.held_mounts}
    tracked = {os.path.normcase(folder) for folder in sources.tracked}
    reserved = {os.path.normcase(sources.memory_base / name) for name in MEMORY_ROOT_SUBFOLDERS}
    for folder in dict.fromkeys((*sources.required, *sources.held)):
        key = os.path.normcase(folder)
        if key in given:
            continue
        role, relative = _relative_folder(sources, folder) or (DOCS_ROLE, str(folder))
        if not folder.is_dir():
            snapshot.problems.setdefault((role, relative), REASON_MISSING_FOLDER)
        elif key in mounted and not os.path.ismount(folder):
            snapshot.problems.setdefault((role, relative), REASON_EMPTY_FOLDER)
        elif key in held and key in reserved:
            snapshot.problems.setdefault((role, relative), REASON_EMPTIED_MEMORY)
        elif key in held and key in tracked:
            stored = str(folder)
            count = sources.held_files.get(stored, 0)
            then = sources.held_since.get(stored, "")
            emptied = Emptied(role, relative, count, then)
            snapshot.emptied.append(emptied)
            snapshot.emptied_folders.append(folder)
            snapshot.notices.append(emptied.notice)
            # Still expected to hold files: said again until it does, or leaves.
            with_files.append(folder)
            files[stored], since[stored] = count, then
            if key in mounted:
                mounts.append(folder)
    snapshot.held_folders = tuple(with_files)
    snapshot.held_mounts = tuple(mounts)
    snapshot.held_files = files
    snapshot.held_since = since


def _locked_phase(
    sources: VaultSources,
    stager: _Stager,
    snapshot: Snapshot,
    *,
    history: bool,
    timeout_seconds: float,
    phase: PhaseHook,
) -> None:
    """Catch up on what moved while the writer waits, in short holds."""
    for attempt in range(1, LOCKED_ATTEMPTS + 1):
        budget = LOCKED_BUDGET_SECONDS
        if attempt == LOCKED_ATTEMPTS:
            budget *= LOCKED_LAST_FACTOR
        try:
            with _writer_locks(sources, timeout_seconds):
                started = time.monotonic()
                phase("locked")
                _synchronise(sources, stager, snapshot, history=history, deadline=started + budget)
                snapshot.locked_seconds = time.monotonic() - started
            return
        except _OverBudgetError:
            phase("released")
            if attempt == LOCKED_ATTEMPTS:
                raise BackupError("backup.error.vault_too_busy", seconds=budget) from None
            time.sleep(LOCKED_PAUSE_SECONDS)
            _synchronise(sources, stager, snapshot, history=history, deadline=None)


@contextmanager
def snapshot_vault(
    sources: VaultSources,
    *,
    include_history: bool = True,
    lock_timeout_seconds: float = DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    now: datetime | None = None,
    on_phase: PhaseHook | None = None,
) -> Iterator[Snapshot]:
    """Copy a live vault into a staging folder that is removed on exit.

    ``on_phase`` is told ``history``, ``copied``, ``locked`` and ``released``.
    """

    def phase(name: str) -> None:
        if on_phase is not None:
            on_phase(name)

    remove_temporary_folders(Path(tempfile.gettempdir()))
    staging = new_temporary_folder()
    sink: IO[bytes] | None = None
    try:
        spool = staging / "spool"
        snapshot = Snapshot(sources, now or datetime.now(UTC), uuid4().hex, spool)
        sink = spool.open("x+b")
        stager = _Stager(sink, snapshot)
        if include_history:
            for _role, relative, source in iter_history(sources):
                stager.copy_blob(relative, source)
        phase("history")
        _synchronise(sources, stager, snapshot, history=False, deadline=None)
        if sources.include_documents:
            _copy_documents(sources, stager, snapshot)
        phase("copied")
        _locked_phase(
            sources,
            stager,
            snapshot,
            history=include_history,
            timeout_seconds=lock_timeout_seconds,
            phase=phase,
        )
        phase("released")
        _check_folders(sources, snapshot)
        _check_pending_reach(sources, snapshot)
        _check_tombstones(sources, snapshot)
        try:
            snapshot.documents_left_out = count_documents_left_out(sources, set(snapshot.files))
        except OSError:
            snapshot.documents_left_out = 0  # a courtesy count never fails a run
        if snapshot.pending_operation:
            kept: dict[str, object] = {"count": INCOMPLETE_KEPT}
            snapshot.notices.append(Notice("backup.notice.pending_operation", kept))
        sink.close()
        try:
            yield snapshot
        finally:
            snapshot.close()
    finally:
        if sink is not None:
            sink.close()
        shutil.rmtree(staging, ignore_errors=True)


def _journal_records(data: bytes, work: Path) -> tuple[list[tuple[str | None, bool]], bool]:
    """Return ``(before_hash, history_stored)`` per record and whether the tail is torn."""
    oplog = work / SIDECAR_DIR_NAME / OPLOG_DIR_NAME
    oplog.mkdir(parents=True, exist_ok=True)
    # A last record without its newline is an interrupted write even when it parses.
    unterminated = bool(data) and not data.endswith(b"\n")
    attempts = [(data, unterminated)]
    if unterminated:
        attempts.append((data[: data.rfind(b"\n") + 1], True))
    start = 0
    while start < len(data):
        end = data.find(b"\n", start)
        end = len(data) if end < 0 else end
        if end - start > MAX_JOURNAL_LINE_BYTES:
            detail = f"a record is longer than {MAX_JOURNAL_LINE_BYTES} bytes"
            raise BackupError("backup.error.journal_invalid", detail=detail)
        start = end + 1
    failure: Exception | None = None
    for payload, torn in attempts:
        (oplog / "operations.jsonl").write_bytes(payload)
        journal = OperationJournal(
            work, retention_days=DEFAULT_HISTORY_RETENTION_DAYS, history_mode="full"
        )
        try:
            records = journal.read_records(allow_migration=False)
        except (OperationLogError, RecursionError, ValueError, TypeError, KeyError) as exc:
            failure = failure or exc
            continue
        return [(record.before_hash, record.history_stored) for record in records], torn
    raise BackupError("backup.error.journal_invalid", detail=str(failure)) from failure


def _memory_paths(entries: tuple[ArchiveEntry, ...]) -> frozenset[str]:
    return frozenset(entry.path for entry in entries if entry.role == MEMORY_ROLE)


def _check_sidecar(
    files: Mapping[str, Callable[[], bytes]], present: Collection[str], work: Path
) -> tuple[int, bool, str | None]:
    """Load the configuration, identities and journal.

    ``files`` maps memory-relative sidecar paths to readers of their bytes, and
    ``present`` lists the memory paths the archive holds. Return the
    missing history, whether the tail is torn, and why the journal cannot be read.
    """
    config = work / VAULT_CONFIG_FILENAME
    if _CONFIG_PATH not in files:
        raise BackupError("backup.error.config_invalid", detail=_CONFIG_PATH)
    config.write_bytes(files[_CONFIG_PATH]())
    try:
        load_vault_config(config)
    except Exception as exc:  # any loader failure makes the archive unusable
        raise BackupError("backup.error.config_invalid", detail=str(exc)) from exc
    for path in _ULID_PATHS:
        if path in files:
            identities = work / ULID_SIDECAR_FILENAME
            identities.write_bytes(files[path]())
            try:
                read_ulid_mappings(identities)
            except (ValueError, RecursionError) as exc:
                raise BackupError("backup.error.identities_invalid", detail=str(exc)) from exc
    journal = files[_JOURNAL_PATH]() if _JOURNAL_PATH in files else b""
    try:
        records, torn = _journal_records(journal, work)
    except BackupError as exc:
        return 0, False, str(exc.params.get("detail"))
    wanted = {before for before, stored in records if stored and before is not None}
    missing = sum(1 for digest in wanted if f"{_HISTORY_PREFIX}{digest}" not in present)
    return missing, torn, None


def _relative_folder(sources: VaultSources, folder: Path) -> tuple[str, str] | None:
    """Describe a folder by role and relative path, so an import can name it again."""
    for role, root in ((MEMORY_ROLE, sources.memory_base), (DOCS_ROLE, sources.vault_root)):
        if folder.is_relative_to(root):
            return role, folder.relative_to(root).as_posix()
    return None


def _zip_info(entry: ArchiveEntry) -> zipfile.ZipInfo:
    moment = time.localtime(entry.mtime_ns / 1e9)
    date_time = (
        moment.tm_year,
        moment.tm_mon,
        moment.tm_mday,
        moment.tm_hour,
        moment.tm_min,
        moment.tm_sec,
    )
    info = zipfile.ZipInfo(entry.name, date_time=date_time)
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    return info


def _compression(snapshot: Snapshot, item: _Staged) -> int:
    """Store a file that compresses past the ceiling, so that an import accepts it."""
    if item.entry.size >= _RATIO_PROBE_MIN_BYTES:
        probe = zlib.compressobj()
        packed = sum(len(probe.compress(chunk)) for chunk in snapshot.chunks(item))
        packed += len(probe.flush())
        if item.entry.size > packed * MAX_COMPRESSION_RATIO // 2:
            return zipfile.ZIP_STORED
    return zipfile.ZIP_DEFLATED


def write_archive(snapshot: Snapshot, target: Path, *, include_history: bool) -> Manifest:
    """Write the snapshot as a ZIP at ``target`` and prove it restorable before returning."""
    needed = {f"{_HISTORY_PREFIX}{digest}" for digest in _pending_needs(snapshot)[0]}
    staged = [
        item
        for key, item in sorted(snapshot.files.items())
        if include_history or not key[1].startswith(_HISTORY_PREFIX) or key[1] in needed
    ]
    entries = tuple(item.entry for item in staged)
    _validate_inventory(entries)
    view = {
        item.entry.path: _reader(snapshot.read(item))
        for item in staged
        if _is_checked_sidecar(item.entry)
    }
    with temporary_folder() as work:
        missing, torn, damaged = _check_sidecar(view, _memory_paths(entries), work)
    if damaged is not None:
        snapshot.problems[(MEMORY_ROLE, _JOURNAL_PATH)] = REASON_DAMAGED_JOURNAL
    notice = Notice("backup.notice.journal_torn")
    if torn and notice not in snapshot.notices:
        snapshot.notices.append(notice)
    sources = snapshot.sources
    folders = [_relative_folder(sources, folder) for folder in sources.write_folders]
    manifest = Manifest(
        format_version=FORMAT_VERSION,
        datacron_version=__version__,
        created=snapshot.created.isoformat(timespec="seconds"),
        set_id=snapshot.set_id,
        layout=sources.layout,
        history_included=include_history,
        pending_operation=snapshot.pending_operation or torn,
        journal_torn_tail=torn,
        missing_history=missing,
        write_folders=tuple(folder for folder in folders if folder is not None),
        runbook_vault=None
        if sources.runbook_vault is None
        else _relative_folder(sources, sources.runbook_vault),
        files=entries,
        problems=snapshot.listed_problems(),
        emptied=tuple(snapshot.emptied),
    )
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for item in staged:
            info = _zip_info(item.entry)
            info.compress_type = _compression(snapshot, item)
            info.file_size = item.entry.size
            with archive.open(info, "w") as member:
                for chunk in snapshot.chunks(item):
                    member.write(chunk)
        archive.writestr(MANIFEST_NAME, manifest.to_bytes())
    verify_archive(target)
    return manifest


def _require(condition: bool, detail: str) -> None:
    if not condition:
        raise BackupError("backup.error.invalid_manifest", detail=detail)


def _folder(value: object) -> tuple[str, str]:
    if not isinstance(value, dict):
        raise BackupError("backup.error.invalid_manifest", detail="folder")
    role, path = value.get("role"), value.get("path")
    _require(role in {MEMORY_ROLE, DOCS_ROLE} and isinstance(path, str), "folder")
    if path != _ROOT_FOLDER:
        validate_entry_path(str(path))
    return str(role), str(path)


def _entry(row: object) -> ArchiveEntry:
    if not isinstance(row, dict):
        raise BackupError("backup.error.invalid_manifest", detail="files")
    role, path, size = row.get("role"), row.get("path"), row.get("size")
    digest, mtime_ns = row.get("sha256"), row.get("mtime_ns")
    if not (
        isinstance(role, str)
        and isinstance(path, str)
        and type(size) is int
        and size >= 0
        and isinstance(digest, str)
        and type(mtime_ns) is int
        and _MIN_MTIME_NS <= mtime_ns <= _MAX_MTIME_NS
    ):
        raise BackupError("backup.error.invalid_manifest", detail="files")
    return ArchiveEntry(role, path, size, digest, mtime_ns)


def _problem(row: object) -> Problem:
    if not isinstance(row, dict):
        raise BackupError("backup.error.invalid_manifest", detail="problems")
    role, path, reason = row.get("role"), row.get("path"), row.get("reason")
    if not (isinstance(role, str) and isinstance(path, str) and reason in REASONS):
        raise BackupError("backup.error.invalid_manifest", detail="problems")
    return Problem(role, path, str(reason))


def _emptied(row: object) -> Emptied:
    if not isinstance(row, dict):
        raise BackupError("backup.error.invalid_manifest", detail="emptied")
    role, path = row.get("role"), row.get("path")
    files, since = row.get("files"), row.get("since")
    if not (
        isinstance(role, str)
        and isinstance(path, str)
        and type(files) is int
        and isinstance(since, str)
    ):
        raise BackupError("backup.error.invalid_manifest", detail="emptied")
    return Emptied(role, path, files, since)


def _parse_manifest(raw: bytes) -> Manifest:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise BackupError("backup.error.invalid_manifest", detail=str(exc)) from exc
    if not isinstance(payload, dict) or payload.get("format") != FORMAT_NAME:
        raise BackupError("backup.error.invalid_manifest", detail="format")
    version = payload.get("format_version")
    if type(version) is not int or version < 1:
        raise BackupError("backup.error.invalid_manifest", detail="format_version")
    if version > FORMAT_VERSION:
        raise BackupError(
            "backup.error.newer_format",
            version=version,
            datacron=printable(str(payload.get("datacron_version"))),
        )
    rows, layout = payload.get("files"), payload.get("layout")
    folders, runbooks = payload.get("write_folders"), payload.get("runbook_vault")
    missing = payload.get("missing_history")
    problems, emptied = payload.get("problems", []), payload.get("emptied", [])
    if not (
        isinstance(rows, list)
        and layout in {LAYOUT_SINGLE, LAYOUT_DUAL}
        and isinstance(folders, list)
        and type(missing) is int
        and isinstance(problems, list)
        and isinstance(emptied, list)
    ):
        raise BackupError("backup.error.invalid_manifest", detail="layout")
    return Manifest(
        format_version=version,
        datacron_version=printable(str(payload.get("datacron_version"))),
        created=printable(str(payload.get("created"))),
        set_id=printable(str(payload.get("set_id"))),
        layout=str(layout),
        history_included=payload.get("history_included") is True,
        pending_operation=payload.get("pending_operation") is True,
        journal_torn_tail=payload.get("journal_torn_tail") is True,
        missing_history=missing,
        write_folders=tuple(_folder(folder) for folder in folders),
        runbook_vault=None if runbooks is None else _folder(runbooks),
        files=tuple(_entry(row) for row in rows),
        problems=tuple(_problem(row) for row in problems),
        emptied=tuple(_emptied(row) for row in emptied),
    )


def _bloated(size: int, packed: int) -> bool:
    return size >= RATIO_CHECK_MIN_BYTES and size > max(packed, 1) * MAX_COMPRESSION_RATIO


def _read_members(archive: zipfile.ZipFile) -> Manifest:
    """Check the member list against the manifest before any member is extracted."""
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES + 1:
        raise BackupError("backup.error.too_large", detail=str(len(infos)))
    members = {info.filename: info for info in infos}
    _require(len(members) == len(infos), "duplicate entry")
    header = members.pop(MANIFEST_NAME, None)
    if header is None:
        raise BackupError("backup.error.invalid_manifest", detail=MANIFEST_NAME)
    if header.file_size > MAX_MANIFEST_BYTES or _bloated(header.file_size, header.compress_size):
        raise BackupError("backup.error.too_large", detail=MANIFEST_NAME)
    unpacked = sum(info.file_size for info in members.values())
    if unpacked > MAX_TOTAL_BYTES or _bloated(
        unpacked, sum(info.compress_size for info in members.values())
    ):
        raise BackupError("backup.error.too_large", detail=str(unpacked))
    if header.flag_bits & _ZIP_ENCRYPTED_FLAG:
        raise BackupError("backup.error.invalid_manifest", detail="encrypted")
    manifest = _parse_manifest(archive.read(header))
    _validate_inventory(manifest.files)
    expected = {entry.name: entry for entry in manifest.files}
    differing = sorted(set(members) ^ set(expected))
    if differing:
        raise BackupError("backup.error.entries_differ", names=ascii(differing[:_MAX_LISTED])[1:-1])
    for name, info in members.items():
        entry = expected[name]
        mode = info.external_attr >> 16
        if info.is_dir() or stat.S_ISLNK(mode) or info.flag_bits & _ZIP_ENCRYPTED_FLAG:
            raise BackupError("backup.error.unsafe_name", path=ascii(name)[1:-1])
        if info.file_size != entry.size:
            raise BackupError("backup.error.content_differs", path=name)
        if _bloated(entry.size, info.compress_size):
            raise BackupError("backup.error.too_large", detail=printable(name))
    return manifest


def _is_checked_sidecar(entry: ArchiveEntry) -> bool:
    """Only the configuration, identities and journal are ever held in memory."""
    return entry.role == MEMORY_ROLE and entry.path in _ESSENTIAL_PATHS


def _copy_member(archive: zipfile.ZipFile, entry: ArchiveEntry, stream: IO[bytes] | None) -> bytes:
    """Stream one member, verifying size and hash, into ``stream`` when given.

    Return the bytes of a file that is checked afterwards, else nothing.
    """
    digest = hashlib.sha256()
    size = 0
    kept = bytearray()
    is_blob = entry.path.startswith(_HISTORY_PREFIX)
    keep = _is_checked_sidecar(entry)
    with archive.open(entry.name) as source:
        while chunk := source.read(_CHUNK_BYTES):
            size += len(chunk)
            if size > entry.size:
                break
            digest.update(chunk)
            if keep:
                kept.extend(chunk)
            if stream is not None:
                stream.write(chunk)
    if size != entry.size or digest.hexdigest() != entry.sha256:
        raise BackupError("backup.error.content_differs", path=entry.name)
    if is_blob and entry.path != f"{_HISTORY_PREFIX}{entry.sha256}":
        raise BackupError("backup.error.content_differs", path=entry.name)
    return bytes(kept)


def _suffixed(path: Path, number: int) -> Path:
    return path.with_name(f"{path.stem} ({number}){path.suffix}")


def _folded(name: str) -> str:
    """Return what a disk blind to case and Unicode form makes of ``name``."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", name).casefold())


def _merged_with(made: Mapping[str, Path], wanted: str, taken: Path) -> str | None:
    """Return the folder of this import that the disk holds as one with ``taken``."""
    for name in made:
        if _folded(name) == _folded(wanted):
            return name
    if not taken.exists():
        return None
    return next((name for name, folder in made.items() if os.path.samefile(folder, taken)), None)


def _free_folder(
    root: Path, parts: list[str], made: dict[str, Path], merged: list[tuple[str, str]]
) -> Path:
    """Create the folders of one entry, stepping aside from a file holding a name.

    Two folders the disk holds as one stay merged, and the pair is added to
    ``merged``. ``made`` holds the folders this import created under ``root``.
    """
    folder = root
    for depth, part in enumerate(parts, start=1):
        wanted = "/".join(parts[:depth])
        if wanted in made:
            folder = made[wanted]
            continue
        candidate, number = folder / part, 1
        while True:
            try:
                candidate.mkdir()
            except FileExistsError:
                other = _merged_with(made, wanted, candidate)
                if other is None:
                    number += 1
                    candidate = _suffixed(folder / part, number)
                    continue
                merged.append((wanted, other))
                candidate = made[other]
            break
        folder = made[wanted] = candidate
    return folder


def _create(
    root: Path, relative: str, made: dict[str, Path], merged: list[tuple[str, str]]
) -> tuple[Path, IO[bytes]]:
    """Open a new file for ``relative``; a name the filesystem holds already gets a suffix."""
    *parents, name = relative.split("/")
    wanted = _free_folder(root, parents, made, merged) / name
    candidate, number = wanted, 1
    while True:
        try:
            return candidate, candidate.open("xb")
        except OSError as exc:
            if not isinstance(exc, FileExistsError) and not os.path.lexists(candidate):
                raise
            number += 1
            candidate = _suffixed(wanted, number)


@contextmanager
def _opened(path: Path) -> Iterator[zipfile.ZipFile]:
    """Open an archive, turning every way a damaged ZIP fails into one refusal."""
    try:
        with zipfile.ZipFile(path) as archive:
            yield archive
    except FileNotFoundError as exc:
        raise BackupError("backup.error.archive_missing", path=str(path)) from exc
    except (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, RuntimeError) as exc:
        raise BackupError("backup.error.corrupt", path=str(path), detail=str(exc)) from exc


def _reader(content: bytes) -> Callable[[], bytes]:
    return lambda: content


def _verify_members(
    archive: zipfile.ZipFile,
    manifest: Manifest,
    roots: Mapping[str, Path] | None,
) -> tuple[dict[ArchiveEntry, Path], list[tuple[str, str]], list[tuple[str, str]]]:
    """Check every member, writing it under ``roots`` when given.

    Return where each file landed, ``(name, restored name)`` for the files renamed,
    and ``(folder, other folder)`` for the folders the disk merged.
    """
    sidecar: dict[str, Callable[[], bytes]] = {}
    written: dict[ArchiveEntry, Path] = {}
    renamed: list[tuple[str, str]] = []
    merged: list[tuple[str, str]] = []
    # Both roles share one folder in a single vault, hence one record per folder.
    made: dict[Path, dict[str, Path]] = {}
    for entry in manifest.files:
        if roots is None:
            content = _copy_member(archive, entry, None)
        else:
            root = roots[entry.role]
            pairs: list[tuple[str, str]] = []
            target, stream = _create(root, entry.path, made.setdefault(root, {}), pairs)
            merged.extend((f"{entry.role}/{a}", f"{entry.role}/{b}") for a, b in pairs)
            with stream:
                content = _copy_member(archive, entry, stream)
            written[entry] = target
            landed = target.relative_to(roots[entry.role]).as_posix()
            if landed != entry.path:
                renamed.append((entry.name, f"{entry.role}/{landed}"))
        if _is_checked_sidecar(entry):
            sidecar[entry.path] = _reader(content)
    with temporary_folder() as work:
        _missing, _torn, damaged = _check_sidecar(sidecar, _memory_paths(manifest.files), work)
    labelled = Problem(MEMORY_ROLE, _JOURNAL_PATH, REASON_DAMAGED_JOURNAL) in manifest.problems
    if damaged is not None and not labelled:
        raise BackupError("backup.error.journal_invalid", detail=damaged)
    return written, renamed, merged


def archive_readable(path: Path) -> bool | None:
    """Return whether the directory of an archive opens, without checking its files.

    ``None`` when it cannot be told without downloading it, or it is not there.
    """
    try:
        status = os.stat(path)
    except OSError:
        return None
    if getattr(status, "st_file_attributes", 0) & _CLOUD_ONLY_ATTRIBUTES:
        return None
    try:
        with zipfile.ZipFile(path):
            return True
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
        return False


def verify_archive(path: Path) -> Manifest:
    """Prove every file, name, hash, and the journal, configuration and identities."""
    with _opened(path) as archive:
        manifest = _read_members(archive)
        _verify_members(archive, manifest, None)
    return manifest


def extract_archive(
    path: Path, roots: Mapping[str, Path]
) -> tuple[Manifest, list[tuple[str, str]], list[tuple[str, str]]]:
    """Verify and write every file under the folder of its role, restoring its mtime.

    ``roots`` are empty folders the caller created: every file is opened exclusively.
    Return the manifest, the files that had to be renamed and the folders merged.
    """
    with _opened(path) as archive:
        manifest = _read_members(archive)
        written, renamed, merged = _verify_members(archive, manifest, roots)
    for entry, target in written.items():
        os.utime(target, ns=(entry.mtime_ns, entry.mtime_ns))
    return manifest, renamed, merged


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _partial_name(target: str) -> re.Pattern[str]:
    """Match the temporary names of the files whose name matches ``target``."""
    return re.compile(rf"\.{target}\.[0-9a-f]{{32}}{re.escape(_PARTIAL_SUFFIX)}")


def remove_partial_copies(folder: Path, target: str) -> None:
    """Delete the stale half-written copies of the archives matching ``target``."""
    remove_leftovers(folder, _partial_name(target))


def publish_file(local: Path, target: Path) -> int:
    """Copy a verified archive to ``target`` through a temporary name; return its size.

    The temporary name does not end in ``.zip``, so an interrupted copy is never
    mistaken for a backup, and an existing file is never replaced.
    """
    if os.path.lexists(target):
        raise BackupError("backup.error.output_exists", path=str(target))
    remove_leftovers(target.parent, _partial_name(re.escape(target.name)))
    partial = target.with_name(f".{target.name}.{uuid4().hex}{_PARTIAL_SUFFIX}")
    try:
        shutil.copyfile(local, partial)
        with partial.open("rb+") as stream:
            os.fsync(stream.fileno())
        if _file_digest(partial) != _file_digest(local):
            raise BackupError("backup.error.content_differs", path=str(target))
        replace_with_windows_retry(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target.stat().st_size
