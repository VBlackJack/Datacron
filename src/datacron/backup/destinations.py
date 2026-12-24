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

import ctypes
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import pairwise
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any, Final, Literal, TypeVar, cast
from uuid import uuid4

from datacron.backup import BackupError
from datacron.backup.layout import ensure_allowed_path
from datacron.core.paths import is_within

__all__ = [
    "ABSENT_WINERRORS",
    "ASKED_LOOK_SECONDS",
    "BACKUPS_SUBFOLDER",
    "MARKER_NAME",
    "ONEDRIVE_SHORTCUT",
    "PAGE_LOOK_SECONDS",
    "FolderLook",
    "Suggestion",
    "bounded_look",
    "check_destination",
    "fixed_drives",
    "is_absent_winerror",
    "is_network_path",
    "is_synced",
    "is_synced_for_panel",
    "look_at_folder",
    "mark_destination",
    "marker_of",
    "off_system_disk",
    "on_disk_volume",
    "on_other_disk",
    "onedrive_accounts",
    "panel_suggestions",
    "removable_drives",
    "require_marked",
    "resolve_destination",
    "same_volume",
    "suggestions",
    "unreachable_folder",
]

BACKUPS_SUBFOLDER: Final[str] = "Datacron Backups"
ONEDRIVE_SHORTCUT: Final[str] = "onedrive"
KIND_COMPANY: Final[str] = "onedrive_company"
KIND_PERSONAL: Final[str] = "onedrive_personal"
KIND_ONEDRIVE: Final[str] = "onedrive"
KIND_DRIVE: Final[str] = "drive"
KIND_REMOVABLE: Final[str] = "removable"

_ENV_COMPANY: Final[str] = "OneDriveCommercial"
_ENV_PERSONAL: Final[str] = "OneDriveConsumer"
_ENV_DEFAULT: Final[str] = "OneDrive"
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
_NETWORK_PREFIXES: Final[tuple[str, ...]] = ("\\\\", "//")
_DRIVE_REMOVABLE: Final[int] = 2
_DRIVE_FIXED: Final[int] = 3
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
# How long a look is waited for: when a page loads, and when a person pressed a button.
PAGE_LOOK_SECONDS: Final[float] = 3.0
ASKED_LOOK_SECONDS: Final[float] = 20.0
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
    return found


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

    It knows more folders than the command, whose rule and output do not change.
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


def bounded_look(
    subject: tuple[str, ...], probe: Callable[[], _Seen], *, seconds: float
) -> _Seen | None:
    """Return what ``probe`` saw, or ``None`` when no answer came within ``seconds``.

    ``probe`` only reads, since it may go on after the wait, and returns what it could
    not do rather than raising. One thread per ``subject`` runs at a time.
    """
    thread, found = _begin_look(subject, probe)
    thread.join(seconds)
    return cast("_Seen", found[0]) if found else None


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


def _is_prepared(folder: Path, identifier: str) -> bool:
    try:
        require_marked(folder, identifier)
    except (OSError, ValueError):  # a refusal, a locked volume, a disk that went away
        return False
    return True


def look_at_folder(folder: Path, identifier: str, *, seconds: float) -> FolderLook:
    """Say whether the folder prepared for a backup is there; never raises nor writes.

    ``absent`` covers every reason alike: an unplugged or locked disk, another disk
    under the letter, a folder that is gone. ``unknown`` means that no answer came
    within ``seconds``, which is no proof of absence: a sleeping disk may need longer.
    """
    thread, found = _begin_look(
        ("folder", str(folder), identifier), partial(_is_prepared, folder, identifier)
    )
    thread.join(seconds)
    if not found:
        return "unknown"
    return "ready" if found[0] else "absent"


def _can_be_proposed(drive: Path, vault_roots: Sequence[Path]) -> bool:
    try:
        # An empty card reader is no folder, and a locked disk raises.
        return drive.is_dir() and not any(same_volume(drive, root) for root in vault_roots)
    except (OSError, ValueError):
        return False


def _onedrive_rows(environ: Mapping[str, str]) -> list[Suggestion]:
    """Like ``onedrive_accounts``, one variable at a time: one that fails hides no other."""
    rows: list[Suggestion] = []
    seen: set[PurePath] = set()
    for variable, _kind in _ONEDRIVE_VARIABLES:
        try:
            accounts = onedrive_accounts({variable: environ.get(variable, "")})
        except (OSError, ValueError, RuntimeError):
            continue
        for item in accounts:
            if _spelled(item.path) not in seen:
                seen.add(_spelled(item.path))
                rows.append(Suggestion(item.kind, item.path / BACKUPS_SUBFOLDER))
    return rows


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
