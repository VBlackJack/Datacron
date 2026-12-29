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
"""Restore an archive into empty folders.

Nothing is ever overwritten. Everything is extracted and verified beside each target,
on its volume, and moved into place only once complete; a failure removes exactly what
this run created.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, Final
from uuid import uuid4

from datacron.backup import BackupError
from datacron.backup.archive import Manifest, Opener, extract_archive, verify_archive
from datacron.backup.destinations import drive_by_name, typed_folder, unknown_drive
from datacron.backup.layout import (
    DOCS_ROLE,
    LAYOUT_DUAL,
    LAYOUT_SINGLE,
    MEMORY_ROLE,
    ensure_allowed_path,
    ensure_writable,
    read_client_environments,
)
from datacron.backup.leftovers import remove_leftovers
from datacron.backup.settings import read_profiles
from datacron.bootstrap import initialize_vault
from datacron.core.config import (
    MEMORY_SUBFOLDER_NAME,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    Settings,
)
from datacron.core.durability import replace_with_windows_retry
from datacron.core.paths import (
    extended_length_path,
    is_link_stat,
    is_over_path_limit,
    is_within,
    long_paths_off,
    openable_path,
    strip_extended_length_prefix,
    strip_prefix_from_error,
)
from datacron.installers.env_merge import ENV_MEMORY_ROOT, ENV_VAULT_ROOT

__all__ = [
    "ImportResult",
    "check_target",
    "import_archive",
    "inside",
    "live_roots",
    "role_path",
    "temporary_folders",
]

_TEMPORARY_PREFIX: Final[str] = ".dc-import-"
_TEMPORARY_ID_CHARS: Final[int] = 8
_TEMPORARY_NAME: Final[re.Pattern[str]] = re.compile(
    rf"{re.escape(_TEMPORARY_PREFIX)}[0-9a-f]{{{_TEMPORARY_ID_CHARS}}}"
)
# Between two tries of a move that a scanner or an indexer holds back.
_MOVE_PAUSE_SECONDS: Final[float] = 0.5


@dataclass(frozen=True, slots=True)
class ImportResult:
    manifest: Manifest
    vault_root: Path
    memory_root: Path | None
    restored: bool
    renamed: tuple[tuple[str, str], ...] = ()
    merged_folders: tuple[tuple[str, str], ...] = ()
    # Restored files, or files to restore, a program cannot open while long paths are off.
    over_path_limit: int = 0


def role_path(result: ImportResult, role: str, relative: str) -> Path:
    """Return where a manifest folder lands under the restored roots."""
    memory = result.memory_root or result.vault_root
    root = memory if role == MEMORY_ROLE else result.vault_root
    return root.joinpath(*relative.split("/"))


def live_roots() -> list[Path]:
    """Return the folders of the vaults this computer is using, as far as it knows."""
    roots: list[Path] = []
    environments, _unreadable = read_client_environments(Path.cwd())
    for env in environments:
        for name in (ENV_VAULT_ROOT, ENV_MEMORY_ROOT):
            value = env.get(name)
            if isinstance(value, str) and value.strip():
                root = _live_root(value.strip())
                if root is not None:
                    roots.append(root)
    try:
        profiles = read_profiles()[0]
    except BackupError:
        return roots
    for profile in profiles.values():
        roots.extend(Path(folder) for folder in (profile.vault_root, profile.memory_root) if folder)
    return roots


def _live_root(text: str) -> Path | None:
    """Return the folder a client entry names, by its spelling when its disk does not answer."""
    try:
        typed = Path(text).expanduser()
    except RuntimeError:
        return None  # the home folder is unknown: no folder can be named
    try:
        return typed.resolve()
    except (OSError, RuntimeError, ValueError):
        # A locked or failing disk: the folder is still in use and stays protected.
        return strip_extended_length_prefix(Path(os.path.abspath(typed)))


def inside(folder: Path, root: Path) -> bool:
    """Whether ``folder`` is ``root`` or under it, by their spelling when a disk does not answer."""
    try:
        return is_within(folder, root)
    except (OSError, RuntimeError):
        return _spelled(folder).is_relative_to(_spelled(root))


def _spelled(path: Path) -> Path:
    """Return ``path`` absolute and in one case, from its text alone."""
    absolute = Path(os.path.abspath(os.path.expanduser(path)))
    return Path(os.path.normcase(strip_extended_length_prefix(absolute)))


def check_target(target: Path, in_use: Sequence[Path]) -> Path:
    """Return ``target`` resolved; refuse one that cannot receive a restore."""
    return _checked_target(target, in_use)


def _checked_target(target: Path, live_roots: Sequence[Path]) -> Path:
    # Before anything else: resolving or joining a path may drop the space or the dot.
    _refuse_trailing_names(target)
    raw = openable_path(target.expanduser())
    try:
        raw_stat = os.lstat(raw)
    except FileNotFoundError:
        raw_stat = None
    if raw_stat is not None and is_link_stat(raw_stat):
        raise BackupError("backup.error.link", path=str(raw))
    resolved = strip_extended_length_prefix(raw.resolve())
    home = Path.home().resolve()
    # A path that is not absolute would be restored under the current folder.
    if not resolved.is_absolute() or resolved in (home, resolved.parent):
        raise BackupError("backup.error.target_unsafe", path=str(resolved))
    # Again: a relative path or a junction can lead into such a folder.
    _refuse_trailing_names(resolved)
    on_disk = openable_path(resolved)
    if on_disk.exists() and (not on_disk.is_dir() or any(on_disk.iterdir())):
        raise BackupError("backup.error.target_not_empty", path=str(resolved))
    live = next((root for root in live_roots if inside(resolved, root)), None)
    if live is None:
        live = next(
            (
                folder
                for folder in resolved.parents
                if openable_path(folder / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).is_file()
            ),
            None,
        )
    if live is not None:
        raise BackupError("backup.error.target_in_vault", path=str(resolved), vault=str(live))
    ensure_allowed_path(resolved)
    return resolved


def _refuse_online(target: Path) -> None:
    """Refuse a folder that seems sent to the internet, typed or once links are followed.

    A path that cannot be resolved is left to the checks of the target.
    """
    try:
        typed = target.expanduser()
    except RuntimeError:
        return
    # A ".." may leave the folder a name stands for: only the resolved path can tell.
    try:
        # Made absolute from its text, so the names of the current folder count too.
        online = None if ".." in typed.parts else drive_by_name(typed_folder(typed))
    except OSError:
        return  # the current folder is gone
    if online is None:
        try:
            # The letter is judged first, from the text alone: a cloud drive may hang or fail.
            drive = unknown_drive(strip_extended_length_prefix(Path(os.path.abspath(typed))))
            if drive is None:
                resolved = strip_extended_length_prefix(openable_path(typed).resolve())
                online = drive_by_name(resolved)
                if online is None:
                    drive = unknown_drive(resolved)
        except (OSError, RuntimeError, ValueError):
            return
        if online is None:
            if drive is None:
                return
            raise BackupError(
                "backup.error.target_unknown_drive", path=str(typed), drive=str(drive)
            )
    raise BackupError("backup.error.target_online", path=str(typed), online=str(online))


def _refuse_online_targets(vault: Path, memory_vault: Path | None, *, allowed: bool) -> None:
    if allowed:
        return
    _refuse_online(vault)
    if memory_vault is not None:
        _refuse_online(memory_vault)


def _refuse_trailing_names(target: Path) -> None:
    """Refuse on Windows a folder name that ends with a space or a dot.

    Windows drops them from a plain path: its programs would open the folder beside it.
    The disk is not read: whether such a folder exists changes nothing.
    """
    names = target.parts[1:] if target.anchor else target.parts
    if os.name == "nt" and any(name != ".." and name.endswith((" ", ".")) for name in names):
        raise BackupError("backup.error.target_trailing", path=str(target))


def _count_over_limit(extracted: Path, target: Path) -> int:
    """Count the files under ``extracted`` whose path under ``target`` is over the limit."""
    return sum(
        is_over_path_limit(str(target / Path(folder).relative_to(extracted) / name))
        for folder, _folders, names in os.walk(extracted)
        for name in names
    )


def _count_expected(result: ImportResult) -> int:
    """Count the files of the manifest a plain program would not open once restored."""
    if not long_paths_off():
        return 0
    return sum(
        is_over_path_limit(str(role_path(result, entry.role, entry.path)))
        for entry in result.manifest.files
    )


def _create_parents(folder: Path, created: list[Path]) -> None:
    missing = [path for path in (folder, *folder.parents) if not path.exists()]
    for path in reversed(missing):
        path.mkdir()
        created.append(path)


def temporary_folders(place: Path) -> list[Path]:
    """Return the folders of ``place`` that a restore extracts into and has not removed."""
    try:
        with os.scandir(extended_length_path(place)) as scan:
            return [Path(entry.path) for entry in scan if _TEMPORARY_NAME.fullmatch(entry.name)]
    except OSError:
        return []


def _patiently(action: Callable[[], None], seconds: float, between: Callable[[], None]) -> None:
    """Run ``action``, trying again for ``seconds`` while the system holds what it moves."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            action()
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
        between()
        time.sleep(_MOVE_PAUSE_SECONDS)


