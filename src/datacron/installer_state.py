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
"""What the Windows installer and the program tell each other.

The installer remembers the folders it was given under ``HKCU\\Software\\Datacron``
and gives them back to ``setup`` at every update. This module reads the folders the
assistants use today, answers the installer's questions about them, and keeps that
record in step. It never creates a registry key, and writes nothing when anything
is uncertain.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Protocol

from datacron.core.logger import get_logger
from datacron.installers.env_merge import env_flag_enabled, split_env_paths
from datacron.installers.mcp_clients import ClientTarget, MCPClientError, read_datacron_env

__all__ = [
    "MARKER_ENTRIES_WRITTEN",
    "MARKER_INDEX_NOT_BUILT",
    "MARKER_MEMORY_HIDDEN",
    "MARKER_NO_CLIENTS",
    "MARKER_READ_ONLY_KEPT",
    "MOVED_MEMORY",
    "MOVED_VAULT",
    "AssistantEntries",
    "AssistantEntry",
    "RegistryModule",
    "read_assistant_entries",
    "record_folders",
    "same_folder",
    "shared_state_lines",
]

_LOGGER = get_logger(__name__)

# The installer matches these lines word for word.
MARKER_NO_CLIENTS: Final[str] = "@@datacron:no_clients"
MARKER_MEMORY_HIDDEN: Final[str] = "@@datacron:memory_hidden"
MARKER_INDEX_NOT_BUILT: Final[str] = "@@datacron:index_not_built"
MARKER_ENTRIES_WRITTEN: Final[str] = "@@datacron:entries_written"
MARKER_READ_ONLY_KEPT: Final[str] = "@@datacron:read_only_kept"

# Which remembered folder a run replaced.
MOVED_VAULT: Final[str] = "vault"
MOVED_MEMORY: Final[str] = "memory"

STATE_KEY: Final[str] = "Software\\Datacron"
UNINSTALL_KEY: Final[str] = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Datacron_is1"
_INSTALL_LOCATION: Final[str] = "InstallLocation"
_INSTALLED_EXECUTABLE: Final[str] = "datacron.exe"
_VALUE_VAULT: Final[str] = "VaultRoot"
_VALUE_MEMORY: Final[str] = "MemoryVaultRoot"
_VALUE_RUNBOOK: Final[str] = "RunbookVaultRoot"
_VALUE_WRITE: Final[str] = "WriteToolsEnabled"

_ENV_VAULT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_MEMORY: Final[str] = "DATACRON_MEMORY_ROOT"
_ENV_RUNBOOK: Final[str] = "DATACRON_RUNBOOK_VAULT"
_ENV_WRITE: Final[str] = "DATACRON_WRITE_PATHS"
_ENV_READ_ONLY: Final[str] = "DATACRON_READ_ONLY"
_UNEXPANDED: Final[re.Pattern[str]] = re.compile(r"\$\{[^}]*\}|\$[A-Za-z_]|%[A-Za-z_][^%]*%")


class RegistryModule(Protocol):
    """Subset of :mod:`winreg` Datacron uses, so tests can stand in for it."""

    HKEY_CURRENT_USER: object
    KEY_READ: int
    KEY_SET_VALUE: int
    REG_EXPAND_SZ: int
    REG_SZ: int
    OpenKey: Callable[[object, str, int, int], AbstractContextManager[object]]
    CreateKeyEx: Callable[[object, str, int, int], AbstractContextManager[object]]
    QueryValueEx: Callable[[object, str], tuple[object, int]]
    SetValueEx: Callable[[object, str, int, int, str], None]
    DeleteValue: Callable[[object, str], None]


@dataclass(frozen=True, slots=True)
class AssistantEntry:
    """The folders and the write right of one Datacron entry of an assistant."""

    vault: Path
    memory: Path | None
    runbook: Path | None
    can_write: bool
    write_paths: tuple[Path, ...] = ()
    client_id: str = ""


@dataclass(frozen=True, slots=True)
class AssistantEntries:
    """The entries that could be read, and whether any could not."""

    entries: tuple[AssistantEntry, ...]
    uncertain: bool


def same_folder(first: str | Path, second: str | Path) -> bool:
    """Tell whether two spellings name the same folder."""
    left, right = Path(first).expanduser(), Path(second).expanduser()
    try:
        if left.exists() and right.exists():
            return os.path.samefile(left, right)
        return os.path.normcase(left.resolve()) == os.path.normcase(right.resolve())
    except (OSError, ValueError, RuntimeError):
        return os.path.normcase(left) == os.path.normcase(right)


def _folder(env: Mapping[str, object], name: str) -> tuple[Path | None, bool]:
    """Return the folder ``name`` holds and whether the value can be trusted."""
    value = env.get(name)
    if not isinstance(value, str) or not value.strip():
        return None, True
    path = Path(value.strip()).expanduser()
    if _UNEXPANDED.search(value) or not path.is_absolute():
        return None, False
    return path, True


def _entry(env: Mapping[str, object]) -> AssistantEntry | None:
    """Read one entry, or ``None`` when its folders cannot be told."""
    vault, vault_known = _folder(env, _ENV_VAULT)
    memory, memory_known = _folder(env, _ENV_MEMORY)
    runbook, runbook_known = _folder(env, _ENV_RUNBOOK)
    if vault is None or not (vault_known and memory_known and runbook_known):
        return None
    if memory is not None and same_folder(memory, vault):
        memory = None
    write_value = env.get(_ENV_WRITE)
    written = split_env_paths(write_value) if isinstance(write_value, str) else []
    return AssistantEntry(
        vault=vault,
        memory=memory,
        runbook=runbook,
        can_write=bool(written) and not env_flag_enabled(env.get(_ENV_READ_ONLY)),
        write_paths=tuple(Path(path) for path in written),
    )


def read_assistant_entries(targets: Sequence[ClientTarget]) -> AssistantEntries:
    """Read the Datacron entry of each target, read only; a broken file is skipped."""
    entries: list[AssistantEntry] = []
    uncertain = False
    for target in targets:
        try:
            env = read_datacron_env(target)
        except (MCPClientError, OSError, ValueError, RuntimeError) as exc:
            _LOGGER.warning("could not read %s: %s", target.config_path, exc)
            uncertain = True
            continue
        if env is None:
            continue
        entry = _entry(env)
        if entry is None:
            uncertain = True
        else:
            entries.append(replace(entry, client_id=target.client_id))
    return AssistantEntries(tuple(entries), uncertain)


def _same_optional(first: Path | None, second: Path | None) -> bool:
    if first is None or second is None:
        return first is None and second is None
    return same_folder(first, second)


def _shared_folders(entries: Sequence[AssistantEntry]) -> bool:
    """Tell whether every entry names the same vault and the same memory folder."""
    first = entries[0]
    return all(
        same_folder(entry.vault, first.vault) and _same_optional(entry.memory, first.memory)
        for entry in entries[1:]
    )


def _write_state(entries: Sequence[AssistantEntry]) -> str:
    rights = {entry.can_write for entry in entries}
    if len(rights) > 1:
        return "mixed"
    return "yes" if rights == {True} else "no"


def shared_state_lines(found: AssistantEntries) -> list[str]:
    """Return the four lines of ``installer-probe``."""
    entries = found.entries
    if not entries:
        state, vault, memory = ("mixed" if found.uncertain else "none"), "", ""
    elif _shared_folders(entries):
        state = "agreed"
        vault = str(entries[0].vault)
        memory = "" if entries[0].memory is None else str(entries[0].memory)
    else:
        state, vault, memory = "mixed", "", ""
    write = _write_state(entries) if entries else "no"
    return [f"state={state}", f"vault={vault}", f"memory={memory}", f"write={write}"]


def _recorded(winreg: RegistryModule, key: object, name: str) -> str | None:
    try:
        value, _kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    return str(value)


def _installed_copy(winreg: RegistryModule, executable: Path) -> bool:
    """Tell whether ``executable`` is the program the installer put on this account."""
    if executable.name.lower() != _INSTALLED_EXECUTABLE:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, 0, winreg.KEY_READ) as key:
            location = _recorded(winreg, key, _INSTALL_LOCATION)
    except FileNotFoundError:
        return False
    return bool(location) and same_folder(executable.parent, str(location))


def _record_folder(winreg: RegistryModule, key: object, name: str, folder: Path | None) -> bool:
    """Bring one recorded folder in step; return whether it changed."""
    recorded = _recorded(winreg, key, name)
    if folder is None:
        if recorded is None:
            return False
        winreg.DeleteValue(key, name)
        return True
    # Another spelling of the recorded folder stays: the installer compares text.
    if recorded and same_folder(recorded, folder):
        return False
    winreg.SetValueEx(key, name, 0, winreg.REG_SZ, str(folder))
    return True


def record_folders(
    load_winreg: Callable[[], RegistryModule], executable: Path, found: AssistantEntries
) -> str | None:
    """Keep the installer's remembered folders in step with the assistants.

    Return :data:`MOVED_VAULT` or :data:`MOVED_MEMORY` when a setting remembered
    from before was replaced, the vault first, else ``None``. Nothing is written
    unless every entry was read and names the same vault and memory folder, the
    running program is the installed copy, and the installer's key already exists.

    Raises:
        OSError: If the registry refuses a read or a write.
    """
    entries = found.entries
    if found.uncertain or not entries or not _shared_folders(entries):
        return None
    winreg = load_winreg()
    if not _installed_copy(winreg, executable):
        return None
    access = winreg.KEY_READ | winreg.KEY_SET_VALUE
    try:
        opened = winreg.OpenKey(winreg.HKEY_CURRENT_USER, STATE_KEY, 0, access)
    except FileNotFoundError:
        return None
    first = entries[0]
    with opened as key:
        remembered = _recorded(winreg, key, _VALUE_VAULT) is not None
        vault_moved = _record_folder(winreg, key, _VALUE_VAULT, first.vault)
        memory_moved = _record_folder(winreg, key, _VALUE_MEMORY, first.memory)
        if all(_same_optional(entry.runbook, first.runbook) for entry in entries):
            # The shortcuts hold no runbooks folder, so nothing has to be said of it.
            _record_folder(winreg, key, _VALUE_RUNBOOK, first.runbook)
        write = _write_state(entries)
        if write != "mixed":
            value = "1" if write == "yes" else "0"
            if _recorded(winreg, key, _VALUE_WRITE) != value:
                winreg.SetValueEx(key, _VALUE_WRITE, 0, winreg.REG_SZ, value)
    if not remembered:
        return None
    if vault_moved:
        return MOVED_VAULT
    return MOVED_MEMORY if memory_moved else None
