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
"""Durable JSONL operation evidence and content-addressed note history."""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO, Final, TypeAlias

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    DEFAULT_OPERATION_HISTORY_PURGE_MIN_INTERVAL_SECONDS,
    HISTORY_DIR_NAME,
    OPLOG_DIR_NAME,
    OPLOG_PENDING_DIR_NAME,
    SIDECAR_DIR_NAME,
)
from datacron.core.durability import (
    RecoveryRequiredError,
    UnexpectedRecoveryEntryError,
    atomic_durable_write,
    durable_flush_directory,
    is_os_metadata_file,
    read_bytes_with_windows_retry,
    unlink_with_windows_retry,
    with_windows_retry,
)
from datacron.core.hashing import sha256_bytes
from datacron.core.logger import get_logger
from datacron.core.paths import PathConfinementError, openable_path, strict_json_loads
from datacron.core.paths import is_link_stat as _is_link

JsonScalar: TypeAlias = str | int | float | bool | None

_HASH_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_OPERATIONS_FILENAME: Final[str] = "operations.jsonl"
_FORMAT_VERSION: Final[int] = 2
_MAX_PENDING_RECORD_BYTES: Final[int] = 64 * 1024
_CLEANUP_DIR_NAME: Final[str] = "cleanup"
# Excludes the dot-prefixed temporaries of the atomic writer.
_MARK_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_REVERSE_READ_CHUNK_BYTES: Final[int] = 64 * 1024
"""Bytes read per step when the journal is scanned backwards.

One step holds well over a hundred records, so the common baseline lookup,
whose match is within the last few writes, reads the journal once.
"""
_UNEXPECTED_PENDING_PROBLEM: Final[str] = "unexpected entry in the pending operation directory"
_INVALID_PENDING_PROBLEM: Final[str] = "invalid pending operation manifest"
_TORN_TAIL_BACKUP_INFIX: Final[str] = ".torn-"
"""Joins the journal name to the timestamp of a torn fragment saved beside it."""
_TORN_TAIL_BACKUP_STAMP: Final[str] = "%Y%m%dT%H%M%S%fZ"
_PENDING_TEMP_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\..+\.json\.[0-9a-f]{32}\.tmp$")
_CLOSED_REQUEST_KEY_PARAMETER: Final[str] = "original_request_key_hash"
"""Request key of a write an ``adopt-disk`` repair closed."""
_REQUEST_KEY_PARAMETERS: Final[tuple[str, ...]] = (
    "request_key_hash",
    _CLOSED_REQUEST_KEY_PARAMETER,
)
# Both names end alike, so one marker and one pattern index them in the same pass.
_REQUEST_KEY_MARKER: Final[bytes] = b'request_key_hash"'
_REQUEST_KEY_PATTERN: Final[re.Pattern[bytes]] = re.compile(b'request_key_hash":"([0-9a-f]{64})"')
_REQUEST_KEY_PREFIX_CHARS: Final[int] = 16
"""Hex characters of a request key kept in the in-memory prefilter.

Sixty-four bits, which makes a collision between two of a vault's request keys a
practical impossibility, and costs one integer per keyed record rather than a
113-byte string.
"""
_RECORD_KEYS_V2: Final[frozenset[str]] = frozenset(
    {
        "actor",
        "after_hash",
        "before_hash",
        "format_version",
        "history_stored",
        "note_id",
        "op",
        "operation_id",
        "parameters",
        "prev_hash",
        "rel_path",
        "timestamp",
        "tool",
    }
)
_RECORD_KEYS_V1: Final[frozenset[str]] = _RECORD_KEYS_V2 - {
    "format_version",
    "prev_hash",
}
_LOGGER = get_logger(__name__)


class OperationLogError(RuntimeError):
    """Raised when durable audit or history state is invalid."""


class HistoryUnavailableError(OperationLogError):
    """Raised when requested exact history bytes are absent or redacted."""


class _StrictJsonError(ValueError):
    """Raised when JSON uses an ambiguous or non-standard construct."""


def _write_all(stream: BinaryIO, payload: bytes) -> None:
    """Write every byte of ``payload``, because a raw stream may take only some."""
    remaining = memoryview(payload)
    while remaining:
        written = stream.write(remaining)
        if not written:
            raise OSError("the operation log accepted no bytes")
        remaining = remaining[written:]


def _truncate_to_committed_length(stream: BinaryIO, committed_size: int) -> None:
    """Cut the journal back to its last complete record, on the raw descriptor.

    A partial write leaves the journal ending mid-line, and every append and every
    read refuse a tail that does not end at a JSONL boundary until the next
    recovery cuts it off (:meth:`OperationJournal.repair_torn_tail`). Until then
    the vault refuses writes, so the rollback is not allowed to fail quietly. When
    the cut itself cannot be made, the caller learns the journal is torn, by name,
    instead of discovering it at the next write.

    A cut that lands but cannot be flushed is a different thing and is not
    reported as torn. The file already holds the last complete record; only the
    proof that it reached the platter is missing, and the append's own error is
    about to be raised anyway.
    """
    try:
        os.ftruncate(stream.fileno(), committed_size)
    except OSError as exc:
        raise OperationLogError(
            "the operation log is torn: an append failed and could not be rolled "
            f"back to its last complete record at {committed_size} bytes"
        ) from exc
    try:
        os.fsync(stream.fileno())
    except OSError as exc:
        _LOGGER.warning("Rolled back a failed operation-log append without a flush: %s", exc)


def _request_key_prefix(key_hash: str) -> int:
    """Return the fixed-width integer this module indexes one request key by."""
    return int(key_hash[:_REQUEST_KEY_PREFIX_CHARS], 16)


def _is_reparse_point(entry: os.DirEntry[str]) -> bool:
    """Report a Windows link reparse point from the entry the directory scan returned.

    A junction is not a symlink to :func:`os.DirEntry.is_symlink`, and the scan
    already carries the attributes, so this costs no extra syscall. Cloud
    placeholders (OneDrive Files-On-Demand) carry their own reparse tag and are
    not links.
    """
    try:
        entry_stat = entry.stat(follow_symlinks=False)
    except OSError:
        return False
    return _is_link(entry_stat)


def _assert_unlinked_operation_path(
    path: Path,
    *,
    anchor: Path,
    allow_missing: bool,
) -> Path:
    expanded = path.expanduser()
    expanded_anchor = anchor.expanduser()
    if not expanded.is_absolute() or not expanded_anchor.is_absolute():
        raise OperationLogError("operation journal paths must be absolute")
    absolute = Path(os.path.abspath(os.fspath(expanded)))
    absolute_anchor = Path(os.path.abspath(os.fspath(expanded_anchor)))
    try:
        relative = absolute.relative_to(absolute_anchor)
    except ValueError as exc:
        raise OperationLogError(f"operation journal path escapes vault root: {absolute}") from exc
    current = absolute_anchor
    components = [current]
    for part in relative.parts:
        current /= part
        components.append(current)
    for component in components:
        try:
            component_stat = os.lstat(component)
        except FileNotFoundError:
            if allow_missing:
                break
            raise
        if _is_link(component_stat):
            raise OperationLogError(
                f"linked or reparse operation journal path is forbidden: {component}"
            )
    return absolute


@dataclass(frozen=True)
class OperationContext:
    """Non-content audit metadata supplied by one mutation tool."""

    op: str
    tool: str
    actor: str
    parameters: dict[str, JsonScalar]


