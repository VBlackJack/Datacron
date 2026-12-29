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
"""Where backups go: always the owner's choice, with OneDrive and other drives as suggestions.

A network path is handled by its spelling alone until something is written to it, so
checking a destination never waits on a server. A look, which does reach the disk or the
server, is never waited for longer than a set time.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from itertools import pairwise
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any, Final, Literal, TypeVar, cast
from uuid import uuid4

from datacron.backup import BackupError, printable
from datacron.backup.drive_names import KNOWN_DRIVE_FOLDERS
from datacron.backup.layout import ensure_allowed_path
from datacron.core.logger import get_logger
from datacron.core.markdown_headings import split_markdown_lines
from datacron.core.paths import is_within, strip_extended_length_prefix
from datacron.i18n import t

__all__ = [
    "ABSENT_WINERRORS",
    "ASKED_LOOK_SECONDS",
    "BACKUPS_SUBFOLDER",
    "FAT_SYSTEMS",
    "KIND_DRIVE",
    "KIND_REMOVABLE",
    "KNOWN_DRIVE_FOLDERS",
    "MARKER_NAME",
    "ONEDRIVE_KINDS",
    "ONEDRIVE_SHORTCUT",
    "DiskInReach",
    "FolderLook",
    "Suggestion",
    "account_root",
    "begin_look",
    "begin_onedrive_look",
    "bounded_look",
    "check_destination",
    "counts_as_synced",
    "desktop_folder",
    "disk_label",
    "disks_in_reach",
    "downloads_folder",
    "drive_by_name",
    "file_system_of",
    "fixed_drives",
    "is_absent_winerror",
    "is_network_path",
    "is_synced",
    "is_synced_by_system",
    "is_synced_for_panel",
    "leads_to_onedrive",
    "limits_file_size",
    "mark_destination",
    "marker_of",
    "off_system_disk",
    "on_disk_volume",
    "on_other_disk",
    "onedrive_accounts",
    "onedrive_roots",
    "panel_suggestions",
    "reaches_onedrive",
    "removable_drives",
    "require_marked",
    "resolve_destination",
    "same_volume",
    "sent_online",
    "suggestions",
    "unknown_drive",
    "unreachable_folder",
    "volume_name",
]

BACKUPS_SUBFOLDER: Final[str] = "Datacron Backups"
ONEDRIVE_SHORTCUT: Final[str] = "onedrive"
KIND_COMPANY: Final[str] = "onedrive_company"
KIND_PERSONAL: Final[str] = "onedrive_personal"
KIND_ONEDRIVE: Final[str] = "onedrive"
KIND_DRIVE: Final[str] = "drive"
KIND_REMOVABLE: Final[str] = "removable"
# A folder proposed with one of these is uploaded, whatever its path says.
ONEDRIVE_KINDS: Final[frozenset[str]] = frozenset({KIND_COMPANY, KIND_PERSONAL, KIND_ONEDRIVE})

_ENV_COMPANY: Final[str] = "OneDriveCommercial"
_ENV_PERSONAL: Final[str] = "OneDriveConsumer"
_ENV_DEFAULT: Final[str] = "OneDrive"
# Where a POSIX shell keeps the current folder as it was entered, links included.
_ENV_SHELL_FOLDER: Final[str] = "PWD"
_ONEDRIVE_VARIABLES: Final[tuple[tuple[str, str], ...]] = (
    (_ENV_COMPANY, KIND_COMPANY),
    (_ENV_PERSONAL, KIND_PERSONAL),
    (_ENV_DEFAULT, KIND_ONEDRIVE),
)
# A folder spelled like a OneDrive root counts as synced even without the variables:
# the mistake that costs is publishing the history to a cloud, not keeping it local.
_ONEDRIVE_FOLDER: Final[str] = "onedrive"
_ONEDRIVE_FOLDER_PREFIX: Final[str] = "onedrive - "
# Where macOS keeps what OneDrive, Dropbox, Google Drive and iCloud upload, casefolded.
_LIBRARY_FOLDER: Final[str] = "library"
_SYNCED_LIBRARY_FOLDERS: Final[frozenset[str]] = frozenset({"cloudstorage", "mobile documents"})
_CLOUD_STORAGE_FOLDER: Final[str] = "cloudstorage"
_KNOWN_DRIVE_FOLDERS: Final[frozenset[str]] = KNOWN_DRIVE_FOLDERS
# Folders of a drive that only a restore refuses: what Google Drive names the one of the
# files it keeps on the computer.
_RESTORE_DRIVE_FOLDERS: Final[frozenset[str]] = frozenset({"my drive", "mon drive"})
# A second or a team account: the program adds a number, a name in brackets, or for
# Dropbox puts the name of the team first.
_KNOWN_DRIVE_NAME: Final[re.Pattern[str]] = re.compile(
    rf"(?:{'|'.join(sorted(map(re.escape, _KNOWN_DRIVE_FOLDERS)))})(?:[0-9]+| \(.*\))?|.* dropbox"
)
_NETWORK_PREFIXES: Final[tuple[str, ...]] = ("\\\\", "//")
_DRIVE_REMOVABLE: Final[int] = 2
_DRIVE_FIXED: Final[int] = 3
_DRIVE_REMOTE: Final[int] = 4
# The device of a substituted folder names the folder it stands for.
_SUBSTITUTE_PREFIX: Final[str] = "\\??\\"
# The device of a real disk. A cloud drive that looks like a USB stick in every other
# way, a mapped share and a substituted folder each have another one.
_VOLUME_DEVICE: Final[re.Pattern[str]] = re.compile(r"\\Device\\HarddiskVolume\d+")
_DEVICE_CHARS: Final[int] = 1024
# A drive named by a letter, such as "C:"; a share has a longer one.
_LETTER_DRIVE_CHARS: Final[int] = 2
MARKER_NAME: Final[str] = ".datacron-backup-destination"
_MARKER_PATTERN: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{32}")
_DRIVE_LETTERS: Final[str] = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# Outside Windows, where disks are mounted: a folder there may be an empty mount point.
_MOUNT_ROOTS: tuple[Path, ...] = tuple(map(Path, ("/Volumes", "/media", "/run/media", "/mnt")))
_SYSTEM_ROOT: Path = Path("/")
# How long a look is waited for when a person pressed a button.
ASKED_LOOK_SECONDS: Final[float] = 20.0
# How long all the OneDrive variables together are waited for when links are followed.
_ONEDRIVE_RESOLVE_SECONDS: Final[float] = 5.0
_LOGGER: Final = get_logger(__name__)
# The looks still running or last made, one per subject: a disk or a share that never
# answers holds one thread, however often it is asked about.
_LOOKS: dict[tuple[str, ...], tuple[threading.Thread, list[Any]]] = {}
_LOOKS_LOCK: Final = threading.Lock()

# Windows errors of a device or share that is missing or locked, as unsigned numbers. A
# path that is merely not found, and a disk that is full or refuses access, are not.
ABSENT_WINERRORS: Final[frozenset[int]] = frozenset(
    {
        15,  # the system cannot find the drive
        21,  # the device is not ready
        53,  # the network path was not found
        55,  # the network resource or device is no longer available
        64,  # the network name is no longer available
        67,  # the network name cannot be found
        433,  # a device which does not exist was specified
        51,  # the remote computer is not available
        59,  # an unexpected network error occurred
        121,  # the semaphore timeout period has expired
        1006,  # the volume has been externally altered
        1117,  # the request could not be performed because of an I/O device error
        1167,  # the device is not connected
        1222,  # the network is not present or not started
        1231,  # the network location cannot be reached
        1232,  # the network location cannot be reached
        0x80310000,  # the volume is locked by BitLocker
    }
)
_UNSIGNED_MASK: Final[int] = 0xFFFFFFFF
_Seen = TypeVar("_Seen")
DriveLister = Callable[[], Sequence[Path]]
FolderLook = Literal["ready", "absent", "unknown"]

# The file systems of a stick that cannot hold a file above 4 GiB.
FAT_SYSTEMS: Final[frozenset[str]] = frozenset({"FAT", "FAT32", "MSDOS", "VFAT"})
# Buses of a disk that a person can unplug: IEEE 1394, USB and SD. MMC is left out: it
# is the inner disk of small tablets.
_PORTABLE_BUSES: Final[frozenset[int]] = frozenset({4, 7, 12})
_IOCTL_STORAGE_QUERY_PROPERTY: Final[int] = 0x002D1400
_BUS_TYPE_OFFSET: Final[int] = 28
_DESCRIPTOR_BYTES: Final[int] = 1024
_QUERY_BYTES: Final[int] = 12
_FILE_SHARE_READ_WRITE: Final[int] = 0x3
_OPEN_EXISTING: Final[int] = 3
_VOLUME_NAME_CHARS: Final[int] = 261
_DOWNLOADS_ID: Final[str] = "374DE290-123F-4565-9164-39C4925E467B"
_DESKTOP_ID: Final[str] = "B4BFCC3A-DB2C-424C-B029-7FE99A87C641"
# KF_FLAG_DONT_VERIFY: the path is wanted even while the folder is missing or offline.
_KNOWN_FOLDER_FLAGS: Final[int] = 0x4000
# Where Linux keeps the folders of a person, under the configuration folder.
_XDG_DIRS_FILE: Final[str] = "user-dirs.dirs"
_FILE_READ_ONLY_VOLUME: Final[int] = 0x00080000
# Outside Windows, the file systems of a real disk. A network share and a cloud drive
# mounted as a folder have others, and are never listed.
_DISK_SYSTEMS: Final[frozenset[str]] = frozenset(
    {
        "apfs",
        "btrfs",
        "exfat",
        "ext2",
        "ext3",
        "ext4",
        "f2fs",
        "fuseblk",
        "hfs",
        "hfsplus",
        "iso9660",
        "msdos",
        "ntfs",
        "ntfs3",
        "udf",
        "ufs",
        "vfat",
        "xfs",
    }
)
_MOUNT_COMMAND: Final[str] = "/sbin/mount"
_DISKUTIL_COMMAND: Final[str] = "/usr/sbin/diskutil"
_PROC_MOUNTS: Path = Path("/proc/mounts")
# A part of a path of ``/sys`` that says the disk hangs on a USB port.
_USB_PART: Final[re.Pattern[str]] = re.compile(r"usb\d+")
_MOUNT_SECONDS: Final[float] = 5.0
# Device, folder, file system and options.
_MOUNT_FIELDS: Final[int] = 4
_MAC_MOUNT_LINE: Final[re.Pattern[str]] = re.compile(r"^.+? on (.+) \(([^)]*)\)$")
# How /proc/mounts writes a space, a tab, a newline and a backslash.
_MOUNT_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\\([0-7]{3})")
# Where each person's disks are mounted, one level below; "/Volumes" on a Mac.
_MEDIA_ROOTS: tuple[Path, ...] = (Path("/media"), Path("/run/media"))
_VOLUMES_ROOT: Path = Path("/Volumes")
_MANUAL_ROOT: Path = Path("/mnt")


@dataclass(frozen=True, slots=True)
class DiskInReach:
    """A disk of this computer that could be taken away with a copy on it."""

    root: Path
    # The name a person gave to the disk; empty when it has none.
    name: str
    # The drive letter with its colon; empty outside Windows.
    letter: str
    system: str
    free: int
    # Whether it can be unplugged; otherwise it is perhaps inside this computer.
    removable: bool
    # ``vault``, ``read_only``, ``policy``, ``synced``, or empty when it can receive.
    refused: str


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A destination worth proposing; nothing is ever chosen without the owner."""

    kind: str
    path: Path


