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
"""The emergency copy: everything on a stick or disk, for someone who has to leave.

One principle settles the doubts: a copy that is less than perfect and says so beats no
copy. Nothing that is only a courtesy may delay, block or fail the copy of the files.

The copy is an archive of :mod:`datacron.backup.runner`, in a new folder of the disk,
with the installer when this computer has it and a short text. When Datacron refuses the
vault, the same folder receives a plain ZIP of every file that can be read. Nothing that
was on the disk is touched, and no setting of the regular backups changes.
"""

from __future__ import annotations

import errno
import hashlib
import math
import os
import shutil
import stat
import sys
import tempfile
import time
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import IO, Any, Final, Protocol, cast
from uuid import uuid4

from datacron import __version__
from datacron.backup import BackupError, printable
from datacron.backup.archive import (
    MAX_ENTRY_NAME_BYTES,
    SHORTENED_LIST_NAME,
    Manifest,
    Watch,
    publish_partial,
    read_manifest,
    shortened_list,
    shortened_names,
    validate_entry_path,
)
from datacron.backup.counted_copy import folders_with_files
from datacron.backup.destinations import FAT_SYSTEMS, bounded_look
from datacron.backup.device import CHUNK_BYTES, FLUSH_EVERY_BYTES, device_digest, flush_file
from datacron.backup.layout import (
    DOCS_ROLE,
    MEMORY_ROLE,
    REASON_DAMAGED_JOURNAL,
    REASON_EMPTIED_MEMORY,
    REASON_EMPTY_FOLDER,
    REASON_MISSING_FOLDER,
    REASON_UNSAFE_NAME,
    VaultSources,
    discover_sources,
)
from datacron.backup.runner import KIND_DESTINATION, export_archive
from datacron.backup.settings import BackupProfile
from datacron.core.config import SIDECAR_DIR_NAME, Settings
from datacron.core.durability import durable_flush_directory, replace_with_windows_retry
from datacron.core.logger import get_logger
from datacron.core.paths import (
    extended_length_path,
    is_link_stat,
    openable_path,
    strip_extended_length_prefix,
    strip_prefix_from_error,
)
from datacron.i18n import t

__all__ = [
    "ARCHIVE_NAME",
    "ASIDE_STEP",
    "INSTALLER_NAME",
    "PLAIN_NAME",
    "README_NAME",
    "UNREAD_LIST_NAME",
    "CopyFailedError",
    "CopyRefusedError",
    "CopyResult",
    "CopyStoppedError",
    "Progress",
    "UsualBackup",
    "as_row",
    "failure_reason",
    "installer_here",
    "make_copy",
    "measure",
    "minutes",
    "new_folder",
    "readme",
    "temporary_room",
    "usual_backup_on",
]

_LOGGER = get_logger(__name__)

ARCHIVE_NAME: Final[str] = "Datacron-copy.zip"
PLAIN_NAME: Final[str] = "Datacron-files.zip"
INSTALLER_NAME: Final[str] = "Datacron-Setup.exe"
README_NAME: Final[str] = "LISEZ-MOI - READ ME.txt"
# Inside a plain ZIP, the list of what could not be read.
UNREAD_LIST_NAME: Final[str] = "NON-LUS_NOT-READ.txt"
_RELEASES_ADDRESS: Final[str] = "https://github.com/VBlackJack/datacron/releases/latest"
_FAT_LIMIT: Final[int] = 4 * 1024**3 - 1
# Left free beside what is written: the text, and the tables of the file system.
_SPARE_BYTES: Final[int] = 64 * 1024
# How long the writer locks are tried for before the last pass is made without them.
_LOCK_WAIT_SECONDS: Final[float] = 10.0
_PARTIAL_SUFFIX: Final[str] = ".partial"
# The step of the files put beside a finished copy: the only one a person may still stop.
ASIDE_STEP: Final[str] = "aside"
_GONE_LOOK_SECONDS: Final[float] = 3.0
_LANGUAGES: Final[tuple[str, ...]] = ("fr", "en")
_SEPARATOR: Final[str] = "=" * 70
# The new folders of the command for macOS and Linux, where the shell expands ``~``.
_NOTES_FOLDER: Final[str] = "~/Datacron/notes"
_MEMORY_FOLDER: Final[str] = "~/Datacron/memory"
# How many of the names that are not in the copy the text on the disk gives.
_MISSING_NAMED: Final[int] = 20
# The duration said before the start: reading this computer, writing the disk, reading it.
_GATHER_BYTES_PER_SECOND: Final[int] = 16 * 1024**2
_SLOW_WRITE_BYTES_PER_SECOND: Final[int] = 4 * 1024**2
_READ_BYTES_PER_SECOND: Final[int] = 16 * 1024**2
_SECONDS_PER_MINUTE: Final[int] = 60
# Refusals that a plain ZIP must not get around.
_FINAL_REFUSALS: Final[frozenset[str]] = frozenset(
    {"backup.error.read_only", "backup.error.outside_allowed_roots"}
)
_MISSING_FOLDER_REASONS: Final[frozenset[str]] = frozenset(
    {REASON_MISSING_FOLDER, REASON_EMPTY_FOLDER, REASON_EMPTIED_MEMORY}
)
# Machine state of the sidecar: held open by the programs running, and nobody's file.
_LOCKS_FOLDER: Final[tuple[str, str]] = (SIDECAR_DIR_NAME, "locks")
_WINDOWS_FORBIDDEN: Final[frozenset[str]] = frozenset('<>:"/\\|?*')
_MAX_PART_BYTES: Final[int] = 255
_PART_MARK_CHARS: Final[int] = 8
_MIN_ZIP_YEAR: Final[int] = 1980
_MAX_ZIP_YEAR: Final[int] = 2107
# Above this, a member needs the 64-bit fields before its size is certain.
_ZIP64_ABOVE_BYTES: Final[int] = 1024**3
# Windows errors of a write that was refused, and what each one means to the person.
_WINERRORS: Final[Mapping[int, str]] = {
    5: "denied",
    19: "protected",
    39: "full",
    112: "full",
    223: "fat32",
}
_ERRNOS: Final[Mapping[int, str]] = {
    errno.EROFS: "protected",
    errno.ENOSPC: "full",
    errno.EFBIG: "fat32",
    errno.EACCES: "denied",
    errno.EPERM: "denied",
}


