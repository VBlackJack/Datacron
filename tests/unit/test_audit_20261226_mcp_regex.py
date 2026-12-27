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
"""search_regex says when part of the vault could not be searched."""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from datacron.core.config import Settings
from datacron.core.models import SearchResult
from datacron.core.paths import sidecar_index_db
from datacron.indexing import ripgrep as ripgrep_module
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.search import _search_regex_impl, _search_text_impl

pytestmark = pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not on PATH")


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Hold ``path`` so that no other process can read or list it."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateFileW
        create.restype = wintypes.HANDLE
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        generic_read, open_existing, backup_semantics = 0x80000000, 3, 0x02000000
        handle = create(str(path), generic_read, 0, None, open_existing, backup_semantics, None)
        assert handle != wintypes.HANDLE(-1).value
        try:
            yield
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
    else:
        if os.geteuid() == 0:
            pytest.skip("root reads every file")
        mode = path.stat().st_mode
        path.chmod(0)
        try:
            yield
        finally:
            path.chmod(mode)


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[DatacronApp]:
    vault = tmp_path / "vault"
    mount = tmp_path / "mount"
    for rel_path in ("a.md", "b.md", "sub dir/c.md", "private/d.md"):
        target = vault / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# N\n\nquartz\n", encoding="utf-8")
    mount.mkdir()
    (mount / "e.md").write_text("# E\n\nquartz\n", encoding="utf-8")
    (vault / ".datacron").mkdir()
    (vault / ".datacron" / "VAULT.yaml").write_text(
        'excluded_folders:\n  - private\n  - "Clients: private"\n', encoding="utf-8"
    )
    settings = Settings(
        vault_root=vault,
        read_paths=[vault, mount],
        write_paths=[vault],
        session_context_paths=[],
        log_dir=tmp_path / "logs",
        repair_min_interval_seconds=0,
        extra_read_vaults={"mnt": mount},
    )
    opened = build_app(settings=settings, vault_root=vault)
    await opened.store.open(sidecar_index_db(vault))
    await _search_text_impl(opened, query="quartz", limit=20)
    try:
        yield opened
    finally:
        await opened.store.close()


async def _search(
    app: DatacronApp, pattern: str = "quartz", limit: int = 20, glob: str | None = None
) -> dict[str, Any]:
    result = await _search_regex_impl(app, pattern=pattern, glob=glob, limit=limit)
    assert "error" not in result, result
    return result


def _paths(result: dict[str, Any]) -> list[str]:
    return sorted(row["note_rel_path"] for row in result["results"])


async def test_a_whole_search_carries_no_warning(app: DatacronApp) -> None:
    result = await _search(app)

    assert _paths(result) == ["a.md", "b.md", "mnt/e.md", "sub dir/c.md"]
    assert "search_incomplete" not in result
    assert "skipped_unreadable_notes" not in result


async def test_a_locked_note_is_counted(app: DatacronApp) -> None:
    with _locked(app.vault_root / "sub dir" / "c.md"):
        result = await _search(app)

    assert _paths(result) == ["a.md", "b.md", "mnt/e.md"]
    assert result["skipped_unreadable_notes"] == 1
    assert "search_incomplete" not in result


async def test_a_locked_note_is_counted_when_nothing_matches(app: DatacronApp) -> None:
    with _locked(app.vault_root / "b.md"):
        result = await _search(app, pattern="nowhere")

    assert result["results"] == []
    assert result["skipped_unreadable_notes"] == 1


@pytest.mark.parametrize("target", ["private", "private/d.md"])
async def test_an_excluded_unreadable_path_is_not_reported(app: DatacronApp, target: str) -> None:
    with _locked(app.vault_root / target):
        result = await _search(app)

    assert len(result["results"]) == 4
    assert "search_incomplete" not in result
    assert "skipped_unreadable_notes" not in result