def is_network_path(path: Path | str) -> bool:
    return str(path).startswith(_NETWORK_PREFIXES)


def _spelled(path: Path | str) -> PurePath:
    return PurePath(os.path.normcase(os.path.normpath(str(path))))


def onedrive_accounts(environ: Mapping[str, str] | None = None) -> list[Suggestion]:
    """Return the OneDrive folders present on this computer, company first."""
    values = os.environ if environ is None else environ
    found: list[Suggestion] = []
    seen: set[PurePath] = set()
    for variable, kind in _ONEDRIVE_VARIABLES:
        raw = values.get(variable, "").strip()
        if not raw or _spelled(raw) in seen or not Path(raw).is_dir():
            continue
        seen.add(_spelled(raw))
        found.append(Suggestion(kind, Path(raw).resolve()))
    return _once_each(found)


def _real_folder(raw: str) -> tuple[Path, ...]:
    """Return where ``raw`` leads; empty when it cannot be told."""
    try:
        return (strip_extended_length_prefix(Path(raw).resolve()),)
    except (OSError, RuntimeError, ValueError):
        return ()


def onedrive_roots(environ: Mapping[str, str] | None = None) -> list[Path]:
    """Return each OneDrive folder as its variable writes it and where that leads.

    A variable that is relative or names a share is left out. Following the links reads
    the disk: all are asked together and waited for under one deadline, and nothing is
    kept, since a link can change.
    """
    values = os.environ if environ is None else environ
    named: dict[str, str] = {}
    for variable, _kind in _ONEDRIVE_VARIABLES:
        raw = values.get(variable, "").strip()
        if raw and not is_network_path(raw) and Path(raw).is_absolute():
            named.setdefault(raw, variable)
    looks = [
        (raw, variable, begin_look(("onedrive_root", raw), partial(_real_folder, raw)))
        for raw, variable in named.items()
    ]
    deadline = time.monotonic() + _ONEDRIVE_RESOLVE_SECONDS
    found: dict[PurePath, Path] = {}
    for raw, variable, look in looks:
        real = look(max(0.0, deadline - time.monotonic()))
        if real is None:
            _LOGGER.warning("The folder that %s names did not answer in time", variable)
        for folder in (Path(raw), *(real or ())):
            found.setdefault(_spelled(folder), folder)
    return list(found.values())