class CopyStoppedError(Exception):
    """The person stopped the copy. Not an ``OSError``: nothing below swallows it."""

    # ``nothing`` or ``folder``: whether something of the copy stays on the disk.
    left: str = ""


class CopyRefusedError(Exception):
    """The disk cannot receive what is about to be written."""

    def __init__(self, reason: str, *, needed: int = 0, free: int = 0) -> None:
        super().__init__(reason)
        self.reason = reason
        self.needed = needed
        self.free = free


class CopyFailedError(Exception):
    """The copy did not finish; ``left`` says whether something of it is on the disk."""

    def __init__(
        self,
        reason: str,
        *,
        left: str,
        detail: str = "",
        needed: int = 0,
        free: int = 0,
        where: str = "",
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.left = left
        self.detail = detail
        self.needed = needed
        self.free = free
        # For a lack of room: ``computer`` or ``place``; a locked copy tells them apart.
        self.where = where


class Progress(Protocol):
    """Who follows a copy."""

    def check(self) -> None:
        """Raise :class:`CopyStoppedError` when the person asked to stop."""

    def step(self, name: str) -> None:
        """Enter ``preparing``, ``packing``, ``writing``, ``checking``, ``finishing``, ``aside``."""

    def amount(self, done: int, total: int) -> None:
        """Bytes packed, written or read back in this step, out of ``total``."""

    def files(self, count: int) -> None:
        """Files gathered so far."""

    def sealed(self) -> None:
        """The copy has its final name: it can no longer be stopped."""


@dataclass(slots=True)
class CopyResult:
    """What is on the disk, and what the person must be told."""

    folder: Path
    archive: str = ARCHIVE_NAME
    # Datacron refused the vault: every readable file, in a plain ZIP.
    plain: bool = False
    # What was compared had been read from the disk itself.
    checked: bool = False
    # An assistant held the locks: its very last changes may be missing.
    unlocked: bool = False
    installer: bool = False
    text: bool = False
    files: int = 0
    size: int = 0
    # ``(name, whether it is a folder)`` of what is not in the copy.
    missing: list[tuple[str, bool]] = field(default_factory=list)
    # Write folders that are outside the folders of Datacron.
    outside: list[str] = field(default_factory=list)
    # Why Datacron could not make its usual copy, for the details.
    detail: str = ""
    # Files put in a ZIP beside the usual copy, which cannot take their names.
    aside: int = 0
    # The person stopped that ZIP: the copy is finished, without those files.
    aside_stopped: bool = False
    # The folders inside the copy, and those of this computer they were taken from.
    roles: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    # The journal of the notes is damaged: it is in the copy, which does not count.
    damaged_journal: bool = False
    # The folders of this computer that the copy holds files of.
    folders: frozenset[str] = frozenset()


def new_folder(root: Path, now: datetime) -> Path:
    """Create a folder of this copy at the root of the disk, never one that is there."""
    name = f"Datacron {now:%Y-%m-%d %Hh%M}"
    number = 1
    while True:
        folder = root / (name if number == 1 else f"{name} ({number})")
        try:
            folder.mkdir()
        except FileExistsError:
            number += 1
            continue
        return folder


def installer_here() -> Path | None:
    """Return the installer kept beside the program, when this computer has it."""
    if not getattr(sys, "frozen", False):
        return None
    installer = Path(sys.executable).with_name(INSTALLER_NAME)
    return installer if installer.is_file() else None


def _root_answers(root: Path) -> bool:
    return bool(bounded_look(("disk_root", str(root)), root.is_dir, seconds=_GONE_LOOK_SECONDS))


def _folder_listed(folder: Path) -> bool:
    try:
        return folder.name in os.listdir(folder.parent)
    except OSError:
        return True  # it cannot be told: the person is warned


def failure_reason(failure: BaseException, folder: Path) -> str:
    """Name what stopped a write on the disk.

    The folder is looked for first: Windows gives very different codes for a disk that
    was pulled out.
    """
    if isinstance(failure, CopyRefusedError):
        return failure.reason
    if isinstance(failure, BackupError) and failure.key == "backup.error.content_differs":
        return "differs"
    look = bounded_look(("copy_folder", str(folder)), folder.is_dir, seconds=_GONE_LOOK_SECONDS)
    if not look:
        return "gone"
    cause: BaseException | None = failure
    while cause is not None:
        if isinstance(cause, OSError):
            number = getattr(cause, "winerror", None)
            if number is not None and number in _WINERRORS:
                return _WINERRORS[number]
            return _ERRNOS.get(cause.errno or 0, "disk")
        cause = cause.__cause__
    return "other"


def _detail_of(failure: BaseException, locale: str) -> str:
    if isinstance(failure, BackupError):
        return t(failure.key, locale=locale, **failure.params)
    return strip_prefix_from_error(failure)


# The plain ZIP


class _Sink:
    """The partial file of a plain ZIP, written in order so that it can be compared after.

    It has no ``tell`` nor ``seek``, which makes ``zipfile`` write it in one pass. Once a
    write failed, the rest is dropped: closing the ZIP must not fail a second time.
    """

    def __init__(self, stream: IO[bytes], *, fat: bool, progress: Progress) -> None:
        self._stream = stream
        self._fat = fat
        self._progress = progress
        self._dead = False
        self._flushed = 0
        self.size = 0
        self.digest = hashlib.sha256()

    def write(self, data: bytes) -> int:
        if self._dead:
            return len(data)
        try:
            if self._fat and self.size + len(data) > _FAT_LIMIT:
                raise CopyRefusedError("fat32", needed=self.size + len(data))
            self._stream.write(data)
            self.digest.update(data)
            self.size += len(data)
            if self.size - self._flushed >= FLUSH_EVERY_BYTES:
                self.flush_to_disk()
            self._progress.check()
        except BaseException:
            self._dead = True
            raise
        return len(data)

    def flush(self) -> None:
        if not self._dead:
            self._stream.flush()

    def flush_to_disk(self) -> None:
        self._stream.flush()
        os.fsync(self._stream.fileno())
        self._flushed = self.size


@dataclass(slots=True)
class _Found:
    name: str
    path: Path
    size: int
    mtime: float


def _walk_plain(
    roots: Sequence[tuple[str, Path]], missing: list[tuple[str, bool]]
) -> Iterator[_Found]:
    """Yield every file of the folders; say in ``missing`` what cannot be listed.

    The folders are given as they are opened, see :func:`_openable_roots`.
    """
    seen: set[str] = set()
    every = {os.path.normcase(folder) for _role, folder in roots}
    for role, root in roots:
        pending: list[tuple[Path, tuple[str, ...]]] = [(root, (role,))]
        while pending:
            current, parts = pending.pop()
            key = os.path.normcase(current)
            # One folder may hold another: each file is taken once.
            if key in seen or (current != root and key in every):
                continue
            seen.add(key)
            try:
                with os.scandir(current) as scan:
                    entries = sorted(scan, key=lambda entry: entry.name)
            except OSError:
                missing.append(("/".join(parts), True))
                continue
            for entry in entries:
                below = (*parts, entry.name)
                try:
                    status = entry.stat(follow_symlinks=False)
                except OSError:
                    missing.append(("/".join(below), False))
                    continue
                folder = stat.S_ISDIR(status.st_mode)
                if is_link_stat(status):
                    missing.append(("/".join(below), folder))
                elif folder:
                    if below[1:] != _LOCKS_FOLDER:
                        pending.append((current / entry.name, below))
                elif stat.S_ISREG(status.st_mode):
                    yield _Found(
                        "/".join(below), current / entry.name, status.st_size, status.st_mtime
                    )


def _openable_roots(roots: Sequence[tuple[str, Path]]) -> list[tuple[str, Path]]:
    """Return the folders in the form under which Windows keeps every name as it is.

    By its plain path, a name that ends with a space or a dot opens its neighbour. Only
    the folder is converted: converting a name below it would cut that last character.
    """
    return [(role, extended_length_path(folder)) for role, folder in roots]


def _found_under(name: str, path: Path, missing: list[tuple[str, bool]]) -> list[_Found] | None:
    """Return the files of one entry that was refused; ``None`` when it cannot be taken."""
    try:
        status = os.lstat(path)
    except OSError:
        return None
    if is_link_stat(status):
        return None
    if stat.S_ISDIR(status.st_mode):
        return list(_walk_plain([(name, path)], missing))
    if stat.S_ISREG(status.st_mode):
        return [_Found(name, path, status.st_size, status.st_mtime)]
    return None


def _safe_part(part: str) -> str:
    """Return a name part that Windows can write, keeping what it can of ``part``."""
    kept = "".join(
        "_" if c in _WINDOWS_FORBIDDEN or unicodedata.category(c) in {"Cc", "Cs"} else c
        for c in part
    ).rstrip(". ")
    if not kept:
        kept = "_"
    try:
        validate_entry_path(kept)
    except BackupError:
        if len(kept.encode("utf-8")) <= _MAX_PART_BYTES:
            kept = f"_{kept}"  # a name Windows reserves
    encoded = kept.encode("utf-8")
    if len(encoded) <= _MAX_PART_BYTES:
        return kept
    mark = hashlib.sha256(part.encode("utf-8", "surrogatepass")).hexdigest()[:_PART_MARK_CHARS]
    suffix = PurePosixPath(kept).suffix
    if len(suffix.encode("utf-8")) > _PART_MARK_CHARS * 2:
        suffix = ""
    end = f" ({mark}){suffix}"
    head = encoded[: _MAX_PART_BYTES - len(end.encode("utf-8"))].decode("utf-8", "ignore")
    return f"{head.rstrip(' .')}{end}"


def _plain_names(names: Sequence[str]) -> dict[str, str]:
    """Return the entry name of every file: safe for Windows and short enough to show."""
    safe: dict[str, str] = {}
    taken: set[str] = set()
    cleaned = {name: "/".join(_safe_part(part) for part in name.split("/")) for name in names}
    # Those that keep their name come first: a changed one never takes it from them.
    for name in sorted(names, key=lambda item: cleaned[item] != item):
        candidate = cleaned[name]
        number = 1
        unique = candidate
        while unique.casefold() in taken and candidate != name:
            number += 1
            path = PurePosixPath(candidate)
            unique = str(path.with_name(f"{path.stem} ({number}){path.suffix}"))
        taken.add(unique.casefold())
        safe[name] = unique
    short = shortened_names(safe.values())
    return {name: short.get(value, value) for name, value in safe.items()}


def _zip_entry(name: str, mtime: float) -> zipfile.ZipInfo:
    try:
        moment = time.localtime(mtime)
    except (OverflowError, OSError, ValueError):
        moment = time.localtime(0)
    year = min(max(moment.tm_year, _MIN_ZIP_YEAR), _MAX_ZIP_YEAR)
    info = zipfile.ZipInfo(
        name,
        date_time=(year, moment.tm_mon, moment.tm_mday, moment.tm_hour, moment.tm_min, 0),
    )
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def _source_chunks(path: Path) -> Iterator[bytes]:
    # As the walk found it: any conversion here could cut the end of a name.
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_BYTES):
            yield chunk


