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
"""Directory-flush capability probing and centralized write policy."""

from __future__ import annotations

import errno
import os
import platform
import stat
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final, NoReturn, TypeVar, final
from uuid import uuid4

if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes
else:
    import fcntl

from datacron.core.config import (
    OS_METADATA_FILENAME_PREFIX,
    OS_METADATA_FILENAMES,
    Settings,
)
from datacron.core.hashing import sha256_bytes
from datacron.core.link_guards import assert_unlinked_host_path
from datacron.core.logger import get_logger
from datacron.core.paths import openable_path, strip_prefix_from_error

__all__ = [
    "IDENTITY_LOCK_KEY",
    "RECOVERY_REQUIRED_CODE",
    "VAULT_CONFIG_LOCK_KEY",
    "DurabilityStatus",
    "DurabilityUnavailableError",
    "ReadOnlyModeError",
    "ReadOnlyVaultError",
    "RecoveryDeferredError",
    "RecoveryRequiredError",
    "UnexpectedRecoveryEntryError",
    "VaultLockBusyError",
    "WritePolicy",
    "atomic_durable_create",
    "atomic_durable_write",
    "durable_flush_directory",
    "flush_directory_entry",
    "hold_advisory_lock",
    "is_os_metadata_file",
    "lock_advisory_handle",
    "make_private",
    "probe_directory_durability",
    "read_bytes_with_windows_retry",
    "replace_with_windows_retry",
    "rmdir_with_windows_retry",
    "single_attempt_reads",
    "unlink_with_windows_retry",
    "unlock_advisory_handle",
    "with_windows_retry",
]

_LOGGER = get_logger(__name__)
_T = TypeVar("_T")
_WINDOWS_MAX_PATH: Final[int] = 32768
_PRIVATE_FILE_MODE: Final[int] = 0o600
# Shared by both sides of the same race: a Windows atomic replace and a read of
# the destination it is replacing report the identical transient codes.
_WINDOWS_TRANSIENT_SHARING_ERRORS: Final[frozenset[int]] = frozenset({5, 32, 33})
_REPLACE_RETRY_MAX_ATTEMPTS: Final[int] = 10
_REPLACE_RETRY_INITIAL_SLEEP_SECONDS: Final[float] = 0.005
_REPLACE_RETRY_MAX_SLEEP_SECONDS: Final[float] = 0.1
_READ_RETRY_MAX_ATTEMPTS: Final[int] = 10
_READ_RETRY_INITIAL_SLEEP_SECONDS: Final[float] = 0.005
_READ_RETRY_MAX_SLEEP_SECONDS: Final[float] = 0.1
RECOVERY_REQUIRED_CODE: Final[str] = "recovery_required"
IDENTITY_LOCK_KEY: Final[str] = "identity"
VAULT_CONFIG_LOCK_KEY: Final[str] = "vault-config"
_ADVISORY_LOCK_RETRY_SECONDS: Final[float] = 0.05
FaultInjector = Callable[[str], None]


class VaultLockBusyError(RuntimeError):
    """Raised when an advisory lock stays held past the configured timeout.

    Signals contention from another datacron writer process rather than a
    corrupt or unusable vault, so callers may defer the work and retry later.
    """


class ReadOnlyModeError(PermissionError):
    """Raised when a write reaches the certified read-only server."""


ReadOnlyVaultError = ReadOnlyModeError


class DurabilityUnavailableError(PermissionError):
    """Raised when strict mode cannot prove directory-entry durability."""


class RecoveryRequiredError(PermissionError):
    """Raised when quarantined operation evidence blocks every mutation."""

    code: Final[str] = RECOVERY_REQUIRED_CODE


class RecoveryDeferredError(RecoveryRequiredError):
    """Raised when recovery must wait for a file another program holds."""

    retryable: Final[bool] = True


