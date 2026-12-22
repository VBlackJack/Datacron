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
"""Which folders of a vault belong in an archive, and the refusals that guard every command.

The archive holds everything Datacron manages in the memory root and, from the documents
vault, only the write folders and the runbook vault: the rest is the owner's own documents.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from datacron.backup import BackupError, Notice
from datacron.core.config import (
    HISTORY_DIR_NAME,
    MEMORY_ROOT_SUBFOLDERS,
    OS_METADATA_FILENAME_PREFIX,
    OS_METADATA_FILENAMES,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    Settings,
    get_settings,
)
from datacron.core.logger import get_logger
from datacron.core.paths import is_link_stat, is_within
from datacron.core.policy import load_system_policy
from datacron.core.vault import SKIPPED_FOLDERS
from datacron.installers.env_merge import (
    ENV_MEMORY_ROOT,
    ENV_RUNBOOK_VAULT,
    ENV_VAULT_ROOT,
    ENV_WRITE_PATHS,
    env_names_vault,
    split_env_paths,
)
from datacron.installers.mcp_clients import (
    SCOPE_PROJECT,
    SCOPE_USER,
    MCPClientError,
    discover_unregistration_targets,
    read_datacron_like_servers,
)
from datacron.migration import should_skip_sidecar_file
from datacron.setup_wizard import default_write_paths

_LOGGER = get_logger("backup.layout")

__all__ = [
    "DOCS_ROLE",
    "LAYOUT_DUAL",
    "LAYOUT_SINGLE",
    "MEMORY_ROLE",
    "REASONS",
    "REASON_CHANGING",
    "REASON_DAMAGED_HISTORY",
    "REASON_DAMAGED_JOURNAL",
    "REASON_EMPTIED_MEMORY",
    "REASON_EMPTY_FOLDER",
    "REASON_LEFT_BY_MIGRATION",
    "REASON_LINK",
    "REASON_MISSING_FOLDER",
    "REASON_PENDING_OUTSIDE",
    "REASON_UNREADABLE",
    "REASON_UNSAFE_NAME",
    "ClientEnvironments",
    "Listed",
    "ProblemReport",
    "VaultSources",
    "count_documents_left_out",
    "discover_sources",
    "ensure_allowed_path",
    "ensure_writable",
    "iter_documents",
    "iter_history",
    "iter_vault_files",
    "memories_that_replaced",
    "read_client_environments",
    "still_listed",
]

MEMORY_ROLE: Final[str] = "memory"
DOCS_ROLE: Final[str] = "docs"

# Sidecar folders that describe this machine's processes, never the vault.
_MACHINE_SIDECAR_DIRS: Final[frozenset[str]] = frozenset({"logs", "scrubber"})
# Siblings left by an interrupted atomic write (see durability.atomic_durable_write).
_TEMPORARY_SUFFIX: Final[str] = ".tmp"
LAYOUT_SINGLE: Final[str] = "single"
LAYOUT_DUAL: Final[str] = "dual"
_HISTORY_NAME_LENGTH: Final[int] = 64
_HEX_DIGITS: Final[frozenset[str]] = frozenset("0123456789abcdef")
_MANAGED_TOP_NAMES: Final[tuple[str, ...]] = (*MEMORY_ROOT_SUBFOLDERS, SIDECAR_DIR_NAME)

REASON_UNSAFE_NAME: Final[str] = "unsafe_name"
REASON_EMPTIED_MEMORY: Final[str] = "emptied_memory"
REASON_PENDING_OUTSIDE: Final[str] = "pending_outside"
REASON_LEFT_BY_MIGRATION: Final[str] = "left_by_migration"
REASON_LINK: Final[str] = "link"
REASON_UNREADABLE: Final[str] = "unreadable"
REASON_CHANGING: Final[str] = "keeps_changing"
REASON_DAMAGED_HISTORY: Final[str] = "damaged_history"
REASON_DAMAGED_JOURNAL: Final[str] = "damaged_journal"
REASON_MISSING_FOLDER: Final[str] = "missing_folder"
REASON_EMPTY_FOLDER: Final[str] = "empty_folder"
REASONS: Final[frozenset[str]] = frozenset(
    {
        REASON_UNSAFE_NAME,
        REASON_EMPTIED_MEMORY,
        REASON_PENDING_OUTSIDE,
        REASON_LEFT_BY_MIGRATION,
        REASON_LINK,
        REASON_UNREADABLE,
        REASON_CHANGING,
        REASON_DAMAGED_HISTORY,
        REASON_DAMAGED_JOURNAL,
        REASON_MISSING_FOLDER,
        REASON_EMPTY_FOLDER,
    }
)
_VERSION_CONTROL_DIR: Final[str] = ".git"

ClientEnvironments = Callable[[Path], tuple[list[Mapping[str, object]], int]]
Report = Callable[[Path, str], None]
ProblemReport = Callable[[str, str, str], None]


@dataclass(frozen=True, slots=True)
class VaultSources:
    """The resolved folders one archive is built from."""

    vault_root: Path
    memory_root: Path | None
    write_folders: tuple[Path, ...]
    runbook_vault: Path | None
    # Folders that were asked for by name: missing or empty, the archive is incomplete.
    required: tuple[Path, ...] = ()
    # Folders the last complete archive held files from, judged the same way.
    held: tuple[Path, ...] = ()
    # Among them, those that were mount points then, and how many files each gave.
    held_mounts: tuple[Path, ...] = ()
    held_files: Mapping[str, int] = field(default_factory=dict)
    # When the last complete archive that held files from each was made.
    held_since: Mapping[str, str] = field(default_factory=dict)
    # Also take every other file of the documents vault.
    include_documents: bool = False

    @property
    def memory_base(self) -> Path:
        return self.memory_root or self.vault_root

    @property
    def layout(self) -> str:
        return LAYOUT_SINGLE if self.memory_root is None else LAYOUT_DUAL

    @property
    def sidecar(self) -> Path:
        return self.memory_base / SIDECAR_DIR_NAME

    @property
    def tracked(self) -> tuple[Path, ...]:
        """Every folder whose disappearance would make a later archive incomplete."""
        folders = [self.memory_base / name for name in MEMORY_ROOT_SUBFOLDERS]
        folders.extend(self.write_folders)
        if self.runbook_vault is not None:
            folders.append(self.runbook_vault)
        return tuple(dict.fromkeys(folders))


def ensure_writable(settings: Settings) -> None:
    """Refuse read-only mode: a consistent copy takes the writer lock inside the sidecar."""
    if settings.read_only:
        raise BackupError("backup.error.read_only")


def ensure_allowed_path(path: Path) -> None:
    """Refuse a destination or target outside the enterprise ``allowed_write_roots``."""
    _, policy = load_system_policy()
    if policy is None:
        return
    if policy.force_read_only:
        raise BackupError("backup.error.read_only")
    roots = policy.allowed_write_roots
    if roots and not any(is_within(path, root) for root in roots):
        raise BackupError(
            "backup.error.outside_allowed_roots",
            path=str(path),
            roots=", ".join(str(root) for root in roots),
        )


def read_client_environments(vault_root: Path) -> tuple[list[Mapping[str, object]], int]:
    """Return the environment of every Datacron client entry, and the unreadable configs.

    Read-only: a scheduled or terminal run does not see the variables a client passes
    to its server, so the write folders they declare are read from the configs.
    """
    environments: list[Mapping[str, object]] = []
    unreadable = 0
    try:
        targets = discover_unregistration_targets(
            scopes=(SCOPE_USER, SCOPE_PROJECT), project_dir=vault_root
        )
    except (OSError, ValueError, MCPClientError):
        return [], 1
    for target in targets:
        try:
            for server in read_datacron_like_servers(target):
                # No folder name holds a NUL: an entry with one says nothing usable.
                if any("\0" in str(value) for value in server.env.values()):
                    unreadable += 1
                else:
                    environments.append(server.env)
        except (OSError, ValueError, RecursionError, MCPClientError):
            unreadable += 1
    return environments, unreadable


def _declared_memories(vault: Path) -> list[Path] | None:
    """Return every memory vault declared for the documents vault ``vault``.

    From the settings and from the client entries of that vault. ``None`` when any
    of them cannot be read: nothing is concluded from partial knowledge.
    """
    try:
        environments, unreadable = read_client_environments(vault)
        settings = get_settings()
        declared = [
            _resolved(_text(env, ENV_MEMORY_ROOT) or vault)
            for env in environments
            if env_names_vault(env, vault)
        ]
        if settings.vault_root is not None and _resolved(settings.vault_root) == vault:
            declared.append(_resolved(settings.memory_root or vault))
    except Exception:  # whatever cannot be read, the answer is the same
        _LOGGER.warning("The declared memory vaults cannot be read", exc_info=True)
        return None
    return None if unreadable else declared


def memories_that_replaced(vault_root: Path, former_base: Path) -> list[Path]:
    """Return the memory vaults used instead of ``former_base``, when it was abandoned.

    Only positive evidence counts: the settings or a client entry of the documents
    vault ``vault_root`` name another memory vault, and none names ``former_base``.
    Two clients may well use two memory vaults, and a vault nobody declares may
    still be in use. Empty when ``former_base`` is not abandoned.
    """
    declared = _declared_memories(_resolved(vault_root))
    if not declared:
        return []
    held = os.path.normcase(_resolved(former_base))
    if held in {os.path.normcase(path) for path in declared}:
        return []
    return declared


def _text(env: Mapping[str, object], key: str) -> str | None:
    value = env.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _resolved(path: Path | str) -> Path:
    return Path(path).expanduser().resolve()


def _refuse_half_of_a_dual_vault(
    vault: Path,
    client_envs: list[Mapping[str, object]],
    matching: list[Mapping[str, object]],
) -> None:
    """Refuse a Single-Vault command when a client uses ``vault`` as one half of a pair."""
    for env in matching:
        declared = _text(env, ENV_MEMORY_ROOT)
        if declared is not None and _resolved(declared) != vault:
            raise BackupError("backup.error.memory_vault_missing", path=str(_resolved(declared)))
    for env in client_envs:
        named_memory = _text(env, ENV_MEMORY_ROOT)
        docs = _text(env, ENV_VAULT_ROOT)
        if named_memory and docs and _resolved(named_memory) == vault != _resolved(docs):
            raise BackupError("backup.error.docs_vault_missing", path=str(_resolved(docs)))


def _declared(
    settings: Settings, matching: list[Mapping[str, object]]
) -> tuple[list[Path], list[Path | None]]:
    """Return the write folders and runbook vaults named by settings, then by clients."""
    folders: list[Path] = [*settings.write_paths]
    runbooks: list[Path | None] = [settings.runbook_vault]
    for env in matching:
        declared = _text(env, ENV_WRITE_PATHS)
        if declared is not None:
            folders.extend(Path(part) for part in split_env_paths(declared))
        named_runbooks = _text(env, ENV_RUNBOOK_VAULT)
        if named_runbooks is not None:
            runbooks.append(Path(named_runbooks))
    return folders, runbooks


def discover_sources(
    vault_root: Path,
    memory_root: Path | None,
    settings: Settings,
    *,
    extra_write_folders: tuple[Path, ...] = (),
    runbook_vault: Path | None = None,
    stored_runbook_vault: Path | None = None,
    environments: ClientEnvironments | None = None,
) -> tuple[VaultSources, list[Notice]]:
    """Resolve every folder to archive, refusing a layout that would leave the memory out."""
    vault = _resolved(vault_root)
    memory = None if memory_root is None else _resolved(memory_root)
    if memory == vault:
        memory = None
    client_envs, unreadable = (environments or read_client_environments)(vault)
    notices: list[Notice] = []
    if unreadable:
        notices.append(Notice("backup.notice.client_config_unreadable", {"count": unreadable}))
    matching = [env for env in client_envs if env_names_vault(env, vault)]
    if memory is None:
        _refuse_half_of_a_dual_vault(vault, client_envs, matching)
    for root in (vault, memory):
        if root is not None and not root.is_dir():
            raise BackupError("backup.error.vault_missing", path=str(root))
    base = memory or vault
    if not (base / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).is_file():
        raise BackupError("backup.error.not_a_vault", path=str(base))

    defaults = default_write_paths(vault, memory)
    declared_folders, runbooks = _declared(settings, matching)
    # An explicit choice first, then what settings and clients say now, then what was stored.
    ordered_runbooks = [runbook_vault, *runbooks, stored_runbook_vault]
    chosen_runbooks = next((_resolved(path) for path in ordered_runbooks if path is not None), None)

    kept: dict[str, Path] = {}
    for folder in (*defaults, *declared_folders, *extra_write_folders):
        resolved = _resolved(folder)
        if is_within(resolved, vault) or is_within(resolved, base):
            kept.setdefault(os.path.normcase(resolved), resolved)
        elif resolved.is_dir():
            notices.append(Notice("backup.notice.write_folder_outside", {"path": str(resolved)}))
    by_default = {os.path.normcase(_resolved(path)) for path in defaults}
    required = [path for name, path in sorted(kept.items()) if name not in by_default]
    if chosen_runbooks is not None:
        required.append(chosen_runbooks)
    sources = VaultSources(
        vault,
        memory,
        tuple(sorted(kept.values())),
        chosen_runbooks,
        required=tuple(dict.fromkeys(required)),
    )
    return sources, notices


def _is_ignored_name(name: str) -> bool:
    if name.startswith(".") and name.endswith(_TEMPORARY_SUFFIX):
        return True
    return name.casefold() in OS_METADATA_FILENAMES or name.startswith(OS_METADATA_FILENAME_PREFIX)


# The names each folder lists, or None when it cannot be opened.
Listed = dict[Path, frozenset[str] | None]


def still_listed(path: Path, listed: Listed) -> bool:
    """Return whether the folder of ``path`` still names it, or cannot say.

    Windows answers "not found" for a path that is too long, or whose name ends
    with a dot or a space: only the listing tells such an entry from a deleted one.
    """
    parent = path.parent
    if parent == path:
        return False
    if parent not in listed:
        try:
            with os.scandir(parent) as scan:
                listed[parent] = frozenset(entry.name for entry in scan)
        except FileNotFoundError:
            return still_listed(parent, listed)
        except OSError:
            listed[parent] = None
    names = listed[parent]
    return names is None or path.name in names


def _listing(folder: Path, report: Report) -> Iterator[tuple[Path, str, os.stat_result]]:
    """Yield the entries of one folder in name order, with their status."""
    try:
        with os.scandir(folder) as scan:
            entries = sorted(scan, key=lambda entry: entry.name)
    except FileNotFoundError:
        if still_listed(folder, {}):
            report(folder, REASON_UNREADABLE)
        return
    except OSError:
        report(folder, REASON_UNREADABLE)
        return
    for entry in entries:
        path = folder / entry.name
        try:
            # Comes with the listing on Windows, so it costs no extra file access.
            yield path, entry.name, entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            report(path, REASON_UNREADABLE)


def _opened_as_another(name: str) -> bool:
    """Whether Windows drops the end of this folder name and opens a neighbour instead."""
    return sys.platform == "win32" and name.endswith((".", " "))


def _walk(
    root: Path, skip: Callable[[Path, bool], bool], report: Report
) -> Iterator[tuple[Path, os.stat_result]]:
    """Yield the regular files under ``root`` with their status; a link is never followed."""
    try:
        root_stat = os.lstat(root)
    except FileNotFoundError:
        if still_listed(root, {}):
            report(root, REASON_UNREADABLE)
        return
    except OSError:
        report(root, REASON_UNREADABLE)
        return
    if is_link_stat(root_stat):
        report(root, REASON_LINK)
        return
    if not stat.S_ISDIR(root_stat.st_mode):
        return
    pending = [root]
    while pending:
        current = pending.pop()
        for path, name, entry_stat in _listing(current, report):
            is_dir = stat.S_ISDIR(entry_stat.st_mode)
            if skip(path, is_dir):
                continue
            if is_link_stat(entry_stat):
                report(path, REASON_LINK)
            elif is_dir and _opened_as_another(name):
                report(path, REASON_UNSAFE_NAME)
            elif is_dir:
                pending.append(path)
            elif stat.S_ISREG(entry_stat.st_mode) and not _is_ignored_name(name):
                yield path, entry_stat


def _skip_nothing(_path: Path, _is_dir: bool) -> bool:
    return False


def _skip_sidecar(sidecar: Path) -> Callable[[Path, bool], bool]:
    def skip(path: Path, is_dir: bool) -> bool:
        relative = path.relative_to(sidecar)
        top = relative.parts[0]
        if top in _MACHINE_SIDECAR_DIRS or top == HISTORY_DIR_NAME:
            return True
        return should_skip_sidecar_file(relative) and (not is_dir or len(relative.parts) == 1)

    return skip


def _skip_vault_top(vault_root: Path, excluded: frozenset[str]) -> Callable[[Path, bool], bool]:
    def skip(path: Path, is_dir: bool) -> bool:
        return is_dir and path.parent == vault_root and path.name in excluded

    return skip


def iter_vault_files(
    sources: VaultSources, report: ProblemReport
) -> Iterator[tuple[str, str, Path, os.stat_result]]:
    """Yield ``(role, relative posix path, file, status)`` for every file but history blobs.

    ``report`` is told the role, relative path and reason of every entry left aside.
    """
    base = sources.memory_base
    seen: set[tuple[str, str]] = set()
    managed = [base / name for name in _MANAGED_TOP_NAMES]

    def walk(
        role: str, root: Path, start: Path, skip: Callable[[Path, bool], bool]
    ) -> Iterator[tuple[str, str, Path, os.stat_result]]:
        def odd(path: Path, reason: str) -> None:
            report(role, path.relative_to(root).as_posix(), reason)

        for path, entry_stat in _walk(start, skip, odd):
            relative = path.relative_to(root).as_posix()
            if (role, relative) not in seen:
                seen.add((role, relative))
                yield role, relative, path, entry_stat

    for name in MEMORY_ROOT_SUBFOLDERS:
        yield from walk(MEMORY_ROLE, base, base / name, _skip_nothing)
    yield from walk(MEMORY_ROLE, base, sources.sidecar, _skip_sidecar(sources.sidecar))

    extras = list(sources.write_folders)
    if sources.runbook_vault is not None:
        extras.append(sources.runbook_vault)
    for folder in extras:
        if any(is_within(folder, root) for root in managed):
            continue
        if sources.memory_root is not None and is_within(folder, base):
            # A write folder elsewhere in the memory vault; the managed folders were walked.
            skip = _skip_vault_top(base, frozenset(_MANAGED_TOP_NAMES))
            yield from walk(MEMORY_ROLE, base, folder, skip)
        elif is_within(folder, sources.vault_root):
            # In a Dual-Vault layout the docs vault's managed names are shadowed by
            # the memory vault; in a Single-Vault one they were walked above.
            excluded = SKIPPED_FOLDERS | frozenset(_MANAGED_TOP_NAMES)
            skip = _skip_vault_top(sources.vault_root, excluded)
            yield from walk(DOCS_ROLE, sources.vault_root, folder, skip)


def _shadowed_top_names(sources: VaultSources) -> frozenset[str]:
    """Name the top folders of the documents vault that are not documents.

    In a single vault the managed folders are the memory, walked as such; in a dual
    one only the documents sidecar, its index and locks, stays out.
    """
    if sources.memory_root is None:
        return frozenset(_MANAGED_TOP_NAMES)
    return frozenset({SIDECAR_DIR_NAME})


def iter_documents(sources: VaultSources, report: ProblemReport) -> Iterator[tuple[str, str, Path]]:
    """Yield every file of the documents vault but version control and managed folders."""
    root = sources.vault_root
    shadowed = _shadowed_top_names(sources)

    def skip(path: Path, is_dir: bool) -> bool:
        if is_dir and path.name == _VERSION_CONTROL_DIR:
            return True
        if path.parent == root and path.name.casefold() in shadowed:
            return True
        return path == sources.memory_root

    def odd(path: Path, reason: str) -> None:
        report(DOCS_ROLE, path.relative_to(root).as_posix(), reason)

    for path, _status in _walk(root, skip, odd):
        yield DOCS_ROLE, path.relative_to(root).as_posix(), path


def iter_history(sources: VaultSources) -> Iterator[tuple[str, str, Path]]:
    """Yield the content-addressed history blobs, which never change once written."""
    history = sources.sidecar / HISTORY_DIR_NAME
    try:
        history_stat = os.lstat(history)
    except FileNotFoundError:
        return
    if is_link_stat(history_stat):
        raise BackupError("backup.error.link", path=str(history))
    with os.scandir(history) as scan:
        names = sorted(entry.name for entry in scan)
    for name in names:
        if len(name) == _HISTORY_NAME_LENGTH and set(name) <= _HEX_DIGITS:
            yield MEMORY_ROLE, f"{SIDECAR_DIR_NAME}/{HISTORY_DIR_NAME}/{name}", history / name


def count_documents_left_out(sources: VaultSources, included: set[tuple[str, str]]) -> int:
    """Count the documents-vault notes the archive does not hold, to say so out loud."""
    skip_named = _skip_vault_top(sources.vault_root, SKIPPED_FOLDERS | _shadowed_top_names(sources))

    def skip_top(path: Path, is_dir: bool) -> bool:
        return path == sources.memory_root or skip_named(path, is_dir)

    count = 0
    for path, _status in _walk(sources.vault_root, skip_top, lambda _path, _reason: None):
        if path.suffix.casefold() != ".md":
            continue
        if (DOCS_ROLE, path.relative_to(sources.vault_root).as_posix()) not in included:
            count += 1
    return count