def _move(source: Path, target: Path, seconds: float, between: Callable[[], None]) -> None:
    """Rename a folder, patiently."""
    _patiently(partial(replace_with_windows_retry, source, target), seconds, between)


def _commit(moves: list[tuple[Path, Path]], seconds: float, between: Callable[[], None]) -> None:
    """Move each extracted folder to its target, or leave every target as it was."""
    done: list[tuple[Path, Path, bool]] = []
    try:
        for temporary, target in moves:
            existed = target.is_dir()
            if existed:
                # Refuses a folder that stopped being empty.
                _patiently(target.rmdir, seconds, between)
            try:
                _move(temporary, target, seconds, between)
            except BaseException:
                if existed:
                    target.mkdir(exist_ok=True)
                raise
            done.append((temporary, target, existed))
    except BaseException:  # a stop asked for between two tries leaves nothing either
        for temporary, target, existed in reversed(done):
            _move(target, temporary, seconds, _go_on)
            if existed:
                target.mkdir()
        raise


def _go_on() -> None:
    """Nobody can stop what is under way."""


def _checked_targets(
    vault: Path, memory_vault: Path | None, live_roots: Sequence[Path]
) -> tuple[Path, Path | None]:
    """Return where to restore, refusing targets that hold something or overlap."""
    vault_root = _checked_target(vault, live_roots)
    memory_root = None if memory_vault is None else _checked_target(memory_vault, live_roots)
    if memory_root is not None and (
        is_within(memory_root, vault_root) or is_within(vault_root, memory_root)
    ):
        raise BackupError(
            "backup.error.targets_overlap", vault=str(vault_root), memory=str(memory_root)
        )
    return vault_root, memory_root