class UnexpectedRecoveryEntryError(RecoveryRequiredError):
    """Raised when a recovery directory holds an entry recovery cannot classify.

    Recovery cannot tell a stray file from evidence it does not understand, so it
    refuses to guess and blocks every mutation instead. Being a
    :class:`RecoveryRequiredError` is what keeps that from being fatal: startup
    degrades rather than aborts, reads stay available, and writes are refused
    with ``recovery_required``. ``entries`` holds vault-relative POSIX paths, so
    an operator can find each one; they name sidecar files, never note content.
    """

    def __init__(self, entries: Iterable[str], problem: str) -> None:
        self.entries: tuple[str, ...] = tuple(entries)
        super().__init__(
            f"Recovery required: {problem}: {', '.join(self.entries)}. With no Datacron "
            "writer running, inspect it and move it out of the .datacron directory, then retry"
        )


_REPORTED_OS_METADATA: set[str] = set()
"""Metadata files already logged by this process, so a scan per write logs each once."""


def is_os_metadata_file(path: Path) -> bool:
    """Report, and log once, a shell metadata file that a recovery scan should skip.

    ``desktop.ini``, ``Thumbs.db``, ``.DS_Store`` and AppleDouble ``._*`` files
    appear in any folder a file manager or a sync client has shown. They carry no
    Datacron state, and reading one as unexplained recovery evidence stopped the
    server from starting. Only a regular file qualifies: a directory by one of
    these names is not something a shell writes, and stays unexpected.
    """
    name = path.name
    if name.casefold() not in OS_METADATA_FILENAMES and not name.startswith(
        OS_METADATA_FILENAME_PREFIX
    ):
        return False
    if not path.is_file() or path.is_symlink():
        return False
    key = os.fspath(path)
    if key not in _REPORTED_OS_METADATA:
        _REPORTED_OS_METADATA.add(key)
        _LOGGER.info("Ignoring operating system metadata file in a recovery directory: %s", path)
    return True


def make_private(path: Path) -> None:
    """Leave a file Datacron has just created to its owner; Windows keeps its own rights."""
    # A disk that keeps no rights must not turn a finished write into a failure.
    with suppress(OSError):
        os.chmod(path, _PRIVATE_FILE_MODE)


@contextmanager
def _errors_name_plain_paths() -> Iterator[None]:
    """Keep the extended-length prefix of a temporary file out of a raised error."""
    try:
        yield
    except OSError as exc:
        strip_prefix_from_error(exc)
        raise


@_errors_name_plain_paths()
def atomic_durable_write(
    path: Path,
    data: bytes,
    *,
    fault_injector: FaultInjector | None = None,
) -> str:
    """Atomically replace ``path`` with exact ``data`` and return its SHA-256.

    The caller must create ``path.parent`` first. The temporary file is always a
    sibling so the replacement stays on one filesystem. On Windows, directory
    flushing uses a Win32 directory handle because ``os.open`` rejects directories.
    A target-file fsync is the logged degraded fallback for filesystems that reject
    directory flushing.
    """
    temp_path = _temporary_sibling(path)
    _inject(fault_injector, "before_temp_open")
    try:
        opened_mode = _permission_bits(path)
        with _open_replacement(temp_path, private=opened_mode is not None) as temp_file:
            _inject(fault_injector, "after_temp_open")
            temp_file.write(data)
            _inject(fault_injector, "after_temp_write")
            temp_file.flush()
            _inject(fault_injector, "after_temp_flush")
            os.fsync(temp_file.fileno())
            _inject(fault_injector, "after_temp_fsync")

        _copy_permission_bits(path, temp_path, opened_mode)
        _replace_with_windows_retry(temp_path, path)
        _inject(fault_injector, "after_replace")
        if not _flush_directory_or_false(path.parent):
            _fsync_file(path)
            _LOGGER.warning(
                "Parent-directory fsync unavailable for %s; used degraded target-file fsync",
                path,
            )
        _inject(fault_injector, "after_directory_fsync")
    finally:
        temp_path.unlink(missing_ok=True)
    return sha256_bytes(data)