def _unread_list(missing: Sequence[tuple[str, bool]]) -> bytes:
    lines: list[str] = []
    for locale in _LANGUAGES:
        lines += [t("backup.emergency.unread_intro", locale=locale), ""]
        folder = t("backup.emergency.unread_folder", locale=locale)
        for name, is_dir in missing:
            lines.append(f"{printable(name)} ({folder})" if is_dir else printable(name))
        lines.append("")
    return "\r\n".join(lines).encode("utf-8-sig")


def _add_list(archive: zipfile.ZipFile, name: str, build: Callable[[], bytes]) -> None:
    """Add a list that only helps a person: failing to make it never fails the ZIP."""
    try:
        content = build()
    except Exception as exc:  # whatever it is, the files are already in the ZIP
        _LOGGER.warning("A list could not be made: %s", type(exc).__name__)
        return
    archive.writestr(_zip_entry(name, time.time()), content)


def _pack_plain(
    sink: _Sink,
    found: Sequence[_Found],
    missing: list[tuple[str, bool]],
    progress: Progress,
) -> int:
    """Write ``found`` as a ZIP; say in ``missing`` what fails. Return the files held."""
    names = _plain_names([item.name for item in found])
    total = sum(item.size for item in found)
    done = count = 0
    progress.amount(0, total)
    with zipfile.ZipFile(cast("IO[bytes]", sink), "w") as archive:
        for item in found:
            progress.check()
            chunks = _source_chunks(item.path)
            try:
                chunk = next(chunks, b"")
            except OSError:
                missing.append((item.name, False))
                continue
            info = _zip_entry(names[item.name], item.mtime)
            with archive.open(info, "w", force_zip64=item.size > _ZIP64_ABOVE_BYTES) as member:
                while chunk:
                    member.write(chunk)
                    done += len(chunk)
                    progress.amount(done, total)
                    try:
                        chunk = next(chunks, b"")
                    except OSError:
                        # What was read stays in the copy, and the file is named.
                        missing.append((item.name, False))
                        break
            count += 1
        renamed = {real: stored for real, stored in names.items() if real != stored}
        if renamed:
            _add_list(
                archive,
                SHORTENED_LIST_NAME,
                lambda: shortened_list(renamed, "backup.shortened_list.intro_plain"),
            )
        if missing:
            _add_list(archive, UNREAD_LIST_NAME, lambda: _unread_list(missing))
    return count


