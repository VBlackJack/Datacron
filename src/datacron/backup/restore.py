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

import hashlib
import os
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import uuid4

from datacron.backup import BackupError
from datacron.backup.archive import Manifest, extract_archive, verify_archive
from datacron.backup.layout import (
    DOCS_ROLE,
    LAYOUT_DUAL,
    LAYOUT_SINGLE,
    MEMORY_ROLE,
    ensure_allowed_path,
    ensure_writable,
)
from datacron.backup.leftovers import remove_leftovers
from datacron.bootstrap import initialize_vault
from datacron.core.config import (
    MEMORY_SUBFOLDER_NAME,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    Settings,
)
from datacron.core.durability import replace_with_windows_retry
from datacron.core.paths import is_link_stat, is_within

__all__ = ["ImportResult", "import_archive", "role_path"]

_TEMPORARY_PREFIX: Final[str] = ".dc-import-"
_TEMPORARY_ID_CHARS: Final[int] = 8
_TEMPORARY_NAME: Final[re.Pattern[str]] = re.compile(
    rf"{re.escape(_TEMPORARY_PREFIX)}[0-9a-f]{{{_TEMPORARY_ID_CHARS}}}"
)


@dataclass(frozen=True, slots=True)
class ImportResult:
    manifest: Manifest
    vault_root: Path
    memory_root: Path | None
    restored: bool
    renamed: tuple[tuple[str, str], ...] = ()


def role_path(result: ImportResult, role: str, relative: str) -> Path:
    """Return where a manifest folder lands under the restored roots."""
    memory = result.memory_root or result.vault_root
    root = memory if role == MEMORY_ROLE else result.vault_root
    return root.joinpath(*relative.split("/"))


def _checked_target(target: Path, live_roots: Sequence[Path]) -> Path:
    raw = target.expanduser()
    try:
        raw_stat = os.lstat(raw)
    except FileNotFoundError:
        raw_stat = None
    if raw_stat is not None and is_link_stat(raw_stat):
        raise BackupError("backup.error.link", path=str(raw))
    resolved = raw.resolve()
    if resolved == Path.home().resolve() or resolved == resolved.parent:
        raise BackupError("backup.error.target_unsafe", path=str(resolved))
    if resolved.exists() and (not resolved.is_dir() or any(resolved.iterdir())):
        raise BackupError("backup.error.target_not_empty", path=str(resolved))
    live = next((root for root in live_roots if is_within(resolved, root)), None)
    if live is None:
        live = next(
            (
                folder
                for folder in resolved.parents
                if (folder / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).is_file()
            ),
            None,
        )
    if live is not None:
        raise BackupError("backup.error.target_in_vault", path=str(resolved), vault=str(live))
    ensure_allowed_path(resolved)
    return resolved


def _create_parents(folder: Path, created: list[Path]) -> None:
    missing = [path for path in (folder, *folder.parents) if not path.exists()]
    for path in reversed(missing):
        path.mkdir()
        created.append(path)


def _commit(moves: list[tuple[Path, Path]]) -> None:
    """Move each extracted folder to its target, or leave every target as it was."""
    done: list[tuple[Path, Path, bool]] = []
    try:
        for temporary, target in moves:
            existed = target.is_dir()
            if existed:
                target.rmdir()  # refuses a folder that stopped being empty
            try:
                replace_with_windows_retry(temporary, target)
            except OSError:
                if existed:
                    target.mkdir(exist_ok=True)
                raise
            done.append((temporary, target, existed))
    except OSError:
        for temporary, target, existed in reversed(done):
            replace_with_windows_retry(target, temporary)
            if existed:
                target.mkdir()
        raise


def _explain_interrupted(manifest: Manifest, vault: Path, memory_vault: Path) -> None:
    """Refuse by name when a dual import was stopped between its two moves.

    The documents folder is moved first. It is recognised only when it holds exactly
    the documents of this archive, so that deleting it can lose nothing.
    """
    filled = vault.expanduser().resolve()
    missing = memory_vault.expanduser().resolve()
    if missing.exists() and (not missing.is_dir() or any(missing.iterdir())):
        return
    expected = {entry.path: entry for entry in manifest.files if entry.role == DOCS_ROLE}
    found = 0
    for path in filled.rglob("*"):
        if path.is_dir():
            continue
        entry = expected.get(path.relative_to(filled).as_posix())
        if entry is None or path.stat().st_size != entry.size:
            return
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry.sha256:
                return
        found += 1
    if expected and found == len(expected):
        raise BackupError(
            "backup.error.import_interrupted", filled=str(filled), missing=str(missing)
        )


def _checked_targets(
    manifest: Manifest, vault: Path, memory_vault: Path | None, live_roots: Sequence[Path]
) -> tuple[Path, Path | None]:
    """Return where to restore, refusing targets that hold something or overlap."""
    try:
        vault_root = _checked_target(vault, live_roots)
    except BackupError as exc:
        if exc.key == "backup.error.target_not_empty" and memory_vault is not None:
            _explain_interrupted(manifest, vault, memory_vault)
        raise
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
) -> ImportResult:
    """Verify ``archive`` and restore it into empty or missing folders."""
    ensure_writable(settings)
    source = archive.expanduser().resolve()
    manifest = verify_archive(source)
    if manifest.layout == LAYOUT_DUAL and memory_vault is None:
        raise BackupError("backup.error.memory_target_required")
    if manifest.layout == LAYOUT_SINGLE and memory_vault is not None:
        raise BackupError("backup.error.memory_target_refused")
    vault_root, memory_root = _checked_targets(manifest, vault, memory_vault, live_roots)
    if dry_run:
        return ImportResult(manifest, vault_root, memory_root, restored=False)

    targets = [vault_root] if memory_root is None else [vault_root, memory_root]
    created: list[Path] = []
    temporaries: list[Path] = []
    committed = False
    renamed: list[tuple[str, str]] = []
    try:
        for target in targets:
            _create_parents(target.parent, created)
            remove_leftovers(target.parent, _TEMPORARY_NAME)
            temporary = target.parent / (f"{_TEMPORARY_PREFIX}{uuid4().hex[:_TEMPORARY_ID_CHARS]}")
            temporary.mkdir()
            temporaries.append(temporary)
        docs, memory = temporaries[0], temporaries[-1]
        try:
            manifest, renamed = extract_archive(source, {DOCS_ROLE: docs, MEMORY_ROLE: memory})
        except FileExistsError as exc:
            raise BackupError("backup.error.name_collision", path=str(exc.filename)) from exc
        initialize_vault(memory, force=False)
        (memory / MEMORY_SUBFOLDER_NAME).mkdir(exist_ok=True)
        _commit(list(zip(temporaries, targets, strict=True)))
        committed = True
    finally:
        if not committed:
            for temporary in temporaries:
                shutil.rmtree(temporary, ignore_errors=True)
            for folder in reversed(created):
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
    return ImportResult(manifest, vault_root, memory_root, restored=True, renamed=tuple(renamed))