@_errors_name_plain_paths()
def atomic_durable_create(path: Path, data: bytes) -> str:
    """Atomically publish ``data`` at ``path`` only if nothing is there.

    Windows ``rename`` refuses an existing destination. POSIX ``rename``
    replaces it, so a hard link is used there; a filesystem without hard links
    refuses the publication rather than risk overwriting a file.

    Raises:
        FileExistsError: If ``path`` already exists.
    """
    temp_path = _temporary_sibling(path)
    try:
        with temp_path.open("xb") as temp_file:
            temp_file.write(data)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        publish = os.rename if sys.platform == "win32" else os.link
        with_windows_retry(
            lambda: publish(temp_path, path), path=path, action="exclusive publication"
        )
        if not _flush_directory_or_false(path.parent):
            _fsync_file(path)
    finally:
        temp_path.unlink(missing_ok=True)
    return sha256_bytes(data)


def _temporary_sibling(path: Path) -> Path:
    """Name the temporary file of ``path``, in a form that opens whatever its length.

    Its name is longer than the target's, so it can pass the Windows limit when the
    target does not. The target itself stays plain: a path the readers cannot open
    must still be refused.
    """
    return openable_path(path.with_name(f".{path.name}.{uuid4().hex}.tmp"))


def _permission_bits(path: Path) -> int | None:
    """Return the permission bits of ``path``, or ``None`` when there are none to keep.

    Windows has none to keep: its mode bits only carry the read-only flag, which
    already refuses the replace, and ACLs are inherited from the directory.
    """
    # A local ``str`` keeps mypy from reading the rest as dead code on Windows.
    platform = sys.platform
    if platform == "win32":
        return None
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        return None


def _open_replacement(temp_path: Path, *, private: bool) -> BinaryIO:
    """Create the temporary file, closed to others while it is filled if ``private``.

    The rights of an existing original are only copied once the content is
    written, and until then a private file could be read under the umask rights.
    A file that does not exist yet keeps the umask default, as every new note does.
    """
    if private:
        return open(temp_path, "xb", opener=_open_private)
    return temp_path.open("xb")


def _open_private(name: str, flags: int) -> int:
    return os.open(name, flags, _PRIVATE_FILE_MODE)


def _copy_permission_bits(original: Path, replacement: Path, opened_mode: int | None) -> None:
    """Give ``replacement`` the permission bits of the file it is about to replace.

    Without this a replacement changes the rights: a new file gets the umask ones,
    which widened a 0600 ``~/.claude.json``, holding account credentials and other
    servers' tokens, after ``datacron setup``, and the temporary file of an
    existing one is created private. ``opened_mode`` stands in when the original
    disappears while the content is written. A file that never existed keeps the
    umask default.
    """
    mode = _permission_bits(original)
    if mode is None:
        mode = opened_mode
    if mode is not None:
        os.chmod(replacement, mode)


def _is_transient_sharing_error(exc: OSError) -> bool:
    """Return whether ``exc`` may be another program briefly holding the path.

    The Win32 calls behind ``os.replace`` and ``unlink`` report winerror 5, 32
    or 33. ``open()`` goes through the C runtime, which reports the same sharing
    violation as ``EACCES`` with no winerror at all. That form cannot be told
    from a real permission refusal, which therefore also costs the bounded
    delay before it is raised.
    """
    transient = False
    if sys.platform == "win32":
        winerror = getattr(exc, "winerror", None)
        transient = (
            exc.errno == errno.EACCES
            if winerror is None
            else winerror in _WINDOWS_TRANSIENT_SHARING_ERRORS
        )
    return transient


