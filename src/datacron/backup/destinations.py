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
checking a destination never waits on a server.
"""

from __future__ import annotations

import ctypes
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Final
from uuid import uuid4

from datacron.backup import BackupError
from datacron.backup.layout import ensure_allowed_path
from datacron.core.paths import is_within, strip_extended_length_prefix

__all__ = [
    "BACKUPS_SUBFOLDER",
    "MARKER_NAME",
    "ONEDRIVE_SHORTCUT",
    "Suggestion",
    "check_destination",
    "fixed_drives",
    "is_network_path",
    "is_synced",
    "mark_destination",
    "onedrive_accounts",
    "require_marked",
    "resolve_destination",
    "same_volume",
    "suggestions",
]

BACKUPS_SUBFOLDER: Final[str] = "Datacron Backups"
ONEDRIVE_SHORTCUT: Final[str] = "onedrive"
KIND_COMPANY: Final[str] = "onedrive_company"
KIND_PERSONAL: Final[str] = "onedrive_personal"
KIND_ONEDRIVE: Final[str] = "onedrive"
KIND_DRIVE: Final[str] = "drive"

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
_NETWORK_PREFIXES: Final[tuple[str, ...]] = ("\\\\", "//")
_DRIVE_FIXED: Final[int] = 3
MARKER_NAME: Final[str] = ".datacron-backup-destination"
_MARKER_PATTERN: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{32}")
_DRIVE_LETTERS: Final[str] = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

DriveLister = Callable[[], Sequence[Path]]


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


def fixed_drives() -> list[Path]:
    """Return the fixed drives of a Windows computer; elsewhere none is guessed."""
    drives: list[Path] = []
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        mask = kernel32.GetLogicalDrives()
        for index, letter in enumerate(_DRIVE_LETTERS):
            root = f"{letter}:\\"
            if mask & (1 << index) and kernel32.GetDriveTypeW(root) == _DRIVE_FIXED:
                drives.append(Path(root))
    return drives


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
