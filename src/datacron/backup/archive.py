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
import os
import shutil
import stat
import tempfile
import time
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from uuid import uuid4

from datacron import __version__
from datacron.backup import BackupError, Notice
from datacron.backup.layout import (
    DOCS_ROLE,
    MEMORY_ROLE,
    VaultSources,
    count_documents_left_out,
    iter_history,
    iter_vault_files,
)
from datacron.core.config import (
    DEFAULT_HISTORY_RETENTION_DAYS,
    DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    HISTORY_DIR_NAME,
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

__all__ = [
    "FORMAT_NAME",
    "FORMAT_VERSION",
    "MANIFEST_NAME",
    "ArchiveEntry",
    "Manifest",
    "Snapshot",
    "extract_archive",
    "publish_file",
    "read_manifest",
    "snapshot_vault",
    "validate_entry_path",
    "verify_archive",
    "write_archive",
]

FORMAT_NAME: Final[str] = "datacron-backup"
FORMAT_VERSION: Final[int] = 1
MANIFEST_NAME: Final[str] = "manifest.json"
_PARTIAL_SUFFIX: Final[str] = ".partial"
_STAGING_PREFIX: Final[str] = "datacron-backup-"

# Ceilings an archive must stay within, applied when it is written and when it is read.
MAX_ENTRIES: Final[int] = 1_000_000
MAX_TOTAL_BYTES: Final[int] = 64 * 1024**3
MAX_MANIFEST_BYTES: Final[int] = 512 * 1024**2
MAX_COMPRESSION_RATIO: Final[int] = 200
# Files below this size cannot do harm however well they compress.
RATIO_CHECK_MIN_BYTES: Final[int] = 1024**2
_MAX_NAME_PART_BYTES: Final[int] = 255
_CHUNK_BYTES: Final[int] = 1024 * 1024
_STABLE_READ_ATTEMPTS: Final[int] = 5
_STABLE_READ_PAUSE_SECONDS: Final[float] = 0.05
_ZIP_EPOCH: Final[tuple[int, int, int, int, int, int]] = (1980, 1, 1, 0, 0, 0)
_ZIP_MAX_YEAR: Final[int] = 2107
_ZIP_ENCRYPTED_FLAG: Final[int] = 0x1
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
_PENDING_PREFIXES: Final[tuple[str, ...]] = (
    f"{_OPLOG_PREFIX}pending/",
    f"{_OPLOG_PREFIX}batches/pending/",
    f"{_OPLOG_PREFIX}batches/stage/",
)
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
    staged: Path
    source_size: int


@dataclass(slots=True)
class Snapshot:
    """A consistent copy of a vault, held in a local staging folder."""

    sources: VaultSources
    created: datetime
    set_id: str
    files: dict[tuple[str, str], _Staged] = field(default_factory=dict)
    pending_operation: bool = False
    notices: list[Notice] = field(default_factory=list)
    documents_left_out: int = 0
    locked_seconds: float = 0.0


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
    """Refuse two names that would land on one file of a case-insensitive filesystem."""
    spellings: dict[tuple[str, str], str] = {}
    files: set[tuple[str, str]] = set()
    folders: set[tuple[str, str]] = set()
    for entry in entries:
        if entry.role not in {MEMORY_ROLE, DOCS_ROLE}:
            raise BackupError("backup.error.invalid_manifest", detail=ascii(entry.role))
        validate_entry_path(entry.path)
        parts = entry.path.split("/")
        if entry.role == DOCS_ROLE and parts[0].casefold() == SIDECAR_DIR_NAME:
            raise BackupError("backup.error.unsafe_name", path=entry.name)
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            key = (entry.role, unicodedata.normalize("NFC", prefix).casefold())
            if spellings.setdefault(key, prefix) != prefix:
                raise BackupError("backup.error.name_collision", path=entry.name)
            if depth < len(parts):
                folders.add(key)
            elif key in files:
                raise BackupError("backup.error.name_collision", path=entry.name)
            else:
                files.add(key)
    clashes = files & folders
    if clashes:
        raise BackupError("backup.error.name_collision", path=spellings[min(clashes)])


def _stable_read(path: Path) -> tuple[bytes, os.stat_result] | None:
    """Return the bytes of a file that did not change while read, or ``None`` if it vanished.

    Raises :class:`BlockingIOError` when it keeps changing.
    """
    for _attempt in range(_STABLE_READ_ATTEMPTS):
        try:
            before = os.stat(path)
            data = read_bytes_with_windows_retry(path)
            after = os.stat(path)
        except FileNotFoundError:
            return None
        unchanged = (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
        if unchanged and len(data) == after.st_size:
            return data, after
        time.sleep(_STABLE_READ_PAUSE_SECONDS)
    raise BlockingIOError(str(path))


class _Stager:
    """Copy source files into numbered staging files, short enough for any filesystem."""

    def __init__(self, staging: Path, snapshot: Snapshot) -> None:
        self._staging = staging
        self._snapshot = snapshot
        self._count = 0

    def copy(self, role: str, relative: str, source: Path) -> None:
        key = (role, relative)
        read = _stable_read(source)
        previous = self._snapshot.files.pop(key, None)
        if previous is not None:
            previous.staged.unlink(missing_ok=True)
        if read is None:
            return
        data, source_stat = read
        self._count += 1
        staged = self._staging / f"{self._count:08d}"
        staged.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        entry = ArchiveEntry(role, relative, len(data), digest, source_stat.st_mtime_ns)
        self._snapshot.files[key] = _Staged(entry, staged, source_stat.st_size)

    def copy_blob(self, relative: str, source: Path) -> None:
        try:
            self.copy(MEMORY_ROLE, relative, source)
        except BlockingIOError:
            return
        held = self._snapshot.files.get((MEMORY_ROLE, relative))
        if held is not None and held.entry.sha256 != source.name:
            # Keeping a damaged blob would make every later backup unpublishable.
            del self._snapshot.files[(MEMORY_ROLE, relative)]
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


def _catch_up(sources: VaultSources, stager: _Stager, snapshot: Snapshot, history: bool) -> None:
    """Under the writer locks: recopy what moved, drop what vanished, add what appeared."""
    present: set[tuple[str, str]] = set()
    for role, relative, source in iter_vault_files(sources):
        present.add((role, relative))
        held = snapshot.files.get((role, relative))
        if held is not None and not relative.startswith(_LOCKED_ONLY):
            try:
                current = os.stat(source)
            except FileNotFoundError:
                present.discard((role, relative))
                continue
            if (current.st_size, current.st_mtime_ns) == (held.source_size, held.entry.mtime_ns):
                continue
        try:
            stager.copy(role, relative, source)
        except BlockingIOError as exc:
            raise BackupError("backup.error.file_keeps_changing", path=str(source)) from exc
    for key in list(snapshot.files):
        if key not in present and not key[1].startswith(_HISTORY_PREFIX):
            del snapshot.files[key]
    snapshot.pending_operation = any(
        relative.startswith(_PENDING_PREFIXES)
        and not is_os_metadata_file(sources.memory_base / relative)
        for _role, relative in present
    )
    if history:
        for _role, relative, source in iter_history(sources):
            if (MEMORY_ROLE, relative) not in snapshot.files:
                stager.copy_blob(relative, source)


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

    staging = Path(tempfile.mkdtemp(prefix=_STAGING_PREFIX)).resolve()
    try:
        snapshot = Snapshot(sources, now or datetime.now(UTC), uuid4().hex)
        stager = _Stager(staging, snapshot)
        if include_history:
            for _role, relative, source in iter_history(sources):
                stager.copy_blob(relative, source)
        phase("history")
        for role, relative, source in iter_vault_files(sources):
            if relative.startswith(_LOCKED_ONLY):
                continue
            try:
                stager.copy(role, relative, source)
            except BlockingIOError:
                continue  # taken again under the locks
        phase("copied")
        started = time.monotonic()
        with _writer_locks(sources, lock_timeout_seconds):
            phase("locked")
            _catch_up(sources, stager, snapshot, include_history)
        snapshot.locked_seconds = time.monotonic() - started
        phase("released")
        snapshot.documents_left_out = count_documents_left_out(sources, set(snapshot.files))
        if snapshot.pending_operation:
            snapshot.notices.append(Notice("backup.notice.pending_operation"))
        yield snapshot
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _journal_records(data: bytes, work: Path) -> tuple[list[tuple[str | None, bool]], bool]:
    """Return ``(before_hash, history_stored)`` per record and whether the tail is torn."""
    oplog = work / SIDECAR_DIR_NAME / OPLOG_DIR_NAME
    oplog.mkdir(parents=True, exist_ok=True)
    attempts = [(data, False)]
    if data and not data.endswith(b"\n"):
        attempts.append((data[: data.rfind(b"\n") + 1], True))
    failure: Exception | None = None
    for payload, torn in attempts:
        (oplog / "operations.jsonl").write_bytes(payload)
        journal = OperationJournal(
            work, retention_days=DEFAULT_HISTORY_RETENTION_DAYS, history_mode="full"
        )
        try:
            records = journal.read_records(allow_migration=False)
        except OperationLogError as exc:
            failure = failure or exc
            continue
        return [(record.before_hash, record.history_stored) for record in records], torn
    raise BackupError("backup.error.journal_invalid", detail=str(failure)) from failure


def _check_sidecar(files: Mapping[str, Callable[[], bytes]], work: Path) -> tuple[int, bool]:
    """Load the configuration, identities and journal; return missing history and torn tail.

    ``files`` maps memory-relative sidecar paths to readers of their bytes.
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
            except ValueError as exc:
                raise BackupError("backup.error.identities_invalid", detail=str(exc)) from exc
    journal = files[_JOURNAL_PATH]() if _JOURNAL_PATH in files else b""
    records, torn = _journal_records(journal, work)
    wanted = {before for before, stored in records if stored and before is not None}
    missing = sum(1 for digest in wanted if f"{_HISTORY_PREFIX}{digest}" not in files)
    return missing, torn


def _relative_folder(sources: VaultSources, folder: Path) -> tuple[str, str] | None:
    """Describe a folder by role and relative path, so an import can name it again."""
    for role, root in ((MEMORY_ROLE, sources.memory_base), (DOCS_ROLE, sources.vault_root)):
        if folder != root and folder.is_relative_to(root):
            return role, folder.relative_to(root).as_posix()
    return None


def _zip_info(entry: ArchiveEntry) -> zipfile.ZipInfo:
    moment = time.localtime(max(entry.mtime_ns, 0) / 1e9)
    date_time = (
        moment.tm_year,
        moment.tm_mon,
        moment.tm_mday,
        moment.tm_hour,
        moment.tm_min,
        moment.tm_sec,
    )
    if not _ZIP_EPOCH[0] <= moment.tm_year <= _ZIP_MAX_YEAR:
        date_time = _ZIP_EPOCH
    info = zipfile.ZipInfo(entry.name, date_time=date_time)
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    return info


def write_archive(snapshot: Snapshot, target: Path, *, include_history: bool) -> Manifest:
    """Write the snapshot as a ZIP at ``target`` and prove it restorable before returning."""
    staged = [
        item
        for key, item in sorted(snapshot.files.items())
        if include_history or not key[1].startswith(_HISTORY_PREFIX)
    ]
    entries = tuple(item.entry for item in staged)
    _validate_inventory(entries)
    view = {
        item.entry.path: item.staged.read_bytes
        for item in staged
        if item.entry.role == MEMORY_ROLE and item.entry.path.startswith(SIDECAR_DIR_NAME)
    }
    with tempfile.TemporaryDirectory(prefix=_STAGING_PREFIX) as work:
        missing, torn = _check_sidecar(view, Path(work).resolve())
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
    )
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for item in staged:
            data = item.staged.read_bytes()
            # A file compressing past the ceiling is stored, so import accepts it.
            compression = zipfile.ZIP_DEFLATED
            if len(data) >= RATIO_CHECK_MIN_BYTES and len(data) > (
                len(zlib.compress(data)) * MAX_COMPRESSION_RATIO // 2
            ):
                compression = zipfile.ZIP_STORED
            archive.writestr(_zip_info(item.entry), data, compress_type=compression)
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
    ):
        raise BackupError("backup.error.invalid_manifest", detail="files")
    return ArchiveEntry(role, path, size, digest, mtime_ns)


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
            datacron=str(payload.get("datacron_version")),
        )
    rows, layout = payload.get("files"), payload.get("layout")
    folders, runbooks = payload.get("write_folders"), payload.get("runbook_vault")
    missing = payload.get("missing_history")
    if not (
        isinstance(rows, list)
        and layout in {"single", "dual"}
        and isinstance(folders, list)
        and type(missing) is int
    ):
        raise BackupError("backup.error.invalid_manifest", detail="layout")
    return Manifest(
        format_version=version,
        datacron_version=str(payload.get("datacron_version")),
        created=str(payload.get("created")),
        set_id=str(payload.get("set_id")),
        layout=str(layout),
        history_included=payload.get("history_included") is True,
        pending_operation=payload.get("pending_operation") is True,
        journal_torn_tail=payload.get("journal_torn_tail") is True,
        missing_history=missing,
        write_folders=tuple(_folder(folder) for folder in folders),
        runbook_vault=None if runbooks is None else _folder(runbooks),
        files=tuple(_entry(row) for row in rows),
    )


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
    if header.file_size > MAX_MANIFEST_BYTES:
        raise BackupError("backup.error.too_large", detail=MANIFEST_NAME)
    manifest = _parse_manifest(archive.read(header))
    _validate_inventory(manifest.files)
    expected = {entry.name: entry for entry in manifest.files}
    differing = sorted(set(members) ^ set(expected))
    if differing:
        raise BackupError("backup.error.entries_differ", names=ascii(differing[:_MAX_LISTED])[1:-1])
    total = 0
    for name, info in members.items():
        entry = expected[name]
        mode = info.external_attr >> 16
        if info.is_dir() or stat.S_ISLNK(mode) or info.flag_bits & _ZIP_ENCRYPTED_FLAG:
            raise BackupError("backup.error.unsafe_name", path=ascii(name)[1:-1])
        if info.file_size != entry.size:
            raise BackupError("backup.error.content_differs", path=name)
        total += entry.size
        if total > MAX_TOTAL_BYTES or (
            entry.size >= RATIO_CHECK_MIN_BYTES
            and entry.size > max(info.compress_size, 1) * MAX_COMPRESSION_RATIO
        ):
            raise BackupError("backup.error.too_large", detail=name)
    return manifest


def _is_checked_sidecar(entry: ArchiveEntry) -> bool:
    return entry.role == MEMORY_ROLE and entry.path.startswith(f"{SIDECAR_DIR_NAME}/")


def _copy_member(archive: zipfile.ZipFile, entry: ArchiveEntry, target: Path | None) -> bytes:
    """Stream one member, verifying size and hash, into ``target`` when given.

    Return the bytes of a sidecar file that is checked afterwards, else nothing.
    """
    digest = hashlib.sha256()
    size = 0
    kept = bytearray()
    is_blob = entry.path.startswith(_HISTORY_PREFIX)
    keep = _is_checked_sidecar(entry) and not is_blob
    with archive.open(entry.name) as source:
        stream = None if target is None else target.open("xb")
        try:
            while chunk := source.read(_CHUNK_BYTES):
                size += len(chunk)
                if size > entry.size:
                    break
                digest.update(chunk)
                if keep:
                    kept.extend(chunk)
                if stream is not None:
                    stream.write(chunk)
        finally:
            if stream is not None:
                stream.close()
    if size != entry.size or digest.hexdigest() != entry.sha256:
        raise BackupError("backup.error.content_differs", path=entry.name)
    if is_blob and entry.path != f"{_HISTORY_PREFIX}{entry.sha256}":
        raise BackupError("backup.error.content_differs", path=entry.name)
    return bytes(kept)


@contextmanager
def _opened(path: Path) -> Iterator[zipfile.ZipFile]:
    """Open an archive, turning every way a damaged ZIP fails into one refusal."""
    try:
        with zipfile.ZipFile(path) as archive:
            yield archive
    except FileNotFoundError as exc:
        raise BackupError("backup.error.archive_missing", path=str(path)) from exc
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as exc:
        raise BackupError("backup.error.corrupt", path=str(path), detail=str(exc)) from exc


def _reader(content: bytes) -> Callable[[], bytes]:
    return lambda: content


def _verify_members(
    archive: zipfile.ZipFile,
    manifest: Manifest,
    target_of: Callable[[ArchiveEntry], Path | None],
) -> None:
    sidecar: dict[str, Callable[[], bytes]] = {}
    for entry in manifest.files:
        content = _copy_member(archive, entry, target_of(entry))
        if _is_checked_sidecar(entry):
            sidecar[entry.path] = _reader(content)
    with tempfile.TemporaryDirectory(prefix=_STAGING_PREFIX) as work:
        _check_sidecar(sidecar, Path(work).resolve())


def verify_archive(path: Path) -> Manifest:
    """Prove every file, name, hash, and the journal, configuration and identities."""
    with _opened(path) as archive:
        manifest = _read_members(archive)
        _verify_members(archive, manifest, lambda _entry: None)
    return manifest


def read_manifest(path: Path) -> Manifest:
    """Return the checked manifest of an archive without reading its files."""
    with _opened(path) as archive:
        return _read_members(archive)


def extract_archive(path: Path, roots: Mapping[str, Path]) -> Manifest:
    """Verify and write every file under the folder of its role, restoring its mtime.

    ``roots`` are empty folders the caller created: every file is opened exclusively.
    """

    def target_of(entry: ArchiveEntry) -> Path:
        target = roots[entry.role].joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    with _opened(path) as archive:
        manifest = _read_members(archive)
        _verify_members(archive, manifest, target_of)
    for entry in manifest.files:
        target = roots[entry.role].joinpath(*entry.path.split("/"))
        os.utime(target, ns=(entry.mtime_ns, entry.mtime_ns))
    return manifest


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def publish_file(local: Path, target: Path) -> int:
    """Copy a verified archive to ``target`` through a temporary name; return its size.

    The temporary name does not end in ``.zip``, so an interrupted copy is never
    mistaken for a backup, and an existing file is never replaced.
    """
    if os.path.lexists(target):
        raise BackupError("backup.error.output_exists", path=str(target))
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