def _replace_with_windows_retry(source: Path, destination: Path) -> None:
    """Atomically replace a path, retrying only transient Windows sharing errors."""
    sleep_seconds = _REPLACE_RETRY_INITIAL_SLEEP_SECONDS
    for attempt in range(1, _REPLACE_RETRY_MAX_ATTEMPTS + 1):
        try:
            os.replace(source, destination)
            return
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            should_retry = (
                _is_transient_sharing_error(exc) and attempt < _REPLACE_RETRY_MAX_ATTEMPTS
            )
            if not should_retry:
                raise
            _LOGGER.debug(
                "Retrying atomic replace path=%s winerror=%s failed_attempt=%d/%d "
                "delay_seconds=%.3f",
                destination,
                winerror,
                attempt,
                _REPLACE_RETRY_MAX_ATTEMPTS,
                sleep_seconds,
            )
            time.sleep(sleep_seconds)
            sleep_seconds = min(sleep_seconds * 2, _REPLACE_RETRY_MAX_SLEEP_SECONDS)


# Public for writers of large files that must not hold their content in memory.
replace_with_windows_retry = _replace_with_windows_retry


def with_windows_retry(operation: Callable[[], _T], *, path: Path, action: str) -> _T:
    """Run ``operation``, retrying only transient Windows sharing errors.

    A sync client, an indexer or a scanner holding ``path`` for a few
    milliseconds is what :func:`_is_transient_sharing_error` recognizes. The
    attempts are bounded: the sleeps add up to 0.555 seconds at most, after
    which the last error is raised. Other codes and every non-Windows platform
    are re-raised on the first attempt.
    """
    sleep_seconds = _READ_RETRY_INITIAL_SLEEP_SECONDS
    for attempt in range(1, _READ_RETRY_MAX_ATTEMPTS + 1):
        try:
            return operation()
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            should_retry = _is_transient_sharing_error(exc) and attempt < _READ_RETRY_MAX_ATTEMPTS
            if not should_retry:
                raise
            _LOGGER.debug(
                "Retrying %s path=%s winerror=%s failed_attempt=%d/%d delay_seconds=%.3f",
                action,
                path,
                winerror,
                attempt,
                _READ_RETRY_MAX_ATTEMPTS,
                sleep_seconds,
            )
            time.sleep(sleep_seconds)
            sleep_seconds = min(sleep_seconds * 2, _READ_RETRY_MAX_SLEEP_SECONDS)
    raise RuntimeError(f"{action} retry loop exited without a result for {path}")


_SINGLE_ATTEMPT_READS: ContextVar[bool] = ContextVar("datacron_single_attempt_reads", default=False)


@contextmanager
def single_attempt_reads() -> Iterator[None]:
    """Make note reads try once, for a scan that skips what it cannot read.

    A scan over the vault would otherwise pay the whole retry delay for every
    note another program keeps open. The setting follows the current task and
    the threads it starts.
    """
    token = _SINGLE_ATTEMPT_READS.set(True)
    try:
        yield
    finally:
        _SINGLE_ATTEMPT_READS.reset(token)


def read_bytes_with_windows_retry(path: Path) -> bytes:
    """Read a file's exact bytes, retrying only transient Windows sharing errors.

    This is the read-side twin of :func:`_replace_with_windows_retry`. While one
    writer atomically replaces a note, Windows denies an open of that same path
    for a few milliseconds. The write itself is already committed, so failing
    the reader turns a durable, successful mutation into a caller-visible error.
    """
    if _SINGLE_ATTEMPT_READS.get():
        return path.read_bytes()
    return with_windows_retry(path.read_bytes, path=path, action="note read")


def unlink_with_windows_retry(path: Path, *, missing_ok: bool = False) -> None:
    """Delete a file, waiting out a transient Windows sharing violation."""
    with_windows_retry(lambda: path.unlink(missing_ok=missing_ok), path=path, action="file delete")


def rmdir_with_windows_retry(path: Path) -> None:
    """Remove an empty directory, waiting out a transient Windows sharing violation."""
    with_windows_retry(path.rmdir, path=path, action="directory removal")