@dataclass(frozen=True)
class OperationRecord:
    """One final, committed operation-log line."""

    operation_id: str
    timestamp: str
    op: str
    tool: str
    note_id: str | None
    rel_path: str
    before_hash: str | None
    after_hash: str
    actor: str
    parameters: dict[str, JsonScalar]
    history_stored: bool
    prev_hash: str | None = None
    format_version: int = _FORMAT_VERSION

    def to_dict(self) -> dict[str, object]:
        return {
            "operation_id": self.operation_id,
            "timestamp": self.timestamp,
            "op": self.op,
            "tool": self.tool,
            "note_id": self.note_id,
            "rel_path": self.rel_path,
            "before_hash": self.before_hash,
            "after_hash": self.after_hash,
            "actor": self.actor,
            "parameters": self.parameters,
            "history_stored": self.history_stored,
            "prev_hash": self.prev_hash,
            "format_version": self.format_version,
        }

    @classmethod
    def from_dict(cls, payload: object) -> OperationRecord:
        if not isinstance(payload, dict):
            raise OperationLogError("operation record must be a JSON object")
        _require_exact_record_keys(payload)
        required_strings = (
            "operation_id",
            "timestamp",
            "op",
            "tool",
            "rel_path",
            "after_hash",
            "actor",
        )
        for key in required_strings:
            if not isinstance(payload.get(key), str) or not str(payload[key]).strip():
                raise OperationLogError(f"operation record field {key!r} must be a string")
        before_hash = payload.get("before_hash")
        note_id = payload.get("note_id")
        parameters = payload.get("parameters")
        history_stored = payload.get("history_stored")
        prev_hash = payload.get("prev_hash")
        format_version = payload.get("format_version", 1)
        if before_hash is not None and not isinstance(before_hash, str):
            raise OperationLogError("before_hash must be a string or null")
        if note_id is not None and not isinstance(note_id, str):
            raise OperationLogError("note_id must be a string or null")
        if not isinstance(parameters, dict):
            raise OperationLogError("parameters must be a JSON object")
        if not isinstance(history_stored, bool):
            raise OperationLogError("history_stored must be a boolean")
        if prev_hash is not None and not isinstance(prev_hash, str):
            raise OperationLogError("prev_hash must be a string or null")
        if not isinstance(format_version, int) or isinstance(format_version, bool):
            raise OperationLogError("format_version must be an integer")
        cleaned_parameters: dict[str, JsonScalar] = {}
        for key, value in parameters.items():
            scalar = isinstance(value, (str, int, float, bool, type(None)))
            if not isinstance(key, str) or not scalar:
                raise OperationLogError("parameters must contain scalar JSON values")
            if isinstance(value, float) and not math.isfinite(value):
                raise OperationLogError("parameters must contain only finite JSON numbers")
            cleaned_parameters[key] = value
        record = cls(
            operation_id=str(payload["operation_id"]),
            timestamp=str(payload["timestamp"]),
            op=str(payload["op"]),
            tool=str(payload["tool"]),
            note_id=note_id,
            rel_path=str(payload["rel_path"]),
            before_hash=before_hash,
            after_hash=str(payload["after_hash"]),
            actor=str(payload["actor"]),
            parameters=cleaned_parameters,
            history_stored=history_stored,
            prev_hash=prev_hash,
            format_version=format_version,
        )
        record.validate()
        return record

    def validate(self) -> None:
        for key, value in self.parameters.items():
            scalar = isinstance(value, (str, int, float, bool, type(None)))
            if not isinstance(key, str) or not scalar:
                raise OperationLogError("parameters must contain scalar JSON values")
            if isinstance(value, float) and not math.isfinite(value):
                raise OperationLogError("parameters must contain only finite JSON numbers")
        if self.before_hash is not None and not _HASH_PATTERN.fullmatch(self.before_hash):
            raise OperationLogError("before_hash is not a lowercase SHA-256")
        if not _HASH_PATTERN.fullmatch(self.after_hash):
            raise OperationLogError("after_hash is not a lowercase SHA-256")
        if self.prev_hash is not None and not _HASH_PATTERN.fullmatch(self.prev_hash):
            raise OperationLogError("prev_hash is not a lowercase SHA-256")
        if self.format_version not in {1, _FORMAT_VERSION}:
            raise OperationLogError(f"unsupported operation log format: {self.format_version}")
        if self.format_version == 1 and self.prev_hash is not None:
            raise OperationLogError("legacy operation records cannot contain prev_hash")
        try:
            parsed = datetime.fromisoformat(self.timestamp)
        except ValueError as exc:
            raise OperationLogError("timestamp must be ISO-8601") from exc
        if parsed.tzinfo is None:
            raise OperationLogError("timestamp must include a timezone")