async def test_an_unreadable_folder_marks_the_search_incomplete(app: DatacronApp) -> None:
    with _locked(app.vault_root / "sub dir"):
        result = await _search(app)

    assert result["search_incomplete"] is True
    assert "sub dir" not in str(result)


async def test_a_failed_second_root_marks_the_search_incomplete(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = ripgrep_module._search_single_root

    async def failing(**kwargs: Any) -> list[SearchResult]:
        if kwargs["prefix"] is not None:
            raise ripgrep_module.RipgrepError(None, "ripgrep subprocess timed out")
        return await original(**kwargs)

    monkeypatch.setattr(ripgrep_module, "_search_single_root", failing)

    result = await _search(app)

    assert result["search_incomplete"] is True
    assert "timed out" not in str(result)


async def test_reaching_the_limit_is_not_incomplete(app: DatacronApp) -> None:
    result = await _search(app, limit=1)

    assert result["limit_reached"] is True
    assert "search_incomplete" not in result


def _add_folder(app: DatacronApp, rel_path: str) -> Path:
    folder = app.vault_root / rel_path
    folder.mkdir(parents=True)
    (folder / "f.txt").write_text("quartz\n", encoding="utf-8")
    return folder


async def test_a_glob_that_excludes_the_unreadable_folder_is_complete(app: DatacronApp) -> None:
    with _locked(_add_folder(app, "other")):
        result = await _search(app, glob="sub dir/*.md")

    assert _paths(result) == ["sub dir/c.md"]
    assert "search_incomplete" not in result


@pytest.mark.parametrize("glob", ["**/*.md", "*.md", "*/*.md", "[os]*/**"])
async def test_a_glob_that_reaches_the_unreadable_folder_is_incomplete(
    app: DatacronApp, glob: str
) -> None:
    with _locked(_add_folder(app, "other")):
        result = await _search(app, pattern="nowhere", glob=glob)

    assert result["search_incomplete"] is True


@pytest.mark.parametrize("name", ["System Volume Information", "$recycle.bin", "lost+found"])
async def test_a_system_folder_at_the_top_of_a_root_is_ignored(app: DatacronApp, name: str) -> None:
    with _locked(_add_folder(app, name)):
        result = await _search(app)

    assert len(result["results"]) == 4
    assert "search_incomplete" not in result


async def test_a_system_folder_name_deeper_in_the_vault_is_an_ordinary_folder(
    app: DatacronApp,
) -> None:
    with _locked(_add_folder(app, "sub dir/lost+found")):
        result = await _search(app)

    assert result["search_incomplete"] is True


async def test_a_path_that_exists_in_no_form_adds_nothing(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = ripgrep_module._read_stderr

    async def read_stderr(task: Any) -> str:
        return f"{await original(task)}rg: ./gone: Permission denied (os error 13)\n"

    monkeypatch.setattr(ripgrep_module, "_read_stderr", read_stderr)

    # An excluded locked folder makes ripgrep end with an error status.
    with _locked(app.vault_root / "private"):
        result = await _search(app)

    assert "search_incomplete" not in result
    assert "skipped_unreadable_notes" not in result


@pytest.mark.skipif(sys.platform == "win32", reason="Windows forbids ':' in a name")
async def test_a_colon_in_an_excluded_folder_name_is_part_of_the_path(app: DatacronApp) -> None:
    with _locked(_add_folder(app, "Clients: private")):
        result = await _search(app)

    assert "search_incomplete" not in result


@pytest.mark.skipif(sys.platform == "win32", reason="Windows forbids ':' in a name")
async def test_a_colon_in_a_locked_note_name_is_part_of_the_path(app: DatacronApp) -> None:
    note = app.vault_root / "Meeting: plan.md"
    note.write_text("# M\n\nquartz\n", encoding="utf-8")
    await _search_text_impl(app, query="quartz", limit=20)

    with _locked(note):
        result = await _search(app)

    assert result["skipped_unreadable_notes"] == 1
    assert "search_incomplete" not in result