def durable_flush_directory(path: Path) -> None:
    """Attempt to flush directory metadata; log failure without raising."""
    if not _flush_directory_or_false(path):
        _LOGGER.warning("Directory fsync unavailable for metadata update under %s", path)


def _flush_directory_or_false(path: Path) -> bool:
    try:
        return flush_directory_entry(path)
    except OSError as exc:
        _LOGGER.warning("Directory fsync failed for %s: %s", path, exc)
        return False


def _fsync_file(path: Path) -> None:
    """Flush a file's own contents, absorbing the same Windows window as its twins.

    This is the third participant in the race the two helpers above already
    handle: it opens a path this process replaced microseconds earlier. The
    fallback runs precisely on the backends where a directory flush is
    impossible - a FAT or exFAT volume, an SMB share - and there an indexer, a
    scrubber, an editor or a virus scanner holding the path makes the open fail
    with winerror 32. The replace is already committed at that point, so
    raising turns a durable, successful write into a caller-visible error and,
    in the writer, aborts before the operation is journalled.
    """
    sleep_seconds = _REPLACE_RETRY_INITIAL_SLEEP_SECONDS
    for attempt in range(1, _REPLACE_RETRY_MAX_ATTEMPTS + 1):
        try:
            # Windows requires a writable handle for os.fsync/FlushFileBuffers.
            with path.open("r+b") as file_handle:
                os.fsync(file_handle.fileno())
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            should_retry = (
                _is_transient_sharing_error(exc) and attempt < _REPLACE_RETRY_MAX_ATTEMPTS
            )
            if not should_retry:
                raise
            _LOGGER.debug(
                "Retrying degraded file fsync path=%s winerror=%s failed_attempt=%d/%d "
                "delay_seconds=%.3f",
                path,
                winerror,
                attempt,
                _REPLACE_RETRY_MAX_ATTEMPTS,
                sleep_seconds,
            )
            time.sleep(sleep_seconds)
            sleep_seconds = min(sleep_seconds * 2, _REPLACE_RETRY_MAX_SLEEP_SECONDS)
        else:
            return


def _inject(fault_injector: FaultInjector | None, point: str) -> None:
    if fault_injector is not None:
        fault_injector(point)


@dataclass(frozen=True)
class DurabilityStatus:
    """Observed capability of the current vault filesystem backend."""

    backend: str
    directory_flush_supported: bool

    def to_dict(self, *, mode: str) -> dict[str, object]:
        return {
            "backend": self.backend,
            "directory_flush_supported": self.directory_flush_supported,
            "mode": mode,
        }


@final
class WritePolicy:
    """Evaluate the independent mode, durability, and configured-path write gates."""

    def __init__(self, settings: Settings, durability: DurabilityStatus) -> None:
        self._settings = settings
        self._durability = durability

    @property
    def writes_allowed(self) -> bool:
        """Return whether mode and durability policy permit writes."""
        if self._settings.read_only:
            return False
        return not (
            self._settings.durability == "strict" and not self._durability.directory_flush_supported
        )

    @property
    def write_paths_configured(self) -> bool:
        """Return whether at least one target root is configured for writes."""
        return bool(self._settings.write_paths)

    @property
    def effective_writes_enabled(self) -> bool:
        """Return whether policy and configured-path gates both permit writes."""
        return self.writes_allowed and self.write_paths_configured

    def ensure_writable(self) -> None:
        if self._settings.read_only:
            raise ReadOnlyModeError(
                "writes are disabled by certified read-only mode (DATACRON_READ_ONLY=true)"
            )
        if self._settings.durability == "strict" and not self._durability.directory_flush_supported:
            raise DurabilityUnavailableError(
                "strict durability refuses writes because directory flush is unsupported "
                f"on backend {self._durability.backend}"
            )
        if not self._durability.directory_flush_supported:
            _LOGGER.warning(
                "BEST-EFFORT DURABILITY: directory flush is unsupported on backend %s; "
                "write is permitted without directory-entry durability proof",
                self._durability.backend,
            )