class OperationJournal:
    """Manage final audit records, pending manifests, and exact history blobs."""

    def __init__(
        self,
        vault_root: Path,
        *,
        retention_days: int,
        history_mode: str,
        purge_min_interval_seconds: float = DEFAULT_OPERATION_HISTORY_PURGE_MIN_INTERVAL_SECONDS,
    ) -> None:
        self._vault_root = vault_root.expanduser().resolve()
        self._sidecar = self._vault_root / SIDECAR_DIR_NAME
        self._oplog_dir = self._sidecar / OPLOG_DIR_NAME
        self._pending_dir = self._oplog_dir / OPLOG_PENDING_DIR_NAME
        self._operations_path = self._oplog_dir / _OPERATIONS_FILENAME
        self._history_dir = self._sidecar / HISTORY_DIR_NAME
        self._retention_days = retention_days
        self._history_mode = history_mode
        self._purge_min_interval = timedelta(seconds=purge_min_interval_seconds)
        self._last_purge_at: datetime | None = None
        self._tail_record: OperationRecord | None = None
        self._tail_hash: str | None = None
        self._tail_loaded = False
        self._request_keys: set[int] | None = None
        self._request_keys_end = 0
        self._records_cache_key: tuple[int, int, int, int, bool] | None = None
        self._records_cache: tuple[tuple[OperationRecord, ...], bool] | None = None

    @property
    def history_enabled(self) -> bool:
        return self._history_mode == "full"

    def _guard_path(self, path: Path, *, allow_missing: bool = True) -> Path:
        return _assert_unlinked_operation_path(
            path,
            anchor=self._vault_root,
            allow_missing=allow_missing,
        )

    def _guard_history_root(self) -> Path:
        self._guard_path(self._sidecar)
        return self._guard_path(self._history_dir)

    def _guard_oplog_root(self) -> Path:
        self._guard_path(self._sidecar)
        return self._guard_path(self._oplog_dir)

    def _guard_pending_root(self) -> Path:
        self._guard_oplog_root()
        return self._guard_path(self._pending_dir)

    def _guard_operations_path(self) -> Path:
        self._guard_oplog_root()
        return self._guard_path(self._operations_path)

    def _purge_unretained_blobs(self, history_dir: Path, retained: set[str]) -> list[str]:
        """Delete the history blobs no retained record names.

        ``history_dir`` is already guarded, and :func:`os.scandir` cannot yield a
        child of any other directory, so the per-entry check is a name test and a
        link test rather than a fresh root-to-leaf walk. The old loop called
        ``_guard_history_target`` per entry, and a second time before each
        unlink, which was nine ``lstat`` calls apiece: on a vault holding a few
        thousand blobs inside the retention window that was tens of thousands of
        syscalls added to a committed write, every thirty seconds of sustained
        writing, whether or not the sweep deleted anything.

        A link or reparse point still raises rather than being skipped, which is
        what the per-entry guard did: it is evidence of tampering inside the
        journal's own directory, not a blob to step over.
        """
        removed: list[str] = []
        with os.scandir(history_dir) as scan:
            entries = sorted(scan, key=lambda entry: entry.name)
        for entry in entries:
            if entry.is_symlink() or _is_reparse_point(entry):
                raise OperationLogError(
                    f"linked or reparse operation journal path is forbidden: {entry.path}"
                )
            if not entry.is_file(follow_symlinks=False):
                continue
            if not _HASH_PATTERN.fullmatch(entry.name) or entry.name in retained:
                continue
            try:
                Path(entry.path).unlink()
            except OSError as exc:
                # One blob a sync client or a scanner still holds open must not
                # end the pass. A vault in a synced folder meets this routinely,
                # and abandoning the sweep at the first locked file left every
                # later blob to accumulate behind it, sweep after sweep.
                _LOGGER.warning("Could not delete expired history blob %s: %s", entry.name, exc)
                continue
            removed.append(entry.name)
        return removed

    def _guard_history_target(self, path: Path) -> Path:
        history_dir = self._guard_history_root()
        target = self._guard_path(path)
        if target.parent != history_dir:
            raise OperationLogError("history target escapes the history directory")
        return target

    def _guard_pending_target(self, path: Path) -> Path:
        pending_dir = self._guard_pending_root()
        target = self._guard_path(path)
        if target.parent != pending_dir:
            raise OperationLogError("pending target escapes the pending directory")
        return target

    def next_timestamp(self, now: datetime | None = None) -> str:
        """Return a timestamp past the journal tail as it is on disk now.

        The tail used to come from a per-process cache. With two servers on one
        vault and the clock stepped back (NTP, resume from hibernate), the cache
        missed the other process's newer record, so the timestamp fell behind it
        and ``append_record``, which does re-read the tail, refused the record
        after the note had already been replaced. The caller holds the journal
        lock, so the tail read here is the one the append will see.
        """
        candidate = (now or datetime.now(tz=UTC)).astimezone(UTC)
        self._load_tail_state()
        if self._tail_record is not None:
            previous = datetime.fromisoformat(self._tail_record.timestamp).astimezone(UTC)
            if candidate <= previous:
                candidate = previous + timedelta(microseconds=1)
        return candidate.isoformat(timespec="microseconds")

    def store_history(self, data: bytes) -> str:
        content_hash = sha256_bytes(data)
        if not self.history_enabled:
            return content_hash
        history_dir = self._guard_history_root()
        history_dir.mkdir(parents=True, exist_ok=True)
        history_dir = self._guard_history_root()
        path = self._guard_history_target(history_dir / content_hash)
        if path.exists():
            path = self._guard_history_target(path)
            existing = read_bytes_with_windows_retry(path)
            if sha256_bytes(existing) != content_hash or existing != data:
                raise OperationLogError(f"history blob is corrupt: {content_hash}")
            return content_hash
        _atomic_write(path, data)
        return content_hash

    def read_history(self, content_hash: str) -> bytes:
        if not _HASH_PATTERN.fullmatch(content_hash):
            raise ValueError("to_hash must be a lowercase SHA-256")
        if not self.history_enabled:
            raise HistoryUnavailableError("history content is redacted by vault policy")
        path = self._guard_history_target(self._history_dir / content_hash)
        if not path.is_file():
            raise HistoryUnavailableError(f"history version not found: {content_hash}")
        path = self._guard_history_target(path)
        data = read_bytes_with_windows_retry(path)
        if sha256_bytes(data) != content_hash:
            raise OperationLogError(f"history blob hash mismatch: {content_hash}")
        return data

    def has_history(self, content_hash: str | None) -> bool:
        """Report whether the exact prior bytes named by ``content_hash`` are on disk.

        This answers a listing, so it checks presence and does not read or rehash the
        blob: a history page returns up to ``max_result_count`` records, and verifying
        each one would read that many whole note versions to render a page of
        metadata. :meth:`read_history` still verifies the bytes it returns, so a revert
        of a corrupt blob fails there rather than being silently accepted.
        """
        if content_hash is None or not _HASH_PATTERN.fullmatch(content_hash):
            return False
        if not self.history_enabled:
            return False
        return self._guard_history_target(self._history_dir / content_hash).is_file()

    def write_pending(self, record: OperationRecord) -> None:
        record.validate()
        payload = _record_line(record)
        if len(payload) > _MAX_PENDING_RECORD_BYTES:
            raise OperationLogError(
                f"pending operation manifest exceeds {_MAX_PENDING_RECORD_BYTES} bytes"
            )
        pending_dir = self._guard_pending_root()
        pending_dir.mkdir(parents=True, exist_ok=True)
        self._guard_pending_root()
        target = self._guard_pending_target(self.pending_path(record.operation_id))
        _atomic_write(target, payload)

    def read_pending(self, path: Path) -> OperationRecord:
        record, _snapshot = self.read_pending_snapshot(path)
        return record

    def read_pending_snapshot(self, path: Path) -> tuple[OperationRecord, bytes]:
        """Read one bounded receipt and bind its bytes to its operation filename."""
        safe_path = self._guard_pending_target(path)

        def read_head() -> bytes:
            with safe_path.open("rb") as handle:
                return handle.read(_MAX_PENDING_RECORD_BYTES + 1)

        try:
            snapshot = with_windows_retry(read_head, path=safe_path, action="pending read")
        except OSError as exc:
            raise OperationLogError(f"invalid pending operation manifest: {safe_path}") from exc
        # Bytes that are not a manifest bound to their own filename are not
        # evidence recovery can act on. A sync client's conflict copy is the usual
        # one: it has the suffix and a real manifest's content under another name.
        # They block writes by name rather than abort the server.
        entry = (self.entry_label(safe_path),)
        if len(snapshot) > _MAX_PENDING_RECORD_BYTES:
            raise UnexpectedRecoveryEntryError(
                entry, f"pending operation manifest exceeds {_MAX_PENDING_RECORD_BYTES} bytes"
            )
        try:
            payload = _strict_json_loads(snapshot.decode("ascii", errors="strict"))
            record = OperationRecord.from_dict(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, _StrictJsonError) as exc:
            raise UnexpectedRecoveryEntryError(entry, _INVALID_PENDING_PROBLEM) from exc
        except OperationLogError as exc:
            raise UnexpectedRecoveryEntryError(entry, _INVALID_PENDING_PROBLEM) from exc
        expected_name = f"{record.operation_id}.json"
        if safe_path.name != expected_name:
            raise UnexpectedRecoveryEntryError(
                entry, f"pending operation filename does not match operation_id {expected_name!r}"
            )
        return record, snapshot

    def pending_paths(self) -> list[Path]:
        """Return every pending manifest, refusing an entry that is not one by name."""
        paths, unexpected = self.scan_pending()
        if unexpected:
            raise UnexpectedRecoveryEntryError(unexpected, _UNEXPECTED_PENDING_PROBLEM)
        return paths

    def scan_pending(self) -> tuple[list[Path], list[str]]:
        """Split the pending directory into manifests and entries recovery cannot use.

        Atomic-write temporaries and shell metadata are skipped. Anything else that
        is not a ``.json`` file is returned by its vault-relative path in the second
        list, for :meth:`pending_paths` to refuse and for inspection to report
        without stopping at the first one.
        """
        pending_dir = self._guard_pending_root()
        if not pending_dir.is_dir():
            return [], []
        paths: list[Path] = []
        unexpected: list[str] = []
        for candidate in sorted(pending_dir.iterdir()):
            path = self._guard_pending_target(candidate)
            if _PENDING_TEMP_PATTERN.fullmatch(path.name) and openable_path(path).is_file():
                continue
            if is_os_metadata_file(path):
                continue
            if path.suffix != ".json" or not path.is_file():
                unexpected.append(self.entry_label(path))
                continue
            paths.append(path)
        return paths, unexpected

    def entry_label(self, path: Path) -> str:
        """Name a sidecar entry by its vault-relative POSIX path, for an operator."""
        return Path(os.path.abspath(path)).relative_to(self._vault_root).as_posix()

    def pending_path(self, operation_id: str) -> Path:
        return self._guard_pending_target(self._pending_dir / f"{operation_id}.json")

    def restamped_past_tail(self, record: OperationRecord) -> OperationRecord:
        """Return ``record`` with a timestamp that does not precede the tail.

        A pending record keeps the timestamp it was prepared with, and recovery
        re-appends it. If the tail moved past that timestamp meanwhile, the append
        was refused on every later recovery and every write in the vault stayed
        blocked, with nothing for ``inspect`` or ``repair`` to act on. Moving the
        time forward keeps the journal ordered, which is what the check protects.
        """
        self._load_tail_state()
        if self._tail_record is None:
            return record
        recorded = datetime.fromisoformat(record.timestamp)
        if recorded >= datetime.fromisoformat(self._tail_record.timestamp):
            return record
        return replace(record, timestamp=self.next_timestamp())

    def append_record(self, record: OperationRecord) -> bool:
        """Durably append one chained record; return ``False`` if the tail already is it.

        This is the hot path of every mutating tool, so it touches the journal tail
        only: the previous hash comes from the tail loaded by ``_load_tail_state`` and
        the line is appended in place. Full chain verification is the readers' job
        (``read_records``, ``latest_record_for_path`` and recovery), never the append's.
        """
        record.validate()
        self._load_tail_state()
        tail_record = self._tail_record
        if tail_record is not None and tail_record.operation_id == record.operation_id:
            return False
        if tail_record is not None:
            _assert_timestamp_advances(record.timestamp, tail_record.timestamp)
        chained = replace(
            record,
            prev_hash=self._tail_hash,
            format_version=_FORMAT_VERSION,
        )
        chained.validate()
        line = _record_line(chained)
        oplog_dir = self._guard_oplog_root()
        oplog_dir.mkdir(parents=True, exist_ok=True)
        oplog_dir = self._guard_oplog_root()
        operations_path = self._guard_operations_path()
        created = not operations_path.exists()
        try:
            # Unbuffered, so the bytes that reached the disk are the bytes this
            # wrote. Through a BufferedWriter the first real write happened inside
            # flush(), and the rollback below could not undo it: truncate() on a
            # buffered stream flushes first, so it re-attempted the write that had
            # just failed, raised again, and was swallowed. The journal was then
            # left ending mid-line, which every later append, every recovery scan
            # and every read refuse, with no repair path.
            # Only the opening is retried: another program may hold the journal for
            # a moment, and the write below has its own rollback.
            with with_windows_retry(
                lambda: operations_path.open("ab", buffering=0),
                path=operations_path,
                action="journal append open",
            ) as stream:
                previous_size = stream.seek(0, os.SEEK_END)
                try:
                    _write_all(stream, line)
                    os.fsync(stream.fileno())
                except OSError:
                    # Never leave a torn record behind: a tail that does not end at
                    # a JSONL boundary would refuse every later append until
                    # repaired.
                    _truncate_to_committed_length(stream, previous_size)
                    raise
        except OSError as exc:
            self._tail_loaded = False
            self._records_cache_key = None
            self._records_cache = None
            raise OperationLogError("failed to append the operation log") from exc
        except OperationLogError:
            self._tail_loaded = False
            self._records_cache_key = None
            self._records_cache = None
            raise
        if created:
            _durable_flush_directory(oplog_dir)
        self._tail_record = chained
        self._tail_hash = sha256_bytes(line)
        self._tail_loaded = True
        self._records_cache_key = None
        self._records_cache = None
        return True

    def repair_torn_tail(self) -> Path | None:
        """Cut a torn final fragment off the journal, keeping a copy beside it.

        A kill or a power loss between the first byte of an append and its newline
        leaves the journal ending mid-line. Every later read and append refuses
        such a tail, so the vault stayed unwritable, with nothing to repair it. The
        caller holds the oplog lock, so no cooperating writer is appending while
        this looks at the tail.

        Only a fragment that does not parse as JSON is cut, back to the last
        newline. A final line that parses is a complete record that lost its
        newline, not debris: cutting it would delete committed evidence, so it is
        left in place and reported. The cut bytes are saved next to the log first,
        and the path of that copy is returned; ``None`` means nothing was cut.
        """
        operations_path = self._guard_operations_path()
        if not operations_path.is_file():
            return None
        try:
            with operations_path.open("r+b", buffering=0) as stream:
                end = stream.seek(0, os.SEEK_END)
                if end == 0:
                    return None
                stream.seek(end - 1)
                if stream.read(1) == b"\n":
                    return None
                cut = _last_line_end(stream, end)
                stream.seek(cut)
                fragment = stream.read(end - cut)
                if len(fragment) != end - cut:
                    raise OperationLogError(
                        "operation log changed size while it was being repaired"
                    )
                if _parses_as_json(fragment):
                    _LOGGER.error(
                        "The operation log ends with a complete record that has no trailing "
                        "newline at byte offset %d; it was left in place for an operator",
                        cut,
                    )
                    return None
                backup = self._torn_tail_backup_path(operations_path)
                _atomic_write(backup, fragment)
                os.ftruncate(stream.fileno(), cut)
                os.fsync(stream.fileno())
        except OSError as exc:
            raise OperationLogError("failed to repair the torn operation log tail") from exc
        self._tail_loaded = False
        self._records_cache_key = None
        self._records_cache = None
        _LOGGER.warning(
            "Cut a torn %d-byte fragment off the end of the operation log at byte offset %d; "
            "the fragment was saved to %s",
            len(fragment),
            cut,
            backup,
        )
        return backup

    def _torn_tail_backup_path(self, operations_path: Path) -> Path:
        stamp = datetime.now(tz=UTC).strftime(_TORN_TAIL_BACKUP_STAMP)
        name = f"{operations_path.name}{_TORN_TAIL_BACKUP_INFIX}{stamp}"
        target = self._guard_path(operations_path.with_name(name))
        if target.parent != self._guard_oplog_root():
            raise OperationLogError("torn fragment copy escapes the operation log directory")
        return target

    def remove_pending(self, operation_id: str, *, retry: bool = True) -> None:
        path = self.pending_path(operation_id)
        if not path.exists():
            return
        path = self._guard_pending_target(path)
        if retry:
            unlink_with_windows_retry(path)
        else:
            path.unlink()
        _durable_flush_directory(self._guard_pending_root())

    def mark_committed_debris(self, operation_id: str) -> None:
        """Note that a committed operation's pending receipt could not be deleted.

        Without the mark, a later external edit of the note would turn the
        leftover into a blocked recovery, although nothing is left to recover.
        No mark is worth failing a committed write: a linked or unwritable marker
        folder is logged and the receipt is treated as unmarked.
        """
        try:
            marker = self._cleanup_marker(operation_id)
            marker.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(marker, b"")
        except (OSError, OperationLogError) as exc:
            _LOGGER.warning("Could not mark leftover pending receipt %s: %s", operation_id, exc)

    def is_committed_debris(self, operation_id: str) -> bool:
        """Return whether this pending receipt was marked as awaiting deletion only."""
        try:
            return self._cleanup_marker(operation_id).is_file()
        except (OSError, OperationLogError) as exc:
            _LOGGER.warning("Could not read cleanup marker %s: %s", operation_id, exc)
            return False

    def forget_committed_debris(self, operation_id: str) -> None:
        """Drop the mark once the receipt is gone, in one attempt.

        This runs under the writer lock on every write, so a mark another program
        holds, or an entry that is not one of our marks, is left for a later sweep
        without waiting.
        """
        try:
            marker = self._cleanup_marker(operation_id)
            if marker.is_file():
                marker.unlink(missing_ok=True)
        except (OSError, OperationLogError) as exc:
            _LOGGER.debug("Cleanup marker left in place %s: %s", operation_id, exc)

    def committed_marks(self) -> tuple[str, ...]:
        """Return the operation and batch ids currently marked as debris."""
        try:
            self._guard_oplog_root()
            folder = self._guard_path(self._oplog_dir / _CLEANUP_DIR_NAME)
            if not folder.is_dir():
                return ()
            names = sorted(entry.name for entry in folder.iterdir())
        except (OSError, OperationLogError) as exc:
            _LOGGER.warning("Could not list cleanup markers: %s", exc)
            return ()
        return tuple(name for name in names if _MARK_NAME_PATTERN.fullmatch(name))

    def sweep_committed_marks(self, live_batch_ids: frozenset[str]) -> None:
        """Drop the marks whose receipt is gone, removed by hand or by a recovery."""
        for name in self.committed_marks():
            if name not in live_batch_ids and not self.pending_path(name).exists():
                self.forget_committed_debris(name)

    def _cleanup_marker(self, operation_id: str) -> Path:
        self._guard_oplog_root()
        return self._guard_path(self._oplog_dir / _CLEANUP_DIR_NAME / operation_id)

    def read_records_with_status(
        self,
        *,
        allow_migration: bool = True,
    ) -> tuple[list[OperationRecord], bool]:
        """Return ``(records, chain_verified)``; v1 unchained logs yield ``False``."""
        operations_path = self._guard_operations_path()
        if not operations_path.is_file():
            self._records_cache_key = None
            self._records_cache = None
            return [], True
        stat_result = operations_path.stat()
        cache_key = (
            stat_result.st_mtime_ns,
            stat_result.st_ctime_ns,
            stat_result.st_size,
            stat_result.st_ino,
            allow_migration,
        )
        if self._records_cache_key == cache_key and self._records_cache is not None:
            cached_records, cached_verified = self._records_cache
            return list(cached_records), cached_verified
        if not allow_migration:
            data = operations_path.read_bytes()
            first_line = _first_nonempty_ascii_line(data)
            if first_line is None:
                return [], True
            try:
                first_payload = _strict_json_loads(first_line)
            except (json.JSONDecodeError, _StrictJsonError) as exc:
                raise OperationLogError("invalid JSONL at line 1") from exc
            first_record = OperationRecord.from_dict(first_payload)
            if first_record.format_version == 1:
                records = _parse_records(data, verify_chain=False)
                if any(record.format_version != 1 for record in records):
                    raise OperationLogError(
                        "operation log contains mixed legacy and chained records"
                    )
                self._records_cache_key = cache_key
                self._records_cache = (tuple(records), False)
                return records, False
            if first_record.format_version == _FORMAT_VERSION:
                records = _parse_records(data, verify_chain=True)
                self._records_cache_key = cache_key
                self._records_cache = (tuple(records), True)
                return records, True
            raise OperationLogError(
                f"operation record schema requires format_version {_FORMAT_VERSION}"
            )
        self._ensure_tail_state()
        operations_path = self._guard_operations_path()
        final_stat = operations_path.stat()
        final_key = (
            final_stat.st_mtime_ns,
            final_stat.st_ctime_ns,
            final_stat.st_size,
            final_stat.st_ino,
            allow_migration,
        )
        records = _parse_records(operations_path.read_bytes(), verify_chain=True)
        self._records_cache_key = final_key
        self._records_cache = (tuple(records), True)
        return records, True

    def read_records(self, *, allow_migration: bool = True) -> list[OperationRecord]:
        records, _chain_verified = self.read_records_with_status(allow_migration=allow_migration)
        return records

    def latest_record_for_path(self, rel_path: str) -> OperationRecord | None:
        """Return the latest committed record for one exact vault-relative path.

        The scan runs backwards and stops at the first record naming the path. That
        is the same record a forward parse kept as the last match, and it lets a
        note that was written recently be answered from the journal's tail instead
        of from its whole history. A path with no record at all is still answered
        only by reading back to the first line, because nothing short of that
        proves the absence.

        The records the scan reads are chain-verified against each other, the match
        is verified against the line before it, and the oldest line reached must
        declare itself the chain root, so a torn tail, a rewritten recent record
        and a journal cut off at the head all fail closed. Lines older than the
        match are not read: damage there no longer refuses the write, and is
        reported instead by ``read_records``, which is what ``audit_query`` reads
        through and what section 7 of ``docs/en/spec.md`` contractualises.
        """
        operations_path = self._guard_operations_path()
        if not operations_path.is_file():
            return None
        self._ensure_tail_state()
        operations_path = self._guard_operations_path()
        fold_case = filesystem_folds_case(self._vault_root)
        path_identity = _relative_path_identity(rel_path, fold_case=fold_case)
        match: OperationRecord | None = None
        for _offset, record in _iter_verified_records_reverse(operations_path):
            if match is not None:
                # Reaching the next record verified the match against the line it
                # chains to, which is the only reason to have read one line further.
                return match
            if _relative_path_identity(record.rel_path, fold_case=fold_case) == path_identity:
                match = record
        return match

    def latest_record_for_request_key(self, key_hash: str) -> OperationRecord | None:
        """Return the latest committed record for one write-request key.

        The scan runs backwards and stops at the first record carrying the key. The
        latest one is the only one that can describe the note: a request whose write
        was reverted and made again has more than one record, and the earlier ones
        name bytes that are no longer on disk.

        A key that the journal has never carried is answered without a scan, from
        an in-memory set of the keys it holds. That set is the common case: almost
        every keyed write is a first use, and proving absence by reading back to
        the first line made every one of them cost the whole journal, which is the
        cost that grows forever. Records read on the way are chain-verified exactly
        as :meth:`latest_record_for_path` describes.
        """
        operations_path = self._guard_operations_path()
        if not operations_path.is_file():
            return None
        self._ensure_tail_state()
        operations_path = self._guard_operations_path()
        if not self._request_key_may_exist(operations_path, key_hash):
            return None
        match: OperationRecord | None = None
        for _offset, record in _iter_verified_records_reverse(operations_path):
            if match is not None:
                return match
            if record.parameters.get("request_key_hash") == key_hash:
                match = record
        return match

    def request_closed_by_repair(self, key_hash: str) -> bool:
        """Report whether a repair closed the write that carried this request key."""
        operations_path = self._guard_operations_path()
        if not operations_path.is_file():
            return False
        self._ensure_tail_state()
        operations_path = self._guard_operations_path()
        if not self._request_key_may_exist(operations_path, key_hash):
            return False
        return any(
            record.parameters.get(_CLOSED_REQUEST_KEY_PARAMETER) == key_hash
            for _offset, record in _iter_verified_records_reverse(operations_path)
        )

    def _request_key_may_exist(self, operations_path: Path, key_hash: str) -> bool:
        """Report whether the journal may hold a record carrying this request key.

        The set behind this is a prefilter over what the journal already holds, and
        it is only ever trusted to say *no*. A key it does not know cannot be in the
        journal, so the write is a first use; a key it knows still goes through the
        exact backwards scan, because a prefix is not an identity and because the
        answer needed is the record, not a boolean.

        It is rebuilt from the journal, never persisted and never written to disk:
        a second durable structure alongside the journal is a second thing that can
        disagree with it. It advances by reading only the bytes appended since it
        was last brought up to date, from whichever process appended them, so a
        concurrent writer's records are picked up on the next lookup rather than
        missed. A journal that shrank or was rewritten shorter than the set covers
        is treated as a different file and the set is rebuilt from the first line.
        """
        try:
            size = operations_path.stat().st_size
        except OSError:
            # The index is an optimisation. If the size cannot be read the exact
            # scan below is still correct, so fail towards doing the work.
            return True
        if self._request_keys is None or size < self._request_keys_end:
            self._request_keys = set()
            self._request_keys_end = 0
        if size > self._request_keys_end:
            self._extend_request_key_index(operations_path, size)
        return _request_key_prefix(key_hash) in self._request_keys

    def _extend_request_key_index(self, operations_path: Path, size: int) -> None:
        known = self._request_keys
        if known is None:  # pragma: no cover - set by the only caller
            return
        with with_windows_retry(
            lambda: operations_path.open("rb"), path=operations_path, action="journal key open"
        ) as stream:
            stream.seek(self._request_keys_end)
            appended = stream.read(size - self._request_keys_end)
        # A reader can see the journal between the write and its newline, so the
        # last partial line is left for the next pass rather than parsed.
        consumed = appended.rfind(b"\n") + 1
        for line in appended[:consumed].splitlines():
            if _REQUEST_KEY_MARKER not in line:
                continue
            match = _REQUEST_KEY_PATTERN.search(line)
            if match is not None:
                known.add(_request_key_prefix(match.group(1).decode("ascii")))
                continue
            # The pattern follows the canonical rendering this module writes. A
            # line carrying the marker in any other shape is parsed rather than
            # skipped, because a key missed here reads as a first use and would
            # let a retry write a second time.
            payload = _strict_json_loads(line.decode("ascii", errors="strict"))
            parameters = OperationRecord.from_dict(payload).parameters
            for name in _REQUEST_KEY_PARAMETERS:
                record_key = parameters.get(name)
                if isinstance(record_key, str):
                    known.add(_request_key_prefix(record_key))
        self._request_keys_end += consumed

    def has_record(self, operation_id: str) -> bool:
        # Recovery queries are outside the append hot path, so a full verified scan
        # preserves idempotence without maintaining a second durable index.
        return any(record.operation_id == operation_id for record in self.read_records())

    def _ensure_tail_state(self) -> None:
        if not self._tail_loaded:
            self._load_tail_state()

    def _load_tail_state(self) -> None:
        tail = _read_tail_records(self._guard_operations_path())
        if not tail:
            self._tail_record = None
            self._tail_hash = None
            self._tail_loaded = True
            return
        tail_record, _tail_line = tail[-1]
        if tail_record.format_version == 1:
            self._migrate_legacy_log()
            return
        if any(record.format_version != _FORMAT_VERSION for record, _line in tail):
            raise OperationLogError("operation log tail mixes legacy and chained records")
        # Chain over the canonical rendering, as every reader does and as section 7 of
        # the specification defines. Hashing the bytes as they sit on the line instead
        # would let a hand-repaired journal break the chain permanently: the next
        # append would record a prev_hash no reader ever recomputes.
        expected_prev_hash = (
            sha256_bytes(_record_line(tail[-2][0])) if len(tail) == _TAIL_RECORDS_COUNT else None
        )
        if tail_record.prev_hash != expected_prev_hash:
            raise OperationLogError("operation log tail hash chain mismatch")
        self._tail_record = tail_record
        self._tail_hash = sha256_bytes(_record_line(tail_record))
        self._tail_loaded = True

    def _migrate_legacy_log(self) -> None:
        operations_path = self._guard_operations_path()
        data = operations_path.read_bytes()
        legacy_records = _parse_records(data, verify_chain=False)
        if any(record.format_version != 1 for record in legacy_records):
            raise OperationLogError("operation log contains mixed legacy and chained records")
        chained_records: list[OperationRecord] = []
        previous_hash: str | None = None
        for record in legacy_records:
            chained = replace(
                record,
                prev_hash=previous_hash,
                format_version=_FORMAT_VERSION,
            )
            chained_records.append(chained)
            previous_hash = sha256_bytes(_record_line(chained))
        migrated = b"".join(_record_line(record) for record in chained_records)
        operations_path = self._guard_operations_path()
        _atomic_write(operations_path, migrated)
        _LOGGER.warning(
            "Migrated %d legacy operation records to chained format version %d",
            len(chained_records),
            _FORMAT_VERSION,
        )
        self._tail_record = chained_records[-1] if chained_records else None
        self._tail_hash = previous_hash
        self._tail_loaded = True

    def purge_history(
        self,
        now: datetime | None = None,
        *,
        preserve_hashes: set[str] | None = None,
    ) -> list[str]:
        """Delete history blobs outside the retention window, keeping the named ones.

        ``preserve_hashes`` protects bytes stored microseconds earlier by the
        caller, which the retention scan cannot see because the record naming
        them is not in the journal. Exactly one code path passes it, the
        unlogged write in ``_write_without_operation_sync``, and nothing
        shipped reaches that path: every write tool supplies an
        ``OperationContext``, and ``operation=None`` appears only in this
        project's own tests. It is kept, and named here rather than left to be
        rediscovered, because the guarantee it encodes is real - a blob stored
        outside the journal is invisible to retention - and any future unlogged
        writer needs it. What it is not is a protection the logged path enjoys.
        """
        purge_at = (now or datetime.now(tz=UTC)).astimezone(UTC)
        if not self.history_enabled:
            # ``redacted`` means this vault stores no new prior bytes. It has never
            # meant destroying the ones a previous ``full`` period stored, and the
            # sweep below would have done exactly that: with history disabled the
            # retention scan is skipped, so the retained set is empty and every blob
            # on disk is unreferenced. Changing one key in VAULT.yaml and making one
            # unrelated write deleted every earlier version of every note, with no
            # confirmation and no way back. Those bytes are now left alone; removing
            # them is a deliberate act, not a side effect of the next write.
            return []
        if self._last_purge_at is not None and purge_at - self._last_purge_at < (
            self._purge_min_interval
        ):
            return []
        history_dir = self._guard_history_root()
        if not history_dir.is_dir():
            return []
        retained = set(preserve_hashes or ()) | self._hashes_within_retention(purge_at)
        removed = self._purge_unretained_blobs(history_dir, retained)
        if removed:
            _durable_flush_directory(self._guard_history_root())
        self._last_purge_at = purge_at
        return removed

    def _hashes_within_retention(self, purge_at: datetime) -> set[str]:
        """Collect the history hashes that records inside the retention window name.

        Reading the window is unavoidable even when nothing has expired. A first
        version of this skipped the read whenever the journal's oldest record was
        still inside the window, on the reasoning that nothing could then be deleted.
        That reasoning was wrong and a test caught it: the sweep deletes for two
        independent reasons, and the second one is a blob that no record names at
        all. Those appear when a write stores the previous bytes and then fails
        before appending its record, and telling one apart from a live blob needs
        exactly the set this builds. A long retention window therefore costs a read
        of the window, which is the price of keeping history that long.

        ``next_timestamp`` gives every appended record a timestamp strictly greater
        than the tail's, so timestamps increase with position and the records inside
        the window are a suffix of the journal. The scan therefore runs backwards and
        stops at the first record older than the cutoff, which bounds a sweep that
        runs after a committed write by the retention window instead of by the whole
        recorded history.

        That order is not assumed. ``append_record`` refuses a record that does not
        advance past the tail, so no journal this code wrote can break it, and the
        scan additionally checks it over every record it reads and falls back to the
        full forward pass if it is ever contradicted. Stopping early on an out-of-order
        journal would drop a blob that a record inside the window still names, and a
        history blob is the only stored copy of a previous version of a note.

        The scan verifies the chain across what it reads for the same reason: the one
        outcome worth avoiding here is deleting on a reading that cannot be trusted.
        Raising is safe because the sweep runs after the write is durable and its
        caller treats a failure as "keep everything" rather than as a failed write.
        """
        cutoff = purge_at - timedelta(days=self._retention_days)
        operations_path = self._guard_operations_path()
        if not operations_path.is_file():
            return set()
        self._ensure_tail_state()
        operations_path = self._guard_operations_path()
        retained: set[str] = set()
        successor_timestamp: datetime | None = None
        for offset, record in _iter_verified_records_reverse(operations_path):
            timestamp = datetime.fromisoformat(record.timestamp).astimezone(UTC)
            if successor_timestamp is not None and timestamp > successor_timestamp:
                _LOGGER.warning(
                    "Operation log timestamps do not increase with position at byte offset %d; "
                    "reading the whole journal to decide history retention",
                    offset,
                )
                return self._hashes_within_retention_by_full_scan(cutoff)
            successor_timestamp = timestamp
            if timestamp < cutoff:
                break
            _add_record_hashes(record, retained)
        return retained

    def _hashes_within_retention_by_full_scan(self, cutoff: datetime) -> set[str]:
        """Collect the same hashes by reading every record, for a journal out of order."""
        retained: set[str] = set()
        for record in self.read_records():
            if datetime.fromisoformat(record.timestamp).astimezone(UTC) < cutoff:
                continue
            _add_record_hashes(record, retained)
        return retained


