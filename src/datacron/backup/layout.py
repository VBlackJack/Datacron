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
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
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
)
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
    discover_unregistration_targets,
    read_datacron_like_servers,
)
from datacron.migration import should_skip_sidecar_file
from datacron.setup_wizard import default_write_paths

__all__ = [
    "DOCS_ROLE",
    "MEMORY_ROLE",
    "ClientEnvironments",
    "VaultSources",
    "count_documents_left_out",
    "discover_sources",
    "ensure_allowed_path",
    "ensure_writable",
    "iter_history",
    "iter_vault_files",
    "read_client_environments",
]

MEMORY_ROLE: Final[str] = "memory"
DOCS_ROLE: Final[str] = "docs"

# Sidecar folders that describe this machine's processes, never the vault.
_MACHINE_SIDECAR_DIRS: Final[frozenset[str]] = frozenset({"logs", "scrubber"})
# Siblings left by an interrupted atomic write (see durability.atomic_durable_write).
_TEMPORARY_SUFFIX: Final[str] = ".tmp"
_HISTORY_NAME_LENGTH: Final[int] = 64
_HEX_DIGITS: Final[frozenset[str]] = frozenset("0123456789abcdef")
_MANAGED_TOP_NAMES: Final[tuple[str, ...]] = (*MEMORY_ROOT_SUBFOLDERS, SIDECAR_DIR_NAME)

ClientEnvironments = Callable[[Path], tuple[list[Mapping[str, object]], int]]


@dataclass(frozen=True, slots=True)
class VaultSources:
    """The resolved folders one archive is built from."""

    vault_root: Path
    memory_root: Path | None
    write_folders: tuple[Path, ...]
    runbook_vault: Path | None

    @property
    def memory_base(self) -> Path:
        return self.memory_root or self.vault_root

    @property
    def layout(self) -> str:
        return "single" if self.memory_root is None else "dual"

    @property
    def sidecar(self) -> Path:
        return self.memory_base / SIDECAR_DIR_NAME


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
    except (OSError, ValueError):
        return [], 1
    for target in targets:
        try:
            environments.extend(server.env for server in read_datacron_like_servers(target))
        except (OSError, ValueError):
            unreadable += 1
    return environments, unreadable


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