def probe_directory_durability(path: Path) -> DurabilityStatus:
    """Probe an existing directory without creating or deleting an entry."""
    resolved = path.expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"durability probe directory does not exist: {resolved}")
    backend = _filesystem_backend(resolved)
    try:
        supported = flush_directory_entry(resolved)
    except OSError as exc:
        supported = False
        _LOGGER.warning(
            "Directory durability probe failed on backend %s at %s: %s",
            backend,
            resolved,
            exc,
        )
    if supported:
        _LOGGER.info("Directory durability probe passed (backend=%s)", backend)
    else:
        _LOGGER.warning("Directory durability probe unsupported (backend=%s)", backend)
    return DurabilityStatus(backend=backend, directory_flush_supported=supported)


if sys.platform == "win32":

    def flush_directory_entry(path: Path) -> bool:
        """Flush directory metadata through the native Windows primitive."""
        return _flush_windows_directory(path)

    def _filesystem_backend(path: Path) -> str:
        return _windows_filesystem_name(path)

else:

    def flush_directory_entry(path: Path) -> bool:
        """Flush directory metadata through the native POSIX primitive."""
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        directory_fd = os.open(path, flags)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return True

    def _filesystem_backend(path: Path) -> str:
        return f"{platform.system().lower()}-filesystem"


if sys.platform == "win32":
    _WIN32_FILESYSTEM_NAME_BUFFER_CHARS: Final[int] = 256
    _WIN32_GENERIC_WRITE: Final[int] = 0x40000000
    _WIN32_FILE_SHARE_ALL: Final[int] = 0x00000001 | 0x00000002 | 0x00000004
    _WIN32_OPEN_EXISTING: Final[int] = 3
    _WIN32_FILE_FLAG_BACKUP_SEMANTICS: Final[int] = 0x02000000

    def _windows_filesystem_name(path: Path) -> str:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_volume_path_name = kernel32.GetVolumePathNameW
        get_volume_path_name.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_volume_path_name.restype = wintypes.BOOL
        get_volume_information = kernel32.GetVolumeInformationW
        get_volume_information.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.LPDWORD,
            wintypes.LPDWORD,
            wintypes.LPDWORD,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        get_volume_information.restype = wintypes.BOOL

        volume_path = ctypes.create_unicode_buffer(_WINDOWS_MAX_PATH)
        if not get_volume_path_name(str(path), volume_path, len(volume_path)):
            return "windows-unknown"
        filesystem_name = ctypes.create_unicode_buffer(_WIN32_FILESYSTEM_NAME_BUFFER_CHARS)
        serial = wintypes.DWORD()
        max_component = wintypes.DWORD()
        flags = wintypes.DWORD()
        if not get_volume_information(
            volume_path.value,
            None,
            0,
            ctypes.byref(serial),
            ctypes.byref(max_component),
            ctypes.byref(flags),
            filesystem_name,
            len(filesystem_name),
        ):
            return "windows-unknown"
        return filesystem_name.value.lower() or "windows-unknown"

    def _flush_windows_directory(path: Path) -> bool:
        generic_write = _WIN32_GENERIC_WRITE
        file_share_all = _WIN32_FILE_SHARE_ALL
        open_existing = _WIN32_OPEN_EXISTING
        file_flag_backup_semantics = _WIN32_FILE_FLAG_BACKUP_SEMANTICS
        invalid_handle_value = wintypes.HANDLE(-1).value

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create_file.restype = wintypes.HANDLE
        flush_file_buffers = kernel32.FlushFileBuffers
        flush_file_buffers.argtypes = [wintypes.HANDLE]
        flush_file_buffers.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL

        handle = create_file(
            str(path),
            generic_write,
            file_share_all,
            None,
            open_existing,
            file_flag_backup_semantics,
            None,
        )
        if handle == invalid_handle_value:
            error = ctypes.get_last_error()
            _LOGGER.warning(
                "CreateFileW could not open directory %s for flush: winerror=%s",
                path,
                error,
            )
            return False
        try:
            if not flush_file_buffers(handle):
                error = ctypes.get_last_error()
                _LOGGER.warning(
                    "FlushFileBuffers failed for directory %s: winerror=%s",
                    path,
                    error,
                )
                return False
            return True
        finally:
            close_handle(handle)