def _assert_timestamp_advances(timestamp: str, tail_timestamp: str) -> None:
    """Refuse an append that would place a record before the one it follows.

    ``next_timestamp`` returns a timestamp strictly past the tail's, so this only
    fires on a caller that built one itself. It is enforced rather than assumed
    because the retention sweep relies on it: that sweep stops at the first record
    older than its cutoff, which is only the right answer while position and time
    agree. A record out of order would put a live version of a note behind that
    stopping point and let its only stored copy be deleted.

    Equal timestamps are allowed, because that is all the sweep needs: when two
    adjacent records share an instant, either both are inside the window or both
    are outside it, so neither can hide behind the other. Demanding a strict
    increase would reject a caller that legitimately stamps a pair of records with
    one instant, without protecting anything more.
    """
    if datetime.fromisoformat(timestamp) >= datetime.fromisoformat(tail_timestamp):
        return
    raise OperationLogError(
        "operation record timestamp precedes the journal tail: "
        f"{timestamp!r} after {tail_timestamp!r}"
    )


def _add_record_hashes(record: OperationRecord, retained: set[str]) -> None:
    """Add the history hashes one record names to ``retained``."""
    if record.before_hash is not None:
        retained.add(record.before_hash)
    retained.add(record.after_hash)


def relative_path_identity(rel_path: str, *, fold_case: bool | None = None) -> str:
    """Return the journal's comparison key for a vault-relative path."""
    return _relative_path_identity(rel_path, fold_case=fold_case)