def discover_sources(
    vault_root: Path,
    memory_root: Path | None,
    settings: Settings,
    *,
    extra_write_folders: tuple[Path, ...] = (),
    runbook_vault: Path | None = None,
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
    base = memory or vault
    if not (base / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).is_file():
        raise BackupError("backup.error.not_a_vault", path=str(base))

    folders: list[Path] = [*default_write_paths(vault, memory), *extra_write_folders]
    folders.extend(settings.write_paths)
    runbooks = [runbook_vault, settings.runbook_vault]
    for env in matching:
        declared = _text(env, ENV_WRITE_PATHS)
        if declared is not None:
            folders.extend(Path(part) for part in split_env_paths(declared))
        named_runbooks = _text(env, ENV_RUNBOOK_VAULT)
        if named_runbooks is not None:
            runbooks.append(Path(named_runbooks))
    chosen_runbooks = next((_resolved(path) for path in runbooks if path is not None), None)

    kept: dict[str, Path] = {}
    for folder in folders:
        resolved = _resolved(folder)
        if is_within(resolved, vault) or is_within(resolved, base):
            kept.setdefault(os.path.normcase(resolved), resolved)
        elif resolved.is_dir():
            notices.append(Notice("backup.notice.write_folder_outside", {"path": str(resolved)}))
    return VaultSources(vault, memory, tuple(sorted(kept.values())), chosen_runbooks), notices


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _is_ignored_name(name: str) -> bool:
    if name.startswith(".") and name.endswith(_TEMPORARY_SUFFIX):
        return True
    return name.casefold() in OS_METADATA_FILENAMES or name.startswith(OS_METADATA_FILENAME_PREFIX)


def _refuse_link(path: Path, entry_stat: os.stat_result) -> None:
    if is_link_stat(entry_stat):
        raise BackupError("backup.error.link", path=str(path))


def _walk(root: Path, skip: Callable[[Path, bool], bool]) -> Iterator[Path]:
    """Yield the regular files under ``root``; a link anywhere is refused, never followed."""
    root_stat = _lstat(root)
    if root_stat is None:
        return
    _refuse_link(root, root_stat)
    if not stat.S_ISDIR(root_stat.st_mode):
        return
    pending = [root]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as scan:
                names = sorted(entry.name for entry in scan)
        except FileNotFoundError:
            continue
        for name in names:
            path = current / name
            entry_stat = _lstat(path)
            if entry_stat is None:
                continue
            is_dir = stat.S_ISDIR(entry_stat.st_mode)
            if skip(path, is_dir):
                continue
            _refuse_link(path, entry_stat)
            if is_dir:
                pending.append(path)
            elif stat.S_ISREG(entry_stat.st_mode) and not _is_ignored_name(name):
                yield path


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


def iter_vault_files(sources: VaultSources) -> Iterator[tuple[str, str, Path]]:
    """Yield ``(role, relative posix path, file)`` for every file but the history blobs."""
    base = sources.memory_base
    seen: set[tuple[str, str]] = set()
    managed = [base / name for name in _MANAGED_TOP_NAMES]

    def emit(role: str, root: Path, path: Path) -> Iterator[tuple[str, str, Path]]:
        relative = path.relative_to(root).as_posix()
        if (role, relative) not in seen:
            seen.add((role, relative))
            yield role, relative, path

    for name in MEMORY_ROOT_SUBFOLDERS:
        for path in _walk(base / name, _skip_nothing):
            yield from emit(MEMORY_ROLE, base, path)
    for path in _walk(sources.sidecar, _skip_sidecar(sources.sidecar)):
        yield from emit(MEMORY_ROLE, base, path)

    extras = list(sources.write_folders)
    if sources.runbook_vault is not None:
        extras.append(sources.runbook_vault)
    for folder in extras:
        if any(is_within(folder, root) for root in managed):
            continue
        if sources.memory_root is not None and is_within(folder, base):
            # A write folder elsewhere in the memory vault; the managed folders were walked.
            for path in _walk(folder, _skip_vault_top(base, frozenset(_MANAGED_TOP_NAMES))):
                yield from emit(MEMORY_ROLE, base, path)
        elif is_within(folder, sources.vault_root):
            # In a Dual-Vault layout the docs vault's managed names are shadowed by
            # the memory vault; in a Single-Vault one they were walked above.
            excluded = SKIPPED_FOLDERS | frozenset(_MANAGED_TOP_NAMES)
            for path in _walk(folder, _skip_vault_top(sources.vault_root, excluded)):
                yield from emit(DOCS_ROLE, sources.vault_root, path)


def iter_history(sources: VaultSources) -> Iterator[tuple[str, str, Path]]:
    """Yield the content-addressed history blobs, which never change once written."""
    history = sources.sidecar / HISTORY_DIR_NAME
    history_stat = _lstat(history)
    if history_stat is None:
        return
    _refuse_link(history, history_stat)
    with os.scandir(history) as scan:
        names = sorted(entry.name for entry in scan)
    for name in names:
        if len(name) == _HISTORY_NAME_LENGTH and set(name) <= _HEX_DIGITS:
            yield MEMORY_ROLE, f"{SIDECAR_DIR_NAME}/{HISTORY_DIR_NAME}/{name}", history / name


def count_documents_left_out(sources: VaultSources, included: set[tuple[str, str]]) -> int:
    """Count the documents-vault notes the archive does not hold, to say so out loud."""
    excluded = SKIPPED_FOLDERS | frozenset(_MANAGED_TOP_NAMES)
    skip_top = _skip_vault_top(sources.vault_root, excluded)

    def skip(path: Path, is_dir: bool) -> bool:
        entry_stat = _lstat(path)
        return entry_stat is None or is_link_stat(entry_stat) or skip_top(path, is_dir)

    count = 0
    for path in _walk(sources.vault_root, skip):
        if path.suffix.casefold() != ".md":
            continue
        if (DOCS_ROLE, path.relative_to(sources.vault_root).as_posix()) not in included:
            count += 1
    return count