def reaches_onedrive(path: Path, environ: Mapping[str, str] | None = None) -> bool:
    """Whether OneDrive holds ``path``, also when its variable names a link to the folder.

    ``path`` is judged as given, and a share by its spelling. No answer from
    the disk of OneDrive means that it is not known, never that the folder is synced: a
    silent disk must not stop the backups made elsewhere.
    """
    if is_synced(path, environ):
        return True
    if is_network_path(path):
        return False
    spelled = _spelled(path)
    return any(spelled.is_relative_to(_spelled(root)) for root in onedrive_roots(environ))


def leads_to_onedrive(path: Path, environ: Mapping[str, str] | None = None) -> bool:
    """``reaches_onedrive``, also for where ``path`` leads today.

    A folder stored when it was chosen may since have been moved behind a link. No
    answer from its disk means that it is not known.
    """
    if reaches_onedrive(path, environ):
        return True
    if is_network_path(path):
        return False
    real = _real_folder(str(path))
    return any(reaches_onedrive(folder, environ) for folder in real)


def _shell_folder() -> Path | None:
    """Return the current folder as the shell names it, links kept, as ``pwd -L`` does.

    Outside Windows ``os.getcwd`` has already followed them. A value that does not name
    the folder the process is in is ignored.
    """
    if _platform() == "win32":
        return None
    named = os.environ.get(_ENV_SHELL_FOLDER, "")
    with suppress(OSError):
        if os.path.isabs(named) and os.path.samefile(named, os.curdir):
            return Path(named)
    return None


def typed_folder(path: Path) -> Path:
    """Return ``path`` as written, made absolute and without "..", links not followed.

    The names it goes through tell what a resolved path no longer does; one that ".."
    leaves again is not among them.
    """
    typed = path.expanduser()
    if not typed.is_absolute():
        start = _shell_folder()
        if start is not None:
            typed = start / typed
    return Path(os.path.normpath(typed.absolute()))


def is_synced(path: Path, environ: Mapping[str, str] | None = None) -> bool:
    """Return whether ``path`` lies in a folder that a sync client uploads."""
    values = os.environ if environ is None else environ
    spelled = _spelled(path)
    for variable, _kind in _ONEDRIVE_VARIABLES:
        raw = values.get(variable, "").strip()
        if raw and spelled.is_relative_to(_spelled(raw)):
            return True
    return any(
        part.casefold() == _ONEDRIVE_FOLDER or part.casefold().startswith(_ONEDRIVE_FOLDER_PREFIX)
        for part in path.parts
    )