def _relative_path_identity(rel_path: str, *, fold_case: bool | None = None) -> str:
    if fold_case is None:
        return os.path.normcase(rel_path)
    normalized = rel_path.replace("\\", "/") if os.name == "nt" else rel_path
    return normalized.casefold() if fold_case else normalized


def _require_exact_record_keys(payload: dict[object, object]) -> None:
    non_string_keys = [key for key in payload if not isinstance(key, str)]
    if non_string_keys:
        raise OperationLogError(
            "operation record fields differ from schema; "
            f"missing=[], unexpected={sorted(repr(key) for key in non_string_keys)}"
        )
    actual: frozenset[str] = frozenset(key for key in payload if isinstance(key, str))
    is_v2 = "format_version" in actual or "prev_hash" in actual
    expected = _RECORD_KEYS_V2 if is_v2 else _RECORD_KEYS_V1
    if actual != expected:
        missing = sorted(str(key) for key in expected - actual)
        unexpected = sorted(str(key) for key in actual - expected)
        raise OperationLogError(
            "operation record fields differ from schema; "
            f"missing={missing}, unexpected={unexpected}"
        )
    if is_v2 and payload.get("format_version") != _FORMAT_VERSION:
        raise OperationLogError(
            f"operation record schema requires format_version {_FORMAT_VERSION}"
        )