def _write_plain(
    target: Path,
    found: Sequence[_Found],
    missing: list[tuple[str, bool]],
    *,
    fat: bool,
    watch: Watch,
    progress: Progress,
) -> int:
    partial = target.with_name(f".{target.name}.{uuid4().hex}{_PARTIAL_SUFFIX}")
    progress.step("writing")
    try:
        with partial.open("xb") as stream:
            sink = _Sink(stream, fat=fat, progress=progress)
            count = _pack_plain(sink, found, missing, progress)
            sink.flush_to_disk()
        watch.on_read = lambda done: _read_back(progress, done, sink.size)
        publish_partial(partial, target, sink.digest.hexdigest(), watch)
    finally:
        with suppress(OSError):
            partial.unlink(missing_ok=True)
    return count


class _Quiet:
    """Follow the write made beside a sealed copy: its bytes are told, its step stays."""

    def __init__(self, progress: Progress) -> None:
        self._progress = progress

    def check(self) -> None:
        self._progress.check()

    def step(self, name: str) -> None:
        """Stay in the step of the copy."""

    def amount(self, done: int, total: int) -> None:
        self._progress.amount(done, total)

    def files(self, count: int) -> None:
        """Nothing is counted."""

    def sealed(self) -> None:
        """The copy is sealed already."""