def is_synced_for_panel(path: Path, environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the panel takes ``path`` for a folder that is uploaded.

    It knows more folders than the command, whose rule and output do not change: the
    name of an online drive counts too.
    """
    return is_synced_by_system(path, environ) or any(map(_is_known_drive, path.parts))


def counts_as_synced(
    path: Path, *, declared_local: bool, environ: Mapping[str, str] | None = None
) -> bool:
    """Return whether the panel treats ``path`` as uploaded, given what the person declared.

    The declaration is about a folder that only has the name of a drive: it never
    applies where the system itself syncs.
    """
    return is_synced_by_system(path, environ) or (
        not declared_local and is_synced_for_panel(path, environ)
    )


def is_synced_by_system(path: Path, environ: Mapping[str, str] | None = None) -> bool:
    """Whether OneDrive or a folder that macOS uploads holds ``path``; no other name counts.

    A real disk that a person named after a drive stays usable.
    """
    if is_synced(path, environ):
        return True
    parts = [part.casefold() for part in path.parts]
    return any(
        first == _LIBRARY_FOLDER and second in _SYNCED_LIBRARY_FOLDERS
        for first, second in pairwise(parts)
    )


def fixed_drives() -> list[Path]:
    """Return the fixed drives of a Windows computer; elsewhere none is guessed."""
    return _drives_of_type(_DRIVE_FIXED)


def removable_drives() -> list[Path]:
    """Return the removable drives of a Windows computer, whatever stands behind them."""
    return _drives_of_type(_DRIVE_REMOVABLE)


def _drives_of_type(kind: int) -> list[Path]:
    """Return the letters of one type; no disk is read to tell it."""
    drives: list[Path] = []
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        mask = kernel32.GetLogicalDrives()
        for index, letter in enumerate(_DRIVE_LETTERS):
            root = f"{letter}:\\"
            if mask & (1 << index) and kernel32.GetDriveTypeW(root) == kind:
                drives.append(Path(root))
    return drives


def _query_device(letter: str) -> str | None:
    """Return the device behind a letter such as ``C:``; only Windows has one."""
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        found = ctypes.create_unicode_buffer(_DEVICE_CHARS)
        if kernel32.QueryDosDeviceW(letter, found, _DEVICE_CHARS):
            return found.value
    return None


def on_disk_volume(path: Path) -> bool:
    """Return whether the drive letter of ``path`` is a volume of a disk of this computer.

    Asks the system about the letter only: nothing is read on the drive, which may be
    locked. A path without a letter is on none.
    """
    drive = PureWindowsPath(path).drive
    if len(drive) != _LETTER_DRIVE_CHARS or not drive.endswith(":"):
        return False
    device = _query_device(drive.upper())
    return device is not None and _VOLUME_DEVICE.fullmatch(device) is not None


def same_volume(path: Path, other: Path) -> bool:
    """Return whether both sit on one volume, judged from the nearest existing folder."""
    if is_network_path(path) or is_network_path(other):
        return False

    def device(target: Path) -> int | None:
        for candidate in (target, *target.parents):
            try:
                return candidate.stat().st_dev
            except OSError:
                continue
        return None

    first = device(path)
    return first is not None and first == device(other)


def suggestions(
    vault_roots: Sequence[Path],
    *,
    environ: Mapping[str, str] | None = None,
    drives: DriveLister | None = None,
) -> list[Suggestion]:
    """List the OneDrive folders, then the other fixed drives that hold no vault."""
    found = [
        Suggestion(item.kind, item.path / BACKUPS_SUBFOLDER) for item in onedrive_accounts(environ)
    ]
    for drive in (drives or fixed_drives)():
        if not any(same_volume(drive, root) for root in vault_roots):
            found.append(Suggestion(KIND_DRIVE, drive / BACKUPS_SUBFOLDER))
    return found


def _begin_look(
    subject: tuple[str, ...], probe: Callable[[], object]
) -> tuple[threading.Thread, list[Any]]:
    """Start ``probe`` in its own thread, or join the one still running on ``subject``."""
    with _LOOKS_LOCK:
        held = _LOOKS.get(subject)
        if held is not None and held[0].is_alive():
            return held
        found: list[Any] = []
        thread = threading.Thread(target=lambda: found.append(probe()), daemon=True)
        thread.start()
        _LOOKS[subject] = (thread, found)
    return thread, found


def begin_look(
    subject: tuple[str, ...], probe: Callable[[], _Seen]
) -> Callable[[float], _Seen | None]:
    """Start ``probe`` now and return what waits for it, so that looks can run together.

    ``probe`` only reads, since it may go on after the wait, and returns what it could
    not do rather than raising. One thread per ``subject`` runs at a time.
    """
    thread, found = _begin_look(subject, probe)

    def wait(seconds: float) -> _Seen | None:
        thread.join(seconds)
        return cast("_Seen", found[0]) if found else None

    return wait


def bounded_look(
    subject: tuple[str, ...], probe: Callable[[], _Seen], *, seconds: float
) -> _Seen | None:
    """Return what ``probe`` saw, or ``None`` when no answer came within ``seconds``."""
    return begin_look(subject, probe)(seconds)


def is_absent_winerror(number: int) -> bool:
    """Whether a Windows error says that a device or a share is missing or locked."""
    return number & _UNSIGNED_MASK in ABSENT_WINERRORS


def _says_absent(exc: OSError) -> bool:
    """Whether ``exc`` says that the disk or share is not there, not that it refuses."""
    number = getattr(exc, "winerror", None)
    if number is None:  # outside Windows
        return not isinstance(exc, PermissionError)
    return is_absent_winerror(number)


def _is_unreachable(folder: Path) -> bool:
    try:
        os.stat(folder)
    except FileNotFoundError:
        # A folder gone from a disk that answers is left for the run to report.
        try:
            os.stat(folder.anchor or folder)
        except FileNotFoundError:
            return True
        except OSError as exc:
            return _says_absent(exc)
    except OSError as exc:  # a refused access is left for the run to record
        return _says_absent(exc)
    return False


def unreachable_folder(folder: Path, *, seconds: float) -> bool:
    """Whether the disk or share of ``folder`` is clearly not there; never raises.

    A look without an answer is no proof, and neither is a folder missing from a disk
    that answers.
    """
    return bool(
        bounded_look(("reach", str(folder)), partial(_is_unreachable, folder), seconds=seconds)
    )


def _under_mount_root(folder: Path) -> bool:
    return any(folder.is_relative_to(root) and folder != root for root in _MOUNT_ROOTS)


def off_system_disk(folder: Path) -> bool:
    """Outside Windows, whether a folder under a mount root would sit on another disk.

    ``True`` for every folder elsewhere and on Windows: only an empty mount point is
    looked for.
    """
    if sys.platform != "win32" and _under_mount_root(folder):
        return not same_volume(folder, _SYSTEM_ROOT)
    return True


def on_other_disk(folder: Path, vault_roots: Sequence[Path]) -> bool:
    """Whether ``folder`` is on a disk of this computer that holds none of the vaults."""
    if sys.platform == "win32":
        if not on_disk_volume(folder):
            return False
    elif not (_under_mount_root(folder) and off_system_disk(folder)):
        return False
    return not any(same_volume(folder, root) for root in vault_roots)


def _can_be_proposed(drive: Path, vault_roots: Sequence[Path]) -> bool:
    try:
        # An empty card reader is no folder, and a locked disk raises.
        return drive.is_dir() and not any(same_volume(drive, root) for root in vault_roots)
    except (OSError, ValueError):
        return False


def _account_of(variable: str, environ: Mapping[str, str]) -> list[Suggestion]:
    """Return the folder one OneDrive variable names; none when it cannot be read."""
    try:
        return onedrive_accounts({variable: environ.get(variable, "")})
    except (OSError, ValueError, RuntimeError):  # a locked or refused disk
        return []


def _once_each(accounts: Iterable[Suggestion]) -> list[Suggestion]:
    """Keep the first account of each folder."""
    found: dict[PurePath, Suggestion] = {}
    for item in accounts:
        found.setdefault(_spelled(item.path), item)
    return list(found.values())


def begin_onedrive_look(
    environ: Mapping[str, str] | None = None,
) -> Callable[[float], tuple[list[Suggestion], bool]]:
    """Start looking for the OneDrive folders and return what waits for them.

    What is returned after the wait is the accounts that answered, company first, and
    whether one did not answer yet. Each variable is looked at in its own thread: a
    folder on a disk that is locked, refused or silent hides no other.
    """
    values = os.environ if environ is None else environ
    looks = [
        begin_look(("onedrive", variable, raw), partial(_account_of, variable, {variable: raw}))
        for variable, _kind in _ONEDRIVE_VARIABLES
        if (raw := values.get(variable, "").strip())
    ]

    def wait(seconds: float) -> tuple[list[Suggestion], bool]:
        deadline = time.monotonic() + seconds
        answers = [look(max(0.0, deadline - time.monotonic())) for look in looks]
        found = _once_each(item for answer in answers for item in answer or ())
        return found, any(answer is None for answer in answers)

    return wait


def _onedrive_rows(environ: Mapping[str, str]) -> list[Suggestion]:
    """Like ``onedrive_accounts``, one variable at a time: one that fails hides no other."""
    accounts = _once_each(
        item for variable, _kind in _ONEDRIVE_VARIABLES for item in _account_of(variable, environ)
    )
    return [Suggestion(item.kind, item.path / BACKUPS_SUBFOLDER) for item in accounts]


def _platform() -> str:
    return sys.platform


def volume_name(root: Path) -> tuple[str, str, int] | None:
    """Return the name, file system and flags of a Windows volume, or ``None``."""
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        name = ctypes.create_unicode_buffer(_VOLUME_NAME_CHARS)
        system = ctypes.create_unicode_buffer(_VOLUME_NAME_CHARS)
        flags = ctypes.c_uint32()
        if kernel32.GetVolumeInformationW(
            f"{root.drive}\\",
            name,
            _VOLUME_NAME_CHARS,
            None,
            None,
            ctypes.byref(flags),
            system,
            _VOLUME_NAME_CHARS,
        ):
            return name.value, system.value, flags.value
    return None


def _bus_type(root: Path) -> int:
    """Return the bus of the disk behind a letter, 0 when unknown; no right is needed."""
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        handle = kernel32.CreateFileW(
            f"\\\\.\\{root.drive}",
            0,
            _FILE_SHARE_READ_WRITE,
            None,
            _OPEN_EXISTING,
            0,
            None,
        )
        if handle is None or handle == ctypes.c_void_p(-1).value:
            return 0
        try:
            # StorageDeviceProperty, PropertyStandardQuery.
            query = ctypes.create_string_buffer(_QUERY_BYTES)
            answer = ctypes.create_string_buffer(_DESCRIPTOR_BYTES)
            returned = ctypes.c_uint32()
            if kernel32.DeviceIoControl(
                ctypes.c_void_p(handle),
                _IOCTL_STORAGE_QUERY_PROPERTY,
                query,
                _QUERY_BYTES,
                answer,
                _DESCRIPTOR_BYTES,
                ctypes.byref(returned),
                None,
            ):
                field = answer.raw[_BUS_TYPE_OFFSET : _BUS_TYPE_OFFSET + 4]
                return int.from_bytes(field, "little")
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    return 0


def disk_label(name: str, letter: str, *, removable: bool, locale: str) -> str:
    """Name a disk as File Explorer does: "BACKUP (H:)", "USB stick (E:)" without a name."""
    kind = "disk_stick" if removable else "disk_unnamed"
    shown = printable(name) or t(f"backup.emergency.{kind}", locale=locale)
    return f"{shown} ({letter})" if letter else shown


def _refusal_of(root: Path, vault_roots: Sequence[Path], *, read_only: bool) -> str:
    if any(same_volume(root, vault) for vault in vault_roots):
        return "vault"
    if read_only:
        return "read_only"
    try:
        check_destination(root, vault_roots)
    except BackupError:
        return "policy"
    return "synced" if is_synced_by_system(root) else ""


def _see_windows_disk(
    root: Path, vault_roots: Sequence[Path], *, stick: bool
) -> DiskInReach | None:
    """Read one disk; ``None`` for one that is empty, locked or otherwise unreadable."""
    try:
        facts = volume_name(root)
        if facts is None:
            return None
        name, system, flags = facts
        return DiskInReach(
            root=root,
            name=name,
            letter=root.drive,
            system=system,
            free=shutil.disk_usage(root).free,
            removable=stick or _bus_type(root) in _PORTABLE_BUSES,
            refused=_refusal_of(root, vault_roots, read_only=bool(flags & _FILE_READ_ONLY_VOLUME)),
        )
    except (OSError, ValueError):
        return None


async def _run_command(*command: str) -> str:
    """Return what a command of macOS says."""
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    try:
        out, _err = await asyncio.wait_for(process.communicate(), _MOUNT_SECONDS)
    finally:
        with suppress(ProcessLookupError):
            process.kill()
    return out.decode("utf-8", "replace")


def _mount_table() -> dict[str, tuple[str, bool]]:
    """Return ``{folder: (file system, read only)}`` of what is mounted, outside Windows."""
    table: dict[str, tuple[str, bool]] = {}
    try:
        if _platform() == "darwin":
            for line in asyncio.run(_run_command(_MOUNT_COMMAND)).split("\n"):
                found = _MAC_MOUNT_LINE.match(line)
                if found:
                    options = [part.strip() for part in found.group(2).split(",")]
                    table[found.group(1)] = (options[0], "read-only" in options)
        else:
            for line in _PROC_MOUNTS.read_text(errors="replace").split("\n"):
                fields = line.split(" ")
                if len(fields) >= _MOUNT_FIELDS:
                    folder = _MOUNT_ESCAPE.sub(lambda code: chr(int(code.group(1), 8)), fields[1])
                    table[folder] = (fields[2], "ro" in fields[3].split(","))
    except (OSError, TimeoutError):
        return {}
    return table


def _sys_block(name: str) -> Path:
    """Return the folder of ``/sys`` that describes the block device ``name``."""
    return Path("/sys/class/block") / name


def _device_of(folder: Path) -> str | None:
    """Return the device Linux mounted on ``folder``, the last one when stacked."""
    try:
        lines = _PROC_MOUNTS.read_text(errors="replace").split("\n")
    except OSError:
        return None
    device = None
    for line in lines:
        fields = line.split(" ")
        if len(fields) >= _MOUNT_FIELDS:
            mounted = _MOUNT_ESCAPE.sub(lambda code: chr(int(code.group(1), 8)), fields[1])
            if mounted == str(folder):
                device = fields[0]
    return device


def _mac_says_portable(folder: Path) -> bool | None:
    try:
        said = asyncio.run(_run_command(_DISKUTIL_COMMAND, "info", str(folder)))
    except (OSError, TimeoutError):
        return None
    facts = {
        key.strip(): value.strip()
        for key, _colon, value in (line.partition(":") for line in said.split("\n"))
    }
    if facts.get("Protocol") == "Disk Image":
        return False
    if (
        facts.get("Protocol") == "USB"
        or facts.get("Device Location") == "External"
        or facts.get("Removable Media") == "Removable"
    ):
        return True
    known = {"Protocol", "Device Location", "Removable Media"}
    return False if known & set(facts) else None


def _system_says_portable(folder: Path) -> bool | None:
    """Return whether the system calls the disk on ``folder`` removable; ``None`` unknown."""
    if _platform() == "darwin":
        return _mac_says_portable(folder)
    device = _device_of(folder)
    if device is None or not Path(device).is_absolute():
        return None
    node = _sys_block(os.path.basename(os.path.realpath(device)))
    try:
        # An encrypted disk is a mapping: the disk that carries it is under "slaves".
        below = node / "slaves"
        while below.is_dir() and (carriers := sorted(below.iterdir())):
            node, below = carriers[0], carriers[0] / "slaves"
        node = node.resolve()
        if (node / "partition").exists():
            node = node.parent
        flag = (node / "removable").read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None
    return flag == "1" or any(_USB_PART.fullmatch(part) for part in node.parts)


def _can_be_taken_away(folder: Path) -> bool:
    """Whether the disk mounted on ``folder`` may be chosen for the person.

    What the system says wins. When it says nothing, only a disk that the desktop of
    Linux mounted by itself counts; anything else is "perhaps inside this computer".
    """
    said = _system_says_portable(folder)
    if said is not None:
        return said
    return any(folder.is_relative_to(root) for root in _MEDIA_ROOTS)


def _children(folder: Path) -> list[Path]:
    try:
        return sorted(
            child for child in folder.iterdir() if child.is_dir() and not child.is_symlink()
        )
    except OSError:
        return []


def _mounted_disks(vault_roots: Sequence[Path]) -> list[DiskInReach]:
    """List the disks mounted under the usual folders of macOS or Linux, one level."""
    if _platform() == "darwin":
        parents = [_VOLUMES_ROOT]
    else:
        # /media and /run/media hold one folder per person, that person's disks below.
        parents = [child for root in _MEDIA_ROOTS for child in _children(root)]
        parents.append(_MANUAL_ROOT)
    table = _mount_table()
    found: list[DiskInReach] = []
    for folder in (child for parent in parents for child in _children(parent)):
        held = table.get(str(folder))
        if held is None or held[0] not in _DISK_SYSTEMS or not os.path.ismount(folder):
            continue
        try:
            free = shutil.disk_usage(folder).free
            refused = _refusal_of(folder, vault_roots, read_only=held[1])
            removable = _can_be_taken_away(folder)
        except (OSError, ValueError):
            continue
        found.append(DiskInReach(folder, folder.name, "", held[0], free, removable, refused))
    # Those that can be taken away first.
    found.sort(key=lambda disk: not disk.removable)
    return found


def _is_system_disk(root: Path) -> bool:
    system = os.environ.get("SYSTEMDRIVE", "C:")
    return str(root).rstrip("\\/").casefold() == system.casefold()


def disks_in_reach(
    vault_roots: Sequence[Path], *, seconds: float, only: str | None = None
) -> tuple[list[DiskInReach], bool]:
    """List the disks a copy can be taken away on, and whether some did not answer yet.

    On Windows, only a letter that is a volume of a disk is listed, so never a cloud
    drive or a share, and never the disk of Windows. Each is read in its own thread:
    one that does not answer within ``seconds`` is listed when it is asked again. With
    ``only``, the folder of one disk, no other disk is read nor waited for.
    """
    if _platform() != "win32":
        look = bounded_look(
            ("mounted", *map(str, vault_roots)),
            partial(_mounted_disks, vault_roots),
            seconds=seconds,
        )
        mounted = [disk for disk in look or [] if only is None or str(disk.root) == only]
        return mounted, look is None
    listed = [(drive, True) for drive in removable_drives()]
    listed += [(drive, False) for drive in fixed_drives()]
    roots = tuple(str(root) for root in vault_roots)
    looks = [
        _begin_look(
            ("disk", str(drive), *roots),
            partial(_see_windows_disk, drive, vault_roots, stick=stick),
        )
        for drive, stick in listed
        if (only is None or str(drive) == only)
        and not _is_system_disk(drive)
        and on_disk_volume(drive)
    ]
    deadline = time.monotonic() + seconds
    found: list[DiskInReach] = []
    waiting = False
    for thread, answer in looks:
        thread.join(max(0.0, deadline - time.monotonic()))
        if not answer:
            waiting = True
        elif answer[0] is not None:
            found.append(answer[0])
    # Those that can be taken away first.
    found.sort(key=lambda disk: (not disk.removable, str(disk.root)))
    return found, waiting


def panel_suggestions(
    vault_roots: Sequence[Path],
    *,
    seconds: float,
    environ: Mapping[str, str] | None = None,
) -> list[Suggestion]:
    """List the OneDrive folders, then the other disks and removable disks, for the panel.

    Only a letter that is a volume of a disk is looked at. Each is looked at in its own
    thread: one that raises or does not answer within ``seconds`` is left out.
    """
    found = _onedrive_rows(os.environ if environ is None else environ)
    listed = [(KIND_DRIVE, drive) for drive in fixed_drives()]
    listed += [(KIND_REMOVABLE, drive) for drive in removable_drives()]
    roots = tuple(str(root) for root in vault_roots)
    looks = [
        (
            Suggestion(kind, drive / BACKUPS_SUBFOLDER),
            _begin_look(
                ("drive", str(drive), *roots), partial(_can_be_proposed, drive, vault_roots)
            ),
        )
        for kind, drive in listed
        if on_disk_volume(drive)
    ]
    deadline = time.monotonic() + seconds
    for row, (thread, answer) in looks:
        thread.join(max(0.0, deadline - time.monotonic()))
        if answer == [True]:
            found.append(row)
    return found


def resolve_destination(raw: str, *, environ: Mapping[str, str] | None = None) -> Path:
    """Turn ``--destination`` into a folder; ``onedrive`` only when it names one account."""
    text = raw.strip()
    if not text:
        raise BackupError("backup.error.destination_empty")
    # A typed extended-length prefix is dropped, so the folder is judged like the plain one.
    text = str(strip_extended_length_prefix(Path(text)))
    if text.casefold() == ONEDRIVE_SHORTCUT:
        accounts = onedrive_accounts(environ)
        if not accounts:
            raise BackupError("backup.error.onedrive_missing")
        if len(accounts) > 1:
            raise BackupError(
                "backup.error.onedrive_ambiguous",
                paths="\n".join(f"  {item.path / BACKUPS_SUBFOLDER}" for item in accounts),
            )
        return accounts[0].path / BACKUPS_SUBFOLDER
    if is_network_path(text):
        return Path(os.path.normpath(text))
    return Path(text).expanduser().resolve()


def _read_marker(folder: Path) -> str | None:
    try:
        text = (folder / MARKER_NAME).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if _MARKER_PATTERN.fullmatch(text) else None


def marker_of(folder: Path) -> str | None:
    """Return the id ``folder`` carries, or ``None`` when it has none that can be read."""
    return _read_marker(folder)


def mark_destination(folder: Path) -> str:
    """Create the destination if needed and return the id it carries, writing one if none."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        identifier = _read_marker(folder)
        if identifier is None:
            identifier = uuid4().hex
            (folder / MARKER_NAME).write_text(f"{identifier}\n", encoding="ascii")
    except OSError as exc:
        raise BackupError("backup.error.destination_unavailable", path=str(folder)) from exc
    return identifier


def require_marked(folder: Path, identifier: str) -> None:
    """Refuse a folder that is not the one ``configure`` prepared.

    An unmounted disk leaves an empty mount point and a drive letter gets reused:
    neither must receive a backup in silence.
    """
    if not folder.is_dir():
        raise BackupError("backup.error.destination_unavailable", path=str(folder))
    if _read_marker(folder) != identifier:
        raise BackupError("backup.error.destination_unmarked", path=str(folder))


def check_destination(path: Path, vault_roots: Sequence[Path]) -> None:
    """Refuse a folder inside a vault, or outside the enterprise write roots."""
    for root in vault_roots:
        if is_network_path(path):
            inside = _spelled(path).is_relative_to(_spelled(root))
        else:
            inside = is_within(path, root)
        if inside:
            raise BackupError("backup.error.inside_vault", path=str(path), vault=str(root))
    ensure_allowed_path(path)


def file_system_of(folder: Path) -> str:
    """Return the file system that holds ``folder``, empty when it cannot be told."""
    if _platform() == "win32":
        facts = volume_name(folder)
        return facts[1] if facts else ""
    mount = _mount_of(folder, _mount_table())
    return mount[1] if mount else ""


def _mount_of(folder: Path, table: Mapping[str, tuple[str, bool]]) -> tuple[Path, str] | None:
    """Return the longest mount that holds ``folder``, with its file system."""
    for candidate in (folder, *folder.parents):
        held = table.get(str(candidate))
        if held is not None:
            return candidate, held[0]
    return None


def limits_file_size(folder: Path, system: str) -> bool:
    """Whether ``folder`` is on a disk that cannot hold a file above 4 GiB.

    A drive that only pretends to be a disk may report anything, and an unknown file
    system is never a reason to refuse.
    """
    if system.upper() not in FAT_SYSTEMS:
        return False
    return _platform() != "win32" or on_disk_volume(folder)


def _on_removable_disk(folder: Path) -> bool:
    if _platform() == "win32":
        if not on_disk_volume(folder):
            return False
        root = Path(f"{PureWindowsPath(folder).drive}\\")
        return root in removable_drives() or _bus_type(root) in _PORTABLE_BUSES
    mount = _mount_of(folder, _mount_table())
    if mount is None or mount[0] == _SYSTEM_ROOT or not _under_mount_root(mount[0]):
        return False
    # A share or a cloud drive mounted there is no disk that a person takes away.
    return mount[1] in _DISK_SYSTEMS and _can_be_taken_away(mount[0])


def sent_online(folder: Path) -> Literal["yes", "maybe", "no"]:
    """Say whether what is put in ``folder`` is uploaded."""
    if is_synced_for_panel(folder) or reaches_onedrive(folder):
        return "yes"
    return "no" if _on_removable_disk(folder) else "maybe"


def _is_known_drive(part: str) -> bool:
    return _KNOWN_DRIVE_NAME.fullmatch(part.casefold()) is not None


def account_root(folder: Path) -> Path | None:
    """Return the top of the drive that uploads ``folder``, when it can be told."""
    named = _named_root(folder, frozenset())
    if named is not None:
        return named
    drive = PureWindowsPath(folder).drive
    if (
        _platform() == "win32"
        and len(drive) == _LETTER_DRIVE_CHARS
        and drive.endswith(":")
        and not on_disk_volume(folder)
    ):
        return Path(f"{drive}\\")
    return None


def drive_by_name(folder: Path) -> Path | None:
    """Return the top of the drive that the path of ``folder`` names; no letter is looked at.

    The names that only a restore refuses count.
    """
    return _named_root(folder, _RESTORE_DRIVE_FOLDERS)


def _named_root(folder: Path, also: frozenset[str]) -> Path | None:
    """Find the drive by the OneDrive variables, then by a folder name of the path."""
    spelled = _spelled(folder)
    for variable, _kind in _ONEDRIVE_VARIABLES:
        raw = os.environ.get(variable, "").strip()
        if raw and spelled.is_relative_to(_spelled(raw)):
            return Path(raw)
    if not is_network_path(folder):  # the variable may name a link to the folder
        for root in onedrive_roots():
            if spelled.is_relative_to(_spelled(root)):
                return root
    parts = [part.casefold() for part in folder.parts]
    for index, part in enumerate(parts):
        if (
            part == _ONEDRIVE_FOLDER
            or part.startswith(_ONEDRIVE_FOLDER_PREFIX)
            or _is_known_drive(part)
            or part in also
        ):
            return Path(*folder.parts[: index + 1])
        if index and parts[index - 1] == _LIBRARY_FOLDER and part in _SYNCED_LIBRARY_FOLDERS:
            # CloudStorage holds one folder per drive; iCloud is one drive.
            depth = index + 2 if part == _CLOUD_STORAGE_FOLDER else index + 1
            return Path(*folder.parts[:depth])
    return None


def unknown_drive(folder: Path) -> Path | None:
    """Return the root of a Windows letter that is no disk, share nor substituted folder.

    A cloud drive takes such a letter. A letter without a device is left to the other
    checks, and nothing is read on the drive.
    """
    if _platform() != "win32":
        return None
    drive = PureWindowsPath(folder).drive
    if len(drive) != _LETTER_DRIVE_CHARS or not drive.endswith(":"):
        return None
    device = _query_device(drive.upper())
    if device is None or _VOLUME_DEVICE.fullmatch(device) or device.startswith(_SUBSTITUTE_PREFIX):
        return None
    root = Path(f"{drive.upper()}\\")
    return None if root in _drives_of_type(_DRIVE_REMOTE) else root


def _windows_known_folder(folder_id: str) -> Path | None:
    """Ask Windows where a folder of the person is: OneDrive or a policy can move it."""
    found_folder: Path | None = None
    if sys.platform == "win32":
        identifier = ctypes.create_string_buffer(uuid.UUID(folder_id).bytes_le)
        found = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32
        if (
            shell32.SHGetKnownFolderPath(identifier, _KNOWN_FOLDER_FLAGS, None, ctypes.byref(found))
            == 0
        ):
            found_folder = Path(found.value) if found.value else None
        # The caller frees the text, whether or not the folder was found.
        ctypes.windll.ole32.CoTaskMemFree(found)
    return found_folder


def _xdg_folder(key: str) -> Path | None:
    """Return the folder Linux names ``key`` for this person, when it names one."""
    home = Path.home()
    config = os.environ.get("XDG_CONFIG_HOME", "").strip() or str(home / ".config")
    try:
        text = (Path(config) / _XDG_DIRS_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for line in split_markdown_lines(text):
        name, _, value = line.strip().partition("=")
        if name != key:
            continue
        value = value.strip().strip('"')
        folder = Path(value.replace("$HOME", str(home), 1))
        # The home folder itself is how a desktop says there is no such folder.
        return folder if folder.is_absolute() and folder != home else None
    return None


def _person_folder(folder_id: str, xdg_key: str, name: str) -> Path:
    found: Path | None = None
    if _platform() == "win32":
        found = _windows_known_folder(folder_id)
    elif _platform() == "linux":
        found = _xdg_folder(xdg_key)
    return found or Path.home() / name


def downloads_folder() -> Path:
    """Return the Downloads folder of the current user."""
    return _person_folder(_DOWNLOADS_ID, "XDG_DOWNLOAD_DIR", "Downloads")


def desktop_folder() -> Path:
    """Return the desktop of the current user."""
    return _person_folder(_DESKTOP_ID, "XDG_DESKTOP_DIR", "Desktop")
