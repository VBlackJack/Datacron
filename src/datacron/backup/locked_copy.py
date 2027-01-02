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
"""Making a locked copy: the archive of the emergency copy, written through the lock.

The only file written at the chosen place holds the archive locked. There is no readable
fallback: when Datacron cannot make its archive, the copy fails. The words travel only
inside their :class:`~datacron.backup.phrase.Phrase`.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from functools import partial as bound
from pathlib import Path
from typing import IO, Final, cast
from uuid import uuid4

from datacron.backup import BackupError, destinations, make_private
from datacron.backup import emergency as copying
from datacron.backup.archive import (
    Manifest,
    Watch,
    cloud_only,
    read_manifest,
    remove_partial_copies,
)
from datacron.backup.device import CHUNK_BYTES, device_digest, flush_file
from datacron.backup.layout import VaultSources, discover_sources, ensure_writable
from datacron.backup.locked import LOCKED_NAMES, LockedCopyError, lock, opened
from datacron.backup.phrase import Phrase
from datacron.backup.runner import export_archive, export_target
from datacron.backup.settings import backup_config_path, profile_key
from datacron.backup.words import sheet_number
from datacron.core.config import Settings
from datacron.core.durability import (
    atomic_durable_write,
    durable_flush_directory,
    with_windows_retry,
)
from datacron.core.hashing import sha256_bytes
from datacron.core.logger import get_logger
from datacron.core.paths import (
    extended_length_path,
    openable_path,
    strip_prefix_from_error,
)
from datacron.i18n import t

__all__ = [
    "NOTE_NAME",
    "LastCopy",
    "LockedResult",
    "last_copy",
    "make_locked_copy",
    "remember",
]

_LOGGER = get_logger(__name__)

NOTE_NAME: Final[str] = "COPIE VERROUILLEE - LOCKED COPY.txt"
_NOTE_KEYS: Final[tuple[str, ...]] = (
    "note_title",
    "note_intro",
    "note_with",
    "note_without",
    "note_wrong",
    "note_newer",
)
_NOTE_LANGUAGES: Final[tuple[str, ...]] = ("fr", "en")
_NOTE_SEPARATOR: Final[str] = "=" * 70
# SHA-256 of each text an earlier version published, which is replaced when found as it was:
# 2026.1226.00. A published text that changes again adds its digest here.
_OLD_NOTE_DIGESTS: Final[frozenset[str]] = frozenset(
    {"6fd72df32abe516d31e1eb0cc62344ca88aa8bb9e70dbc1b3832dbb4da3d3188"}
)
# Well above any text written here: a larger file is not one of them, and is not read.
_NOTE_READ_BYTES: Final[int] = 64 * 1024
_LAST_FILENAME: Final[str] = "locked-copies.json"
# Above what the lock adds around the archive: the headers, the salt and the code.
_WRAPPER_BYTES: Final[int] = 1024
# The refusals that are about the place or the permission, not about the notes.
_NOT_ABOUT_THE_NOTES: Final[frozenset[str]] = frozenset(
    {
        "backup.error.read_only",
        "backup.error.outside_allowed_roots",
        "backup.error.inside_vault",
    }
)
_FULL_WINERRORS: Final[frozenset[int]] = frozenset({39, 112})
# The room the temporary folder needs, in times the size of the files.
_ROOM_APART: Final[int] = 2
_ROOM_TOGETHER: Final[int] = 3
# How many names taken between the look and the rename are passed over.
_NAME_TRIES: Final[int] = 100


@dataclass(frozen=True, slots=True)
class LockedResult:
    """The copy that is at its place, and what the person must be told."""

    path: Path
    size: int
    files: int
    # ``(name, whether it is a folder)`` of what is not in the copy.
    missing: list[tuple[str, bool]]
    sheet: int
    # What was compared had been read from the disk itself.
    checked: bool
    # An assistant held the locks: its very last changes may be missing.
    in_use: bool
    # The text is beside the copy.
    text: bool
    # Write folders that are outside the folders of Datacron.
    outside: list[Path]
    created: datetime
    # The journal of the notes is damaged: it is in the copy, which does not count.
    damaged_journal: bool = False
    # The folders of this computer that the copy holds files of.
    folders: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class LastCopy:
    """What is remembered of the last locked copy of a vault. Nothing of it is secret."""

    created: datetime
    folder: Path
    name: str
    sheet: int


class _ArchiveUnreadError(Exception):
    """The archive in the temporary folder of this computer could not be read."""


class _Digesting:
    """The archive being locked, whose digest is that of what the lock really read."""

    def __init__(self, stream: IO[bytes]) -> None:
        self._stream = stream
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        try:
            data = self._stream.read(size)
        except OSError as exc:
            raise _ArchiveUnreadError from exc
        self.digest.update(data)
        return data


def _free_name(folder: Path, name: str) -> Path:
    stem, suffix = os.path.splitext(name)
    target, number = folder / name, 1
    while os.path.lexists(openable_path(target)):
        number += 1
        target = folder / f"{stem} ({number}){suffix}"
    return target


def _rename_new(partial: Path, target: Path) -> None:
    """Rename to a name that holds nothing; ``FileExistsError`` when something is there."""
    system: str = sys.platform
    source, named = openable_path(partial), openable_path(target)
    if system == "win32":  # its rename never replaces
        with_windows_retry(lambda: os.rename(source, named), path=target, action="publication")
        return
    try:
        os.link(source, named)
    except FileExistsError:
        raise
    except OSError:
        # A disk without hard links: the look and the rename are as close as they can be.
        if os.path.lexists(named):
            raise FileExistsError(errno.EEXIST, "taken", str(target)) from None
        os.replace(source, named)
        return
    with suppress(OSError):  # what stays is removed by a later copy
        source.unlink()


def _give_name(partial: Path, folder: Path, name: str) -> Path:
    """Give ``partial`` the first free name, never that of a file that is there."""
    for _ in range(_NAME_TRIES - 1):
        target = _free_name(folder, name)
        with suppress(FileExistsError):
            _rename_new(partial, target)
            return target
    target = _free_name(folder, name)
    _rename_new(partial, target)
    return target


def _flush_published(target: Path) -> None:
    """Flush the copy under its final name; remove it when that truly fails.

    Its bytes were flushed and read back before the rename. A sync client or a scanner
    that only keeps it open is therefore no reason to lose it.
    """
    system: str = sys.platform
    try:
        with_windows_retry(bound(flush_file, target), path=target, action="flush of the copy")
    except OSError as exc:
        if not (system == "win32" and isinstance(exc, PermissionError)):
            with suppress(OSError):  # it must not hide what failed
                openable_path(target).unlink()
            raise
        _LOGGER.warning(
            "The copy is held by another program, not flushed again: %s",
            strip_prefix_from_error(exc),
        )


def _says_full(failure: BaseException) -> bool:
    cause: BaseException | None = failure
    while cause is not None:
        if isinstance(cause, OSError) and (
            cause.errno == errno.ENOSPC or getattr(cause, "winerror", None) in _FULL_WINERRORS
        ):
            return True
        cause = cause.__cause__ or cause.__context__
    return False


class _Making:
    """One locked copy under way."""

    def __init__(
        self,
        folder: Path,
        vault: Path,
        memory: Path | None,
        settings: Settings,
        *,
        phrase: Phrase,
        system: str,
        locale: str,
        progress: copying.Progress,
        created: datetime,
    ) -> None:
        self.folder = folder
        self.vault = vault
        self.memory = memory
        self.settings = settings
        self.phrase = phrase
        self.system = system
        self.locale = locale
        self.progress = progress
        self.created = created
        self.sheet = 0
        # How far the copy went, which tells what a failure is about.
        self.ready = False
        self.writing = False
        self.sealed = False
        self.made_folder = False
        self.partial: Path | None = None
        self.target: Path | None = None
        self.size = 0
        self.checked = False
        self.manifest: Manifest | None = None
        self.sources: VaultSources | None = None
        self.outside: list[Path] = []
        self.watch = Watch(
            check=progress.check,
            on_file=progress.files,
            on_pack=progress.amount,
            lock_wait_seconds=copying._LOCK_WAIT_SECONDS,
        )

    def run(self) -> None:
        self.progress.step("preparing")
        self.progress.check()
        self.sheet = sheet_number(self.phrase)
        if not openable_path(self.folder).is_dir():
            # One level only: a parent that is gone is never made again.
            openable_path(self.folder).mkdir()
            self.made_folder = True
        self.ready = True
        remove_partial_copies(extended_length_path(self.folder), LOCKED_NAMES)
        present, missing = copying._plain_roots(self.vault, self.memory)
        if not present:
            raise copying.CopyRefusedError("no_folder")
        if missing:
            raise BackupError("backup.error.vault_missing", path=missing[0][0])
        self.sources, notices = discover_sources(self.vault, self.memory, self.settings)
        self.outside = [
            Path(str(notice.params["path"]))
            for notice in notices
            if notice.key == "backup.notice.write_folder_outside"
        ]
        # Refused before anything is written there.
        ensure_writable(self.settings)
        export_target(_free_name(self.folder, self._name()), self.sources)
        self._try_the_place()
        export_archive(
            _free_name(self.folder, self._name()),
            self.sources,
            self.settings,
            include_history=True,
            include_documents=True,
            on_phase=self._phase,
            watch=self.watch,
            publish=self._publish,
        )

    def _try_the_place(self) -> None:
        """Write and remove a file of ours: a place that takes none is said at once."""
        probe = openable_path(self.folder / f".{self._name()}.{uuid4().hex}.partial")
        self.writing = True
        try:
            probe.open("xb").close()
        finally:
            with suppress(OSError):
                probe.unlink(missing_ok=True)
        self.writing = False

    def _name(self) -> str:
        date = f"{self.created.astimezone():%Y-%m-%d-%Hh%M}"
        return t("backup.locked.file_name", locale=self.locale, date=date, sheet=self.sheet)

    def _phase(self, name: str) -> None:
        self.progress.step("packing" if name in {"writing", "checking"} else "preparing")

    def _publish(self, built: Path, _target: Path) -> None:
        """Write the archive through the lock, prove it, then give it its name."""
        # Read now: once the copy has its name, nothing may be left that can fail.
        self.manifest, _names = read_manifest(built)
        size = built.stat().st_size
        self.writing = True
        self.progress.step("writing")
        self.progress.amount(0, size)
        self._refuse_without_room(size + _WRAPPER_BYTES)
        partial = self.folder / f".{self._name()}.{uuid4().hex}.partial"
        inner = t("backup.locked.inner_name", locale=self.locale)
        try:
            source = built.open("rb")
        except OSError as exc:
            raise _ArchiveUnreadError from exc
        with source, openable_path(partial).open("xb") as stream:
            self.partial = partial
            reading = _Digesting(source)
            sink = copying._Sink(
                stream,
                fat=destinations.limits_file_size(self.folder, self.system),
                progress=self.progress,
            )
            sent = lock(
                cast("IO[bytes]", reading),
                size,
                cast("IO[bytes]", sink),
                self.phrase,
                inner_name=inner,
                written=self.created,
                sheet=self.sheet,
                after=lambda done: self.progress.amount(done, size),
            )
            sink.flush_to_disk()
        self.size = sink.size
        self._prove_content(partial, size, reading.digest.digest())
        watch = Watch(
            check=self.progress.check, on_read=lambda done: self._read(2 * size + done, size)
        )
        read, watch.from_disk = device_digest(partial, watch.on_read)
        if read != sent:
            raise BackupError("backup.error.content_differs", path=str(self.folder))
        self.target = _give_name(partial, self.folder, self._name())
        _flush_published(self.target)
        durable_flush_directory(openable_path(self.folder))
        self.progress.sealed()
        self.sealed = True
        self.checked = watch.from_disk

    def _refuse_without_room(self, needed: int) -> None:
        limited = destinations.limits_file_size(self.folder, self.system)
        if limited and needed > copying._FAT_LIMIT:
            raise copying.CopyRefusedError("fat32", needed=needed)
        free = shutil.disk_usage(openable_path(self.folder)).free
        if needed + copying._SPARE_BYTES > free:
            raise copying.CopyRefusedError("full", needed=needed, free=free)

    def _read(self, done: int, size: int) -> None:
        """Follow the readings of the check: the content, its code, then the file itself.

        They are told as one reading of the copy: more bytes than it has would read as a
        mistake. The share done, and so the time left, stays the same.
        """
        self.progress.amount(done * self.size // (2 * size + self.size), self.size)
        self.progress.check()

    def _prove_content(self, partial: Path, size: int, digest: bytes) -> None:
        """Open what was just written with the words and compare it with the archive."""
        self.progress.step("checking")
        read = hashlib.sha256()
        done = 0
        with opened(openable_path(partial), self.phrase) as view:
            while chunk := view.read(CHUNK_BYTES):
                read.update(chunk)
                done += len(chunk)
                self._read(done, size)
            if done != size or read.digest() != digest:
                raise BackupError("backup.error.content_differs", path=str(partial.parent))
            # The code at the end, without which Datacron would later refuse the copy.
            view.prove(lambda proven: self._read(size + proven, size))

    # A failure

    def clean(self) -> str:
        """Remove what this run wrote; say ``nothing`` or ``partial`` for what stays."""
        if self.partial is not None:
            with suppress(OSError):
                openable_path(self.partial).unlink(missing_ok=True)
        left = "nothing"
        if self.partial is not None:
            try:
                held = set(os.listdir(openable_path(self.folder)))
            except OSError:
                left = "partial"
            else:
                ours = {self.partial.name}
                if self.target is not None:  # named by this run, and no other's
                    ours.add(self.target.name)
                if held & ours:
                    left = "partial"
        if self.made_folder:
            with suppress(OSError):  # it refuses a folder that holds anything
                openable_path(self.folder).rmdir()
        return left

    def _reason(self, exc: Exception) -> str:
        """Name what stopped the copy, from how far it had gone."""
        folder = openable_path(self.folder)
        if not self.ready:
            reason = copying.failure_reason(exc, folder.parent)
        elif isinstance(exc, _ArchiveUnreadError):
            reason = "other"  # about this computer: another place would not help
        elif isinstance(exc, copying.CopyRefusedError):
            reason = exc.reason
        elif self.writing:
            reason = (
                "differs"
                if isinstance(exc, LockedCopyError)
                else copying.failure_reason(exc, folder)
            )
        elif copying.failure_reason(exc, folder) == "gone":
            reason = "gone"
        elif _says_full(exc):
            reason = "full"
        elif isinstance(exc, BackupError) and exc.key in _NOT_ABOUT_THE_NOTES:
            reason = "other"
        else:
            reason = "refused"
        return reason

    def failure(self, exc: Exception) -> copying.CopyFailedError:
        needed = free = 0
        where = ""
        reason = self._reason(exc)
        if isinstance(exc, copying.CopyRefusedError):
            needed, free = exc.needed, exc.free
        if reason == "full":
            temporary = Path(tempfile.gettempdir())
            together = destinations.same_volume(self.folder, temporary)
            where = "place" if self.writing and not together else "computer"
            if not self.writing:
                times = _ROOM_TOGETHER if together else _ROOM_APART
                with suppress(OSError):
                    needed = times * copying.measure(self.vault, self.memory)[1]
                    free = shutil.disk_usage(temporary).free
        elif reason == "fat32":
            where = "place"
        if isinstance(exc, _ArchiveUnreadError):
            exc = cast("Exception", exc.__cause__)
        _LOGGER.warning("Locked copy failed (%s): %s", reason, strip_prefix_from_error(exc))
        left = self.clean()
        if reason == "gone" and self.partial is not None:
            left = "partial"  # what is on a disk that left cannot be seen
        return copying.CopyFailedError(
            reason,
            left=left,
            detail=copying._detail_of(exc, self.locale),
            needed=needed,
            free=free,
            where=where,
        )

    # The end

    def result(self) -> LockedResult:
        """Return what the sealed copy holds, after leaving the text beside it."""
        # A sealed copy has all three: they are set before it gets its name.
        manifest = cast("Manifest", self.manifest)
        sources = cast("VaultSources", self.sources)
        self.progress.step("finishing")
        return LockedResult(
            path=cast("Path", self.target),
            size=self.size,
            files=len(manifest.files),
            missing=copying._listed_missing(manifest, sources),
            sheet=self.sheet,
            checked=self.checked,
            in_use=self.watch.unlocked,
            text=_leave_note(self.folder),
            outside=self.outside,
            created=self.created,
            damaged_journal=copying._damaged_journal(manifest),
            folders=copying._held_folders(manifest, sources),
        )


def make_locked_copy(
    folder: Path,
    vault: Path,
    memory: Path | None,
    settings: Settings,
    *,
    phrase: Phrase,
    system: str,
    locale: str,
    progress: copying.Progress,
    created: datetime,
) -> LockedResult:
    """Make one locked copy of everything in ``folder``, created when only it is missing.

    ``system`` is the file system of ``folder``, empty when unknown. Raises
    :class:`~datacron.backup.emergency.CopyStoppedError` or
    :class:`~datacron.backup.emergency.CopyFailedError`, after removing what this run
    wrote. A copy that reached its final name is never removed.
    """
    making = _Making(
        folder,
        vault,
        memory,
        settings,
        phrase=phrase,
        system=system,
        locale=locale,
        progress=progress,
        created=created,
    )
    try:
        making.run()
    except copying.CopyStoppedError as exc:
        exc.left = making.clean()
        raise
    except Exception as exc:
        if not making.sealed:
            raise making.failure(exc) from exc
        _LOGGER.warning(
            "The locked copy is made; tidying up failed: %s", strip_prefix_from_error(exc)
        )
    return making.result()


def _note() -> bytes:
    """Return the text left beside the copies: no words, no path."""
    texts = [
        "\n\n".join(t(f"backup.locked.{key}", locale=language) for key in _NOTE_KEYS)
        for language in _NOTE_LANGUAGES
    ]
    text = f"\n\n{_NOTE_SEPARATOR}\n\n".join(texts) + "\n"
    return "\r\n".join(text.split("\n")).encode("utf-8-sig")


def _is_old_note(path: Path) -> bool:
    """Whether ``path`` is a plain file holding, byte for byte, an earlier published text."""
    status = os.lstat(path)
    if not stat.S_ISREG(status.st_mode) or cloud_only(status):
        return False
    if status.st_size > _NOTE_READ_BYTES:
        return False
    with path.open("rb") as stream:
        held = stream.read(_NOTE_READ_BYTES)
    return sha256_bytes(held) in _OLD_NOTE_DIGESTS


def _leave_note(folder: Path) -> bool:
    """Leave the text once per folder, or bring an untouched old one up to date.

    Say whether a text is there, whichever it is.
    """
    there = os.path.lexists(openable_path(folder / NOTE_NAME))
    try:
        if not there:
            copying._write_text(extended_length_path(folder), _note(), NOTE_NAME)
            durable_flush_directory(openable_path(folder))
        elif _is_old_note(openable_path(folder / NOTE_NAME)):
            # Written beside, then renamed over: the old text stays until the new one is whole.
            atomic_durable_write(extended_length_path(folder) / NOTE_NAME, _note())
    except OSError as exc:
        _LOGGER.warning("The text could not be written: %s", strip_prefix_from_error(exc))
        return there
    return True


# The last copy of each vault


def _last_path() -> Path:
    return backup_config_path().with_name(_LAST_FILENAME)


def _read_last() -> dict[str, object]:
    """Return every remembered copy; a file that cannot be read holds none."""
    try:
        held = json.loads(_last_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return held if isinstance(held, dict) else {}


def last_copy(memory_base: Path) -> LastCopy | None:
    """Return the last locked copy made of this vault, when one is remembered."""
    row = _read_last().get(profile_key(memory_base))
    if not isinstance(row, dict):
        return None
    created, folder, name, sheet = (row.get(key) for key in ("created", "folder", "name", "sheet"))
    if not (
        isinstance(created, str)
        and isinstance(folder, str)
        and isinstance(name, str)
        and type(sheet) is int
    ):
        return None
    try:
        return LastCopy(datetime.fromisoformat(created), Path(folder), name, sheet)
    except ValueError:
        return None


def remember(memory_base: Path, result: LockedResult) -> None:
    """Remember where the copy of this vault is. It only helps: it never raises ``OSError``."""
    held = _read_last()
    held[profile_key(memory_base)] = {
        "created": result.created.isoformat(timespec="seconds"),
        "folder": str(result.path.parent),
        "name": result.path.name,
        "sheet": result.sheet,
    }
    try:
        path = _last_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        created = not path.exists()
        atomic_durable_write(path, json.dumps(held, indent=1).encode("utf-8"))
        if created:
            make_private(path)
    except OSError as exc:
        _LOGGER.warning("The last copy could not be remembered: %s", strip_prefix_from_error(exc))