def _raise_advisory_lock_busy(key: str, timeout_seconds: float, cause: OSError) -> NoReturn:
    """Log advisory-lock contention and raise a typed, bounded-timeout error."""
    _LOGGER.warning(
        "Vault advisory lock %r still held after %.1fs; another datacron writer is holding it",
        key,
        timeout_seconds,
    )
    raise VaultLockBusyError(
        f"vault lock {key!r} busy after {timeout_seconds:.1f}s "
        "-- another datacron writer is holding it"
    ) from cause


if sys.platform == "win32":

    def lock_advisory_handle(lock_file: object, key: str, timeout_seconds: float) -> None:
        """Acquire a non-blocking cross-process advisory lock with bounded retries."""
        file_handle = lock_file
        if not hasattr(file_handle, "fileno") or not hasattr(file_handle, "seek"):
            raise TypeError("lock file must expose fileno and seek")
        file_handle.seek(0)
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                msvcrt.locking(file_handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EDEADLK}:
                    raise
                if time.monotonic() >= deadline:
                    _raise_advisory_lock_busy(key, timeout_seconds, exc)
                time.sleep(_ADVISORY_LOCK_RETRY_SECONDS)

    def unlock_advisory_handle(lock_file: object) -> None:
        """Release a previously acquired Windows advisory file lock."""
        file_handle = lock_file
        if not hasattr(file_handle, "fileno") or not hasattr(file_handle, "seek"):
            raise TypeError("lock file must expose fileno and seek")
        file_handle.seek(0)
        msvcrt.locking(file_handle.fileno(), msvcrt.LK_UNLCK, 1)

else:
    _LOCK_BUSY_ERRNOS: Final[frozenset[int]] = frozenset(
        {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}
    )

    def lock_advisory_handle(lock_file: object, key: str, timeout_seconds: float) -> None:
        """Acquire a non-blocking POSIX flock advisory lock with bounded retries."""
        if not hasattr(lock_file, "fileno"):
            raise TypeError("lock file must expose fileno")
        file_descriptor = lock_file.fileno()
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                fcntl.flock(file_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError as exc:
                if exc.errno not in _LOCK_BUSY_ERRNOS:
                    raise
                if time.monotonic() >= deadline:
                    _raise_advisory_lock_busy(key, timeout_seconds, exc)
                time.sleep(_ADVISORY_LOCK_RETRY_SECONDS)

    def unlock_advisory_handle(lock_file: object) -> None:
        """Release a previously acquired POSIX flock advisory lock."""
        if not hasattr(lock_file, "fileno"):
            raise TypeError("lock file must expose fileno")
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@contextmanager
def hold_advisory_lock(
    sidecar: Path,
    *,
    key: str,
    timeout_seconds: float,
) -> Iterator[None]:
    """Hold the cross-process advisory lock named ``key`` under ``<sidecar>/locks``."""
    lock_dir = assert_unlinked_host_path(sidecar / "locks", allow_missing=True)
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_dir = assert_unlinked_host_path(lock_dir, allow_missing=False)
    lock_name = f"{sha256_bytes(key.encode('utf-8'))}.lock"
    lock_path = assert_unlinked_host_path(lock_dir / lock_name, allow_missing=True)
    with lock_path.open("a+b") as lock_file:
        lock_advisory_handle(lock_file, key, timeout_seconds)
        try:
            yield
        finally:
            unlock_advisory_handle(lock_file)