def _record_line(record: OperationRecord) -> bytes:
    rendered = json.dumps(
        record.to_dict(),
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return f"{rendered}\n".encode("ascii")


def _parse_records(data: bytes, *, verify_chain: bool) -> list[OperationRecord]:
    try:
        text = data.decode("ascii", errors="strict")
    except UnicodeDecodeError as exc:
        raise OperationLogError("operation log must be ASCII JSONL") from exc
    records: list[OperationRecord] = []
    seen: set[str] = set()
    previous_hash: str | None = None
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line:
            continue
        try:
            payload = _strict_json_loads(line)
        except (json.JSONDecodeError, _StrictJsonError) as exc:
            raise OperationLogError(f"invalid JSONL at line {line_number}") from exc
        record = OperationRecord.from_dict(payload)
        if record.operation_id in seen:
            raise OperationLogError(f"duplicate operation_id at line {line_number}")
        if verify_chain:
            if record.format_version != _FORMAT_VERSION:
                raise OperationLogError(f"legacy operation record remains at line {line_number}")
            if record.prev_hash != previous_hash:
                raise OperationLogError(f"operation hash chain mismatch at line {line_number}")
        seen.add(record.operation_id)
        records.append(record)
        previous_hash = sha256_bytes(_record_line(record))
    return records


def _check_scanned_record(record: OperationRecord, seen: set[str], offset: int) -> None:
    """Apply to one record the per-record checks a full parse makes.

    ``seen`` holds the operation ids met so far in the same scan, so a duplicate
    is caught within the scanned region exactly as a forward parse catches it in
    the whole file. ``offset`` names the record's first byte: a backwards scan
    cannot count lines from the start, and an operator repairing the journal needs
    a position to seek to.
    """
    if record.format_version != _FORMAT_VERSION:
        raise OperationLogError(
            f"legacy operation record remains in the operation log at byte offset {offset}"
        )
    if record.operation_id in seen:
        raise OperationLogError(
            f"duplicate operation_id at byte offset {offset}: {record.operation_id}"
        )
    seen.add(record.operation_id)


def _iter_verified_records_reverse(path: Path) -> Iterator[tuple[int, OperationRecord]]:
    """Yield records from the tail backwards, verifying the chain across what is read.

    A record is yielded before the record it chains to has been read, so a caller
    that wants one record verified must take one more from the iterator: reaching
    the next record is what checks the previous one. Abandoning the iterator early
    therefore leaves the last record it produced unverified, which is intentional,
    and skips the chain-root check, which only a scan that reaches the first line
    can make.
    """
    seen: set[str] = set()
    successor_prev_hash: str | None = None
    scanned = False
    for offset, record in _iter_records_reverse(path):
        _check_scanned_record(record, seen, offset)
        # The forward parse chains over the canonical rendering of each record,
        # which is what the specification defines, so this hashes the record and
        # not the bytes that happened to be on the line.
        if scanned and successor_prev_hash != sha256_bytes(_record_line(record)):
            raise OperationLogError(f"operation hash chain mismatch at byte offset {offset}")
        yield offset, record
        successor_prev_hash = record.prev_hash
        scanned = True
    if scanned and successor_prev_hash is not None:
        raise OperationLogError("operation log does not begin at the chain root")


def _iter_records_reverse(path: Path) -> Iterator[tuple[int, OperationRecord]]:
    """Yield every journal record from the last line to the first.

    Each item pairs the offset of the record's first byte with the record. The
    file is read in chunks from the end, so a caller that stops early has read
    only the tail of the journal.
    """
    with _open_journal_for_reverse_read(path) as (stream, end):
        for offset, line in _iter_lines_reverse(stream, end):
            if line == b"\n":
                continue
            try:
                payload = _strict_json_loads(line.decode("ascii", errors="strict"))
            except (UnicodeDecodeError, json.JSONDecodeError, _StrictJsonError) as exc:
                raise OperationLogError(
                    f"invalid JSONL in the operation log at byte offset {offset}"
                ) from exc
            yield offset, OperationRecord.from_dict(payload)


@contextmanager
def _open_journal_for_reverse_read(path: Path) -> Iterator[tuple[BinaryIO, int]]:
    """Open the journal for a backwards scan, refusing a tail that is not a line."""
    try:
        stream = with_windows_retry(lambda: path.open("rb"), path=path, action="journal scan open")
    except OSError as exc:
        raise OperationLogError("failed to read the operation log") from exc
    try:
        end = stream.seek(0, os.SEEK_END)
        if end:
            # Seek to the absolute position rather than to the end again: another
            # process may append or truncate between the two calls, and the scan
            # must judge the same file it is about to read.
            stream.seek(end - 1)
            if stream.read(1) != b"\n":
                raise OperationLogError("operation log does not end at a JSONL boundary")
        yield stream, end
    except OSError as exc:
        raise OperationLogError("failed to read the operation log") from exc
    finally:
        stream.close()


def _iter_lines_reverse(stream: BinaryIO, end: int) -> Iterator[tuple[int, bytes]]:
    """Yield the lines of ``stream`` last first, each with its offset and newline.

    The buffer always ends on a line boundary, so the newline it ends with belongs
    to a line already yielded or to the line about to be. A newline can only close
    a complete line when something precedes it in the buffer, which is why the
    search excludes the last byte before ``limit``; what is left below ``limit``
    once no newline remains is the start of a line that continues into the chunk
    not yet read, and at offset zero it is the first line of the file.

    ``limit`` marks how much of the buffer has still to be emitted. Trimming the
    buffer itself on every line instead copied what was left once per line, which
    is quadratic in the chunk and cost more than the whole-file forward parse it
    was meant to replace: 5000 records took 330 ms this way against 240 ms for the
    forward parse. The buffer is now copied once per chunk.
    """
    position = end
    buffer = b""
    while position > 0:
        read_size = min(_REVERSE_READ_CHUNK_BYTES, position)
        position -= read_size
        stream.seek(position)
        chunk = stream.read(read_size)
        if len(chunk) != read_size:
            # The file shrank under the open handle. Splicing what is left onto the
            # buffer would fuse two half-lines into one plausible record, so refuse.
            raise OperationLogError("operation log changed size while it was being read")
        buffer = chunk + buffer
        limit = len(buffer)
        start = buffer.rfind(b"\n", 0, limit - 1)
        while start != -1:
            yield position + start + 1, buffer[start + 1 : limit]
            limit = start + 1
            start = buffer.rfind(b"\n", 0, limit - 1)
        buffer = buffer[:limit]
    if buffer:
        yield 0, buffer


_TAIL_READ_CHUNK_BYTES: Final[int] = 4096
_TAIL_RECORDS_COUNT: Final[int] = 2
_TAIL_REQUIRED_NEWLINES: Final[int] = _TAIL_RECORDS_COUNT + 1


def is_held_file_failure(exc: BaseException) -> bool:
    """Return whether ``exc`` reports a file that could not be used just now.

    An ``OperationLogError`` counts when an ``OSError`` caused it: a journal
    another program holds is retried, a damaged one is not. Refused paths,
    recovery refusals and missing files do not clear by trying again.
    """
    cause = exc.__cause__ if isinstance(exc, OperationLogError) else exc
    return isinstance(cause, OSError) and not isinstance(
        cause, PathConfinementError | RecoveryRequiredError | FileNotFoundError
    )


def _read_tail_records(path: Path) -> list[tuple[OperationRecord, bytes]]:
    if not path.is_file():
        return []
    try:
        with with_windows_retry(
            lambda: path.open("rb"), path=path, action="journal tail open"
        ) as stream:
            stream.seek(0, os.SEEK_END)
            end = stream.tell()
            if end == 0:
                return []
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                raise OperationLogError("operation log does not end at a JSONL boundary")
            position = end
            chunks: list[bytes] = []
            newline_count = 0
            while position > 0 and newline_count < _TAIL_REQUIRED_NEWLINES:
                read_size = min(_TAIL_READ_CHUNK_BYTES, position)
                position -= read_size
                stream.seek(position)
                chunk = stream.read(read_size)
                chunks.append(chunk)
                newline_count += chunk.count(b"\n")
            lines = b"".join(reversed(chunks)).splitlines()[-_TAIL_RECORDS_COUNT:]
    except OSError as exc:
        raise OperationLogError("failed to read operation log tail") from exc
    records: list[tuple[OperationRecord, bytes]] = []
    for line in lines:
        try:
            payload = _strict_json_loads(line.decode("ascii", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError, _StrictJsonError) as exc:
            raise OperationLogError("invalid operation log tail record") from exc
        records.append((OperationRecord.from_dict(payload), line + b"\n"))
    return records


def _last_line_end(stream: BinaryIO, end: int) -> int:
    """Return the offset just past the last newline before ``end``, or zero."""
    position = end
    while position > 0:
        read_size = min(_REVERSE_READ_CHUNK_BYTES, position)
        position -= read_size
        stream.seek(position)
        chunk = stream.read(read_size)
        if len(chunk) != read_size:
            raise OperationLogError("operation log changed size while it was being read")
        newline = chunk.rfind(b"\n")
        if newline != -1:
            return position + newline + 1
    return 0


def _parses_as_json(fragment: bytes) -> bool:
    """Report whether ``fragment`` is one whole JSON value, as a complete record line is."""
    try:
        _strict_json_loads(fragment.decode("ascii", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError, _StrictJsonError):
        return False
    return True


def _first_nonempty_ascii_line(data: bytes) -> str | None:
    try:
        text = data.decode("ascii", errors="strict")
    except UnicodeDecodeError as exc:
        raise OperationLogError("operation log must be ASCII JSONL") from exc
    for raw_line in text.split("\n"):
        cleaned = raw_line.rstrip("\r")
        if cleaned:
            return cleaned
    return None


def _strict_json_loads(text: str) -> object:
    return strict_json_loads(
        text,
        duplicate_message="duplicate JSON key: {key}",
        constant_message="non-finite JSON number is forbidden: {value}",
        error_factory=_StrictJsonError,
    )


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_durable_write(path, data)


def _durable_flush_directory(path: Path) -> None:
    durable_flush_directory(path)