def import_archive(
    archive: Path,
    vault: Path,
    memory_vault: Path | None,
    settings: Settings,
    *,
    dry_run: bool = False,
    live_roots: Sequence[Path] = (),
    check: Callable[[], None] | None = None,
    on_file: Callable[[], None] | None = None,
    on_write: Callable[[], None] = _go_on,
    move_seconds: float = 0.0,
    between_moves: Callable[[], None] = _go_on,
    opener: Opener | None = None,
    allow_online: bool = False,
) -> ImportResult:
    """Verify ``archive`` and restore it into empty or missing folders.

    For a caller that someone waits for: ``check`` is called before each file of both
    passes and each of their chunks, ``on_file`` once per file of each pass,
    ``on_write`` when the first file is about to be written, and ``between_moves`` before
    the move into place and between two of its tries; ``check`` and ``between_moves``
    may raise to stop. A move that the system refuses is tried again for
    ``move_seconds``. ``opener``, when given, is read by both passes in place of
    ``archive``, which only names it. A folder that seems sent to the internet is
    refused unless ``allow_online``.
    """
    ensure_writable(settings)
    _refuse_online_targets(vault, memory_vault, allowed=allow_online)
    source = archive.expanduser().resolve()
    # Given only when asked for: without it, both passes are called as they always were.
    asked = (("check", check), ("on_file", on_file), ("opener", opener))
    watched: dict[str, Any] = {name: call for name, call in asked if call is not None}
    manifest = verify_archive(source, **watched)
    if manifest.layout == LAYOUT_DUAL and memory_vault is None:
        raise BackupError("backup.error.memory_target_required")
    if manifest.layout == LAYOUT_SINGLE and memory_vault is not None:
        raise BackupError("backup.error.memory_target_refused")
    vault_root, memory_root = _checked_targets(vault, memory_vault, live_roots)
    if dry_run:
        checked = ImportResult(manifest, vault_root, memory_root, restored=False)
        return replace(checked, over_path_limit=_count_expected(checked))

    targets = [vault_root] if memory_root is None else [vault_root, memory_root]
    created: list[Path] = []
    temporaries: list[Path] = []
    committed = False
    renamed: list[tuple[str, str]] = []
    merged: list[tuple[str, str]] = []
    over_limit = 0
    # What is restored may lie over the path limit of Windows even when the target
    # does not: every operation below goes through the form that has no limit.
    places = [extended_length_path(target) for target in targets]
    try:
        for place in places:
            _create_parents(place.parent, created)
            remove_leftovers(place.parent, _TEMPORARY_NAME)
            temporary = place.parent / (f"{_TEMPORARY_PREFIX}{uuid4().hex[:_TEMPORARY_ID_CHARS]}")
            temporary.mkdir()
            temporaries.append(temporary)
        docs, memory = temporaries[0], temporaries[-1]
        on_write()
        try:
            manifest, renamed, merged = extract_archive(
                source, {DOCS_ROLE: docs, MEMORY_ROLE: memory}, **watched
            )
        except FileExistsError as exc:
            raise BackupError("backup.error.name_collision", path=str(exc.filename)) from exc
        # Before the vault is completed: only the restored files are there.
        if long_paths_off():
            over_limit = sum(map(_count_over_limit, temporaries, targets))
        initialize_vault(memory, force=False)
        (memory / MEMORY_SUBFOLDER_NAME).mkdir(exist_ok=True)
        between_moves()
        _commit(
            list(zip(temporaries, map(openable_path, targets), strict=True)),
            move_seconds,
            between_moves,
        )
        committed = True
    except OSError as exc:
        strip_prefix_from_error(exc)
        raise
    finally:
        if not committed:
            for temporary in temporaries:
                shutil.rmtree(temporary, ignore_errors=True)
            for folder in reversed(created):
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
    return ImportResult(
        manifest,
        vault_root,
        memory_root,
        restored=True,
        renamed=tuple(renamed),
        merged_folders=tuple(merged),
        over_path_limit=over_limit,
    )