def _read_back(progress: Progress, done: int, total: int) -> None:
    progress.step("checking")
    progress.amount(done, total)
    progress.check()


# The installer


def _copy_installer(source: Path, folder: Path, progress: Progress) -> str:
    """Put the installer in the folder; return its digest, or empty when it could not be."""
    partial = folder / f".{INSTALLER_NAME}{_PARTIAL_SUFFIX}"
    target = folder / INSTALLER_NAME
    digest = hashlib.sha256()
    try:
        with source.open("rb") as incoming, partial.open("xb") as stream:
            while chunk := incoming.read(CHUNK_BYTES):
                progress.check()
                progress.amount(0, 0)  # the disk is answering
                stream.write(chunk)
                digest.update(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        replace_with_windows_retry(partial, target)
        flush_file(target)
    except OSError as exc:
        _LOGGER.warning("The installer could not be copied: %s", strip_prefix_from_error(exc))
        _remove(partial)
        _remove(target)
        return ""
    return digest.hexdigest()


def _remove(path: Path) -> None:
    with suppress(OSError):
        path.unlink(missing_ok=True)


def _installer_sound(folder: Path, digest: str) -> bool:
    """Read the installer back after the copy: a later write may have landed on it."""
    try:
        sound = device_digest(folder / INSTALLER_NAME, lambda _done: None)[0] == digest
    except OSError:
        sound = False
    if not sound:
        _remove(folder / INSTALLER_NAME)
    return sound


# The text on the disk


def readme(
    *,
    locale: str,
    created: datetime,
    result: CopyResult,
    folders: Sequence[str],
    dual: bool,
    not_copied: Sequence[str],
) -> bytes:
    """Return the text left beside the copy, in the language of the panel first."""
    texts: list[str] = []
    languages = sorted(_LANGUAGES, key=lambda language: language != locale)
    for language in languages:

        def say(key: str, _language: str = language, **params: object) -> str:
            return t(f"backup.emergency.{key}", locale=_language, **params)

        held = ", ".join(f'"{role}"' for role in result.roles or [DOCS_ROLE])
        lines = [
            say("readme_title"),
            "",
            say(
                "readme_made",
                date=f"{created:%Y-%m-%d %H:%M}",
                version=__version__,
                file=result.archive,
            ),
            *(f"  {printable(folder)}" for folder in folders),
            "",
            say("readme_at_once_title"),
            "",
            say(
                "readme_plain" if result.plain else "readme_at_once",
                file=result.archive,
                folders=held,
            ),
            "",
            say("readme_open_to_all"),
        ]
        if result.missing:
            folder = say("unread_folder")
            lines += ["", say("readme_missing", count=len(result.missing))]
            lines += [
                f"  {printable(name)} ({folder})" if is_dir else f"  {printable(name)}"
                for name, is_dir in result.missing[:_MISSING_NAMED]
            ]
            more = len(result.missing) - _MISSING_NAMED
            if more > 0:
                lines.append(say("readme_missing_more", count=more))
        if result.aside:
            lines += ["", say("readme_aside", count=result.aside, file=PLAIN_NAME)]
        if not_copied:
            lines += ["", say("readme_not_copied")]
            lines += [f"  {printable(folder)}" for folder in not_copied]
        if result.plain:
            if result.installer:
                lines += ["", say("readme_plain_installer", installer=INSTALLER_NAME)]
        else:
            installer = say(
                "readme_installer" if result.installer else "readme_download",
                installer=INSTALLER_NAME,
                version=__version__,
                address=_RELEASES_ADDRESS,
            )
            lines += [
                "",
                say("readme_install_title"),
                "",
                say("readme_already"),
                installer,
                say("readme_finish"),
                say("readme_get"),
                say("readme_put"),
                say("readme_use"),
                "",
                say("readme_older"),
                "",
                say("readme_nothing_lost"),
            ]
        lines += ["", say("readme_other_system")]
        if not result.plain:
            command = f"datacron import {result.archive} --vault {_NOTES_FOLDER}"
            if dual:
                command += f" --memory-vault {_MEMORY_FOLDER}"
            lines += [say("readme_other_command"), "", f"    {command}"]
        texts.append("\n".join(lines))
    text = f"\n\n{_SEPARATOR}\n\n".join(texts) + "\n"
    return "\r\n".join(text.split("\n")).encode("utf-8-sig")


def _write_text(folder: Path, content: bytes, name: str = README_NAME) -> None:
    partial = folder / f".{name}{_PARTIAL_SUFFIX}"
    target = folder / name
    try:
        with partial.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        replace_with_windows_retry(partial, target)
        flush_file(target)
    finally:
        _remove(partial)


# The copy


def _listed_missing(manifest: Manifest, sources: VaultSources) -> list[tuple[str, bool]]:
    """Return what a verified archive says it does not hold."""
    roots = {MEMORY_ROLE: sources.memory_base, DOCS_ROLE: sources.vault_root}
    missing: list[tuple[str, bool]] = []
    for problem in manifest.problems:
        if problem.reason == REASON_DAMAGED_JOURNAL:
            continue  # it is in the archive
        folder = problem.reason in _MISSING_FOLDER_REASONS
        folder = folder or os.path.isdir(openable_path(roots[problem.role] / problem.path))
        missing.append((f"{problem.role}/{problem.path}", folder))
    return missing


def _damaged_journal(manifest: Manifest) -> bool:
    return any(problem.reason == REASON_DAMAGED_JOURNAL for problem in manifest.problems)


def _held_folders(manifest: Manifest, sources: VaultSources) -> frozenset[str]:
    """Return the folders of this computer that a verified archive holds files of."""
    roots = {MEMORY_ROLE: sources.memory_base, DOCS_ROLE: sources.vault_root}
    return folders_with_files(((entry.role, entry.path) for entry in manifest.files), roots)


def _plain_roots(
    vault: Path, memory: Path | None, extra: tuple[str, Path] | None = None
) -> tuple[list[tuple[str, Path]], list[tuple[str, bool]]]:
    """Return the folders a plain ZIP takes, and those that are not there."""
    named = [(DOCS_ROLE, vault)]
    if memory is not None and memory != vault:
        named.append((MEMORY_ROLE, memory))
    if extra is not None and extra[1] not in {folder for _role, folder in named}:
        named.append(extra)
    roots: list[tuple[str, Path]] = []
    missing: list[tuple[str, bool]] = []
    for role, folder in named:
        if os.path.isdir(openable_path(folder)):
            roots.append((role, folder))
        else:
            missing.append((str(folder), True))
    return roots, missing


def _other_half(failure: BaseException) -> tuple[str, Path] | None:
    """Return the half of a pair that the panel does not know, with its role.

    It is returned even when its folder is not there, so that it is named as missing.
    """
    roles = {
        "backup.error.memory_vault_missing": MEMORY_ROLE,
        # The folder of the panel is then the memory: the documents get their own name.
        "backup.error.docs_vault_missing": f"{DOCS_ROLE}-2",
    }
    if isinstance(failure, BackupError) and failure.key in roles:
        other = str(failure.params.get("path", ""))
        if other:
            return roles[failure.key], Path(other)
    return None


class _Copy:
    """One copy under way, from the gathering to the reading back."""

    def __init__(
        self,
        folder: Path,
        settings: Settings,
        *,
        system: str,
        locale: str,
        progress: Progress,
    ) -> None:
        self.folder = folder
        self.settings = settings
        self.locale = locale
        self.progress = progress
        self.result = CopyResult(folder)
        self._fat = system.upper() in FAT_SYSTEMS
        self._installer = installer_here()
        # The digest of the installer once it is in the folder.
        self._installed = ""
        # The size of the archive, once it is about to be sent.
        self._sent = 0
        # Readable files whose name the usual copy cannot take, as they are opened.
        self._refused: list[tuple[str, Path]] = []
        # The folder of each role of the usual copy.
        self._roots: dict[str, Path] = {}
        self._watch = Watch(
            check=progress.check,
            on_send=self._on_send,
            on_sent=lambda done: progress.amount(done, self._sent),
            on_read=lambda done: _read_back(progress, done, self._sent),
            on_file=progress.files,
            on_pack=progress.amount,
            lock_wait_seconds=_LOCK_WAIT_SECONDS,
        )

    def _on_send(self, size: int) -> None:
        self._sent = size
        if self._fat and size > _FAT_LIMIT:
            raise CopyRefusedError("fat32", needed=size)
        free = shutil.disk_usage(self.folder).free
        if size + _SPARE_BYTES > free:
            raise CopyRefusedError("full", needed=size, free=free)
        self._put_installer(free - size)
        self.progress.step("writing")
        self.progress.amount(0, size)

    def _put_installer(self, room: int) -> None:
        """Put the installer first, when this computer has it and there is room for both."""
        if self._installer is None:
            return
        try:
            fits = self._installer.stat().st_size + _SPARE_BYTES <= room
        except OSError:
            return
        if fits:
            self.progress.step("writing")
            self._installed = _copy_installer(self._installer, self.folder, self.progress)

    def _phase(self, name: str) -> None:
        self.progress.step("packing" if name in {"writing", "checking"} else "preparing")

    def run(self, vault: Path, memory: Path | None) -> None:
        """Write the usual copy, or the plain one when Datacron refuses the vault."""
        self.progress.step("preparing")
        try:
            self._usual(vault, memory)
        except (CopyStoppedError, CopyRefusedError):
            raise
        except Exception as exc:
            # Once bytes go to the disk, what fails is the disk.
            final = isinstance(exc, BackupError) and exc.key in _FINAL_REFUSALS
            if self._sent or final:
                raise
            self._plain(vault, memory, exc)
        self.progress.sealed()
        self.progress.step("finishing")
        self.result.checked = self._watch.from_disk
        size = _reopen(self.folder / self.result.archive)
        self.result.size = size + self._put_aside()
        self.result.installer = bool(self._installed) and _installer_sound(
            self.folder, self._installed
        )

    def _usual(self, vault: Path, memory: Path | None) -> None:
        _present, missing = _plain_roots(vault, memory)
        if missing:
            raise BackupError("backup.error.vault_missing", path=missing[0][0])
        sources, notices = discover_sources(vault, memory, self.settings)
        self.result.outside = [
            str(notice.params["path"])
            for notice in notices
            if notice.key == "backup.notice.write_folder_outside"
        ]
        manifest, _notices, _left = export_archive(
            self.folder / ARCHIVE_NAME,
            sources,
            self.settings,
            include_history=True,
            include_documents=True,
            on_phase=self._phase,
            watch=self._watch,
        )
        self.result.files = len(manifest.files)
        self.result.missing = _listed_missing(manifest, sources)
        self.result.unlocked = self._watch.unlocked
        self.result.damaged_journal = _damaged_journal(manifest)
        self.result.folders = _held_folders(manifest, sources)
        self.result.roles = sorted({entry.role for entry in manifest.files})
        self.result.sources = [str(path) for path in (vault, memory) if path is not None]
        roots = {MEMORY_ROLE: sources.memory_base, DOCS_ROLE: sources.vault_root}
        self._roots = roots
        self._refused = [
            (
                f"{problem.role}/{problem.path}",
                extended_length_path(roots[problem.role]).joinpath(*problem.path.split("/")),
            )
            for problem in manifest.problems
            if problem.reason == REASON_UNSAFE_NAME
        ]

    def _aside_fits(self, found: Sequence[_Found]) -> bool:
        """Say whether these files can fit beside the copy, before compression."""
        total = sum(item.size for item in found)
        if self._fat and total > _FAT_LIMIT:
            return False
        try:
            return total + _SPARE_BYTES <= shutil.disk_usage(self.folder).free
        except OSError:
            return False

    def _room_without_installer(self, found: Sequence[_Found]) -> bool:
        """Give up the installer of this run when its room is what these files lack.

        It is a courtesy and the files are not: the text then says where to get it. It
        stays when they would not fit without it either.
        """
        if not self._installed:
            return False
        installer = self.folder / INSTALLER_NAME
        total = sum(item.size for item in found)
        if self._fat and total > _FAT_LIMIT:
            return False
        try:
            freed = shutil.disk_usage(self.folder).free + installer.stat().st_size
        except OSError:
            return False
        if total + _SPARE_BYTES > freed:
            return False
        _remove(installer)
        self._installed = ""
        return self._aside_fits(found)

    def _put_aside(self) -> int:
        """Put beside the copy, under safe names, what it left out for its name.

        Return the size of that ZIP. The copy is sealed: a failure here, a lack of room
        or a cancel only leaves those files named as not copied.
        """
        found: list[_Found] = []
        taken: set[str] = set()
        unread: list[tuple[str, bool]] = []
        for name, path in self._refused:
            files = _found_under(name, path, unread)
            if files is not None:
                taken.add(name)
                found += files
        target = self.folder / PLAIN_NAME
        watch = Watch(check=self.progress.check)
        count = size = 0
        if found and not self._aside_fits(found) and not self._room_without_installer(found):
            return 0
        if found:
            self.progress.step(ASIDE_STEP)
            try:
                count = _write_plain(
                    target,
                    found,
                    unread,
                    fat=self._fat,
                    watch=watch,
                    progress=_Quiet(self.progress),
                )
                size = target.stat().st_size
            except CopyStoppedError:
                self.result.aside_stopped = True
                return 0
            except Exception as exc:  # a courtesy never fails the copy
                _LOGGER.warning(
                    "Files could not be put beside the copy: %s", strip_prefix_from_error(exc)
                )
                return 0
            finally:
                self.progress.step("finishing")
            if count:
                self.result.checked = self.result.checked and watch.from_disk
            else:
                _remove(target)
                size = 0
        self.result.aside = count
        self.result.files += count
        if count:
            failed = {name for name, _is_dir in unread}
            parts = (item.name.split("/", 1) for item in found if item.name not in failed)
            self.result.folders |= folders_with_files(
                ((role, relative) for role, relative in parts), self._roots
            )
        self.result.missing = [
            item for item in self.result.missing if item[0] not in taken
        ] + unread
        return size

    def _plain(self, vault: Path, memory: Path | None, refusal: Exception) -> None:
        detail = _detail_of(refusal, self.locale)
        _LOGGER.warning("Plain copy, Datacron refused the vault: %s", detail)
        result = self.result
        result.plain, result.archive, result.detail = True, PLAIN_NAME, detail
        present, result.missing = _plain_roots(vault, memory, _other_half(refusal))
        if not present:
            raise CopyRefusedError("no_folder")
        result.roles = [role for role, _folder in present]
        result.sources = [str(folder) for _role, folder in present]
        opened = _openable_roots(present)
        total = sum(item.size for item in _walk_plain(opened, []))
        self._put_installer(shutil.disk_usage(self.folder).free - total)
        found = list(_walk_plain(opened, result.missing))
        result.files = _write_plain(
            self.folder / PLAIN_NAME,
            found,
            result.missing,
            fat=self._fat,
            watch=self._watch,
            progress=self.progress,
        )


def make_copy(
    folder: Path,
    vault: Path,
    memory: Path | None,
    settings: Settings,
    *,
    system: str,
    locale: str,
    progress: Progress,
    created: datetime,
    not_copied: Sequence[str] = (),
) -> CopyResult:
    """Copy everything into ``folder``, which :func:`new_folder` just made.

    Raises :class:`CopyStoppedError` or :class:`CopyFailedError`, after removing what
    this run wrote. A copy that reached its final name is never removed.
    """
    copy = _Copy(folder, settings, system=system, locale=locale, progress=progress)
    try:
        copy.run(vault, memory)
    except CopyStoppedError as exc:
        exc.left = _clean(folder)
        raise
    except Exception as exc:
        reason = failure_reason(exc, folder)
        _LOGGER.warning("Emergency copy failed (%s): %s", reason, strip_prefix_from_error(exc))
        left = _clean(folder)
        raise CopyFailedError(
            reason,
            left="folder" if reason == "gone" else left,
            detail=_detail_of(exc, locale),
            needed=exc.needed if isinstance(exc, CopyRefusedError) else 0,
            free=exc.free if isinstance(exc, CopyRefusedError) else 0,
        ) from exc
    result = copy.result
    result.text = _leave_text(folder, result, locale, created, memory is not None, not_copied)
    return result


def _reopen(path: Path) -> int:
    """Open the copy once more under its final name; return its size."""
    try:
        with zipfile.ZipFile(openable_path(path)) as archive:
            archive.infolist()
        return path.stat().st_size
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        _remove(path)
        raise BackupError("backup.error.content_differs", path=str(path)) from exc
    except OSError:
        _remove(path)
        raise


def _leave_text(
    folder: Path,
    result: CopyResult,
    locale: str,
    created: datetime,
    dual: bool,
    not_copied: Sequence[str],
) -> bool:
    """Write the text last; a copy without it is still a good copy, unless the disk left."""
    try:
        content = readme(
            locale=locale,
            created=created,
            result=result,
            folders=result.sources,
            dual=dual,
            not_copied=not_copied,
        )
        _write_text(folder, content)
        durable_flush_directory(folder)
    except OSError as exc:
        _LOGGER.warning("The text could not be written: %s", strip_prefix_from_error(exc))
        if failure_reason(exc, folder) == "gone":
            raise CopyFailedError("gone", left="folder", detail=_detail_of(exc, locale)) from exc
        return False
    return True


def _clean(folder: Path) -> str:
    """Remove what this run wrote; say ``nothing`` or ``folder`` for what stays.

    The partial files of the archive remove themselves. ``rmdir`` refuses a folder that
    holds anything else.
    """
    for name in (INSTALLER_NAME, f".{INSTALLER_NAME}{_PARTIAL_SUFFIX}"):
        _remove(folder / name)
    with suppress(OSError):
        folder.rmdir()
    if _root_answers(folder.parent) and not _folder_listed(folder):
        return "nothing"
    return "folder"


# Before the start


def measure(vault: Path, memory: Path | None) -> tuple[int, int]:
    """Return the number of files and their size, whatever Datacron thinks of the vault.

    Both folders are counted whole. Raises :class:`OSError` when nothing can be listed.
    """
    roots, _missing = _plain_roots(vault, memory)
    if not roots:
        raise FileNotFoundError(str(vault))
    count = size = 0
    for item in _walk_plain(_openable_roots(roots), []):
        count += 1
        size += item.size
    return count, size


def minutes(size: int) -> tuple[int, int] | None:
    """Return the shortest and longest length in minutes, or ``None`` under one minute."""
    fast = size / _GATHER_BYTES_PER_SECOND
    slow = fast + size / _SLOW_WRITE_BYTES_PER_SECOND + size / _READ_BYTES_PER_SECOND
    high = math.ceil(slow / _SECONDS_PER_MINUTE)
    if high <= 1:
        return None
    return max(1, math.ceil(fast / _SECONDS_PER_MINUTE)), high


def temporary_room(size: int) -> tuple[int, int]:
    """Return the room free for the temporary files, and what a copy of ``size`` needs."""
    return shutil.disk_usage(tempfile.gettempdir()).free, 2 * size


@dataclass(frozen=True, slots=True)
class UsualBackup:
    """A complete regular backup already on a disk."""

    path: Path
    created: datetime
    # Whether the File Explorer of Windows can open it.
    opens: bool


def usual_backup_on(root: Path, profile: BackupProfile | None) -> UsualBackup | None:
    """Return the complete archive on the disk ``root`` that the last good run wrote.

    A person in a hurry may be told to take it as it is, so the archive is judged, not
    the settings of today: recorded in the catalog, checked, with the history of the
    notes, written by the last run that succeeded, and that run left no file out.
    Otherwise nothing is said: the sentence is only a courtesy.
    """
    if profile is None or profile.documents_left_out != 0:
        return None
    held = [
        record.path
        for record in profile.archives
        if record.kind == KIND_DESTINATION
        and record.history
        and record.verified
        and record.complete
        and record.created == profile.last_success
        and strip_extended_length_prefix(record.path).is_relative_to(root)
    ]
    try:
        for path in held:
            if not path.is_file():
                continue
            manifest, names = read_manifest(path)
            if manifest.problems or not manifest.history_included:
                return None
            opens = all(len(name.encode("utf-8")) <= MAX_ENTRY_NAME_BYTES for name in names)
            return UsualBackup(path, datetime.fromisoformat(manifest.created), opens)
    except (BackupError, OSError, ValueError):
        return None
    return None


def as_row(backup: UsualBackup, now: datetime) -> dict[str, Any]:
    """Return what the panel says of a backup already on a disk."""
    local = backup.created.astimezone()
    return {
        "date": local.isoformat(timespec="minutes"),
        "age_days": (now.astimezone().date() - local.date()).days,
        "name": backup.path.name,
        "folder": str(backup.path.parent),
        "opens_in_explorer": backup.opens,
    }
