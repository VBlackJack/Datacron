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
"""The walk admission answers like the note-by-note one, without its realpaths."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from datacron.core.config import Settings
from datacron.core.paths import FILE_ATTRIBUTE_REPARSE_POINT
from datacron.core.scope import (
    ConjunctiveVaultScope,
    NoteAdmissionPolicy,
    ScopedVaultReader,
    SingleTenantVaultScope,
    VaultScope,
)
from datacron.core.vault import SKIPPED_FOLDERS, FilesystemVaultReader

_POLICY = NoteAdmissionPolicy(
    excluded_folders=SKIPPED_FOLDERS | frozenset({"private"}),
    excluded_files=frozenset({"secret.md"}),
)


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Note\n", encoding="utf-8")
    return path


def _directory_link(link: Path, target: Path) -> bool:
    """Create a directory symlink or an NTFS junction; False where neither is allowed."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except OSError:
        if os.name != "nt":
            return False
    shell = os.environ.get("COMSPEC", "cmd.exe")
    made = subprocess.run(
        [shell, "/c", "mklink", "/J", str(link), str(target)], check=False, capture_output=True
    )
    return made.returncode == 0


def _scope(vault: Path, **settings: Any) -> SingleTenantVaultScope:
    return SingleTenantVaultScope(
        vault, Settings(read_paths=[vault], vault_root=vault, **settings), _POLICY
    )


def _candidate_pairs(vault: Path, outside: Path) -> list[tuple[str, Path]]:
    names = [
        "plain.md",
        "notes/with space.md",
        "notes/nested/deeper/accentué.md",
        "notes/UPPER.MD",
        "notes/Mixed.Md",
        "notes/secret.md",
        "notes/SECRET.md.bak.md",
        "private/excluded.md",
        "Private2/kept.md",
        "node_modules/excluded.md",
        ".hidden/dotted.md",
        "notes/not-a-note.txt",
        "notes/#odd [name] (1) %.md",
        "shared/masked.md",
        "_memory/in-docs.md",
    ]
    for name in names:
        _write(vault / name)
    _write(outside / "evil.md")
    (vault / "notes" / "folder.md").mkdir()
    pairs = [(name, vault / name) for name in names]
    pairs += [
        ("notes/folder.md", vault / "notes" / "folder.md"),
        ("notes/gone.md", vault / "notes" / "gone.md"),
        ("notes/other.md", vault / "plain.md"),
        ("PLAIN.md", vault / "plain.md"),
        ("plain.md", vault / "PLAIN.md"),
        ("Notes/with space.md", vault / "Notes" / "with space.md"),
        ("notes\\with space.md", vault / "notes" / "with space.md"),
        ("evil.md", outside / "evil.md"),
        ("../outside/evil.md", vault / ".." / "outside" / "evil.md"),
    ]
    if _directory_link(vault / "escape", outside):
        pairs.append(("escape/evil.md", vault / "escape" / "evil.md"))
        _directory_link(vault / "clean", vault / "private")
        pairs.append(("clean/excluded.md", vault / "clean" / "excluded.md"))
    try:
        (vault / "notes" / "linked.md").symlink_to(outside / "evil.md")
        pairs.append(("notes/linked.md", vault / "notes" / "linked.md"))
        (vault / "notes" / "alias.md").symlink_to(vault / "plain.md")
        pairs.append(("notes/alias.md", vault / "notes" / "alias.md"))
    except OSError:
        pass  # File symlinks need a privilege on Windows.
    return pairs


@pytest.mark.parametrize("layout", ["single", "mounted"])
def test_walk_admission_answers_like_note_by_note(tmp_path: Path, layout: str) -> None:
    root = tmp_path.resolve()
    vault, outside = root / "vault", root / "outside"
    vault.mkdir()
    pairs = _candidate_pairs(vault, outside)
    if layout == "single":
        scope = _scope(vault)
    else:
        memory, extra = root / "memory", root / "extra"
        for path, rel_path in (
            (memory / "_memory" / "fact.md", "_memory/fact.md"),
            (memory / "loose.md", "loose.md"),
            (extra / "doc.md", "shared/doc.md"),
        ):
            pairs.append((rel_path, _write(path)))
        scope = _scope(vault, memory_root=memory, extra_read_vaults={"shared": extra})

    admits = scope.walk_admission()
    answers = {(rel, path): admits(rel, path) for rel, path in pairs}
    expected = {(rel, path): scope.admits_walked_note(rel, path) for rel, path in pairs}

    assert answers == expected
    assert any(answers.values())
    assert not all(answers.values())


async def test_an_ordinary_walk_resolves_folders_and_no_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path.resolve() / "vault"
    for folder in range(3):
        for note in range(20):
            _write(vault / f"folder{folder}" / f"note{note}.md")
    reader = ScopedVaultReader(
        FilesystemVaultReader(vault, admission_policy=_POLICY, read_only=True), _scope(vault)
    )
    resolved: list[Path] = []
    original = Path.resolve

    def counting(self: Path, strict: bool = False) -> Path:
        resolved.append(self)
        return original(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", counting)
    notes = await reader.stat_notes()

    assert len(notes) == 60
    assert not [path for path in resolved if path.suffix == ".md"]
    # One per folder, plus the confinement of the vault root the walk starts from.
    assert len(resolved) <= 3 + 2


def test_a_reparse_point_file_takes_the_note_by_note_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path.resolve() / "vault"
    note = _write(vault / "cloud.md")
    scope = _scope(vault)
    asked: list[str] = []
    original_admits = SingleTenantVaultScope.admits_walked_note
    original_lstat = os.lstat

    def recording(self: SingleTenantVaultScope, rel_path: str, path: Path) -> bool:
        asked.append(rel_path)
        return original_admits(self, rel_path, path)

    def reparse_lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path) == note:
            return SimpleNamespace(
                st_mode=stat.S_IFREG,
                st_file_attributes=FILE_ATTRIBUTE_REPARSE_POINT,
                st_reparse_tag=0x9000001A,
            )
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(SingleTenantVaultScope, "admits_walked_note", recording)
    monkeypatch.setattr(os, "lstat", reparse_lstat)

    assert scope.walk_admission()("cloud.md", note) is True
    assert asked == ["cloud.md"]


async def test_a_composite_scope_is_asked_note_by_note(tmp_path: Path) -> None:
    vault = tmp_path.resolve() / "vault"
    _write(vault / "kept.md")
    _write(vault / "denied.md")
    canonical = _scope(vault)

    class _Narrowing:
        def __getattr__(self, name: str) -> Any:
            return getattr(canonical, name)

        def admits_walked_note(self, rel_path: str, path: Path) -> bool:
            return rel_path != "denied.md" and canonical.admits_walked_note(rel_path, path)

    reader = ScopedVaultReader(
        FilesystemVaultReader(vault, admission_policy=_POLICY, read_only=True),
        ConjunctiveVaultScope(canonical, cast("VaultScope", _Narrowing())),
    )

    assert list(await reader.stat_notes()) == ["kept.md"]
