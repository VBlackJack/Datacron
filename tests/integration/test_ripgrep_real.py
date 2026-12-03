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
"""Integration tests for RipgrepWrapper using a real ``rg`` binary."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from datacron.core.vault import FilesystemVaultReader
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.ripgrep import RipgrepWrapper, _build_command

pytestmark = pytest.mark.integration


def test_real_rg_reads_a_note_with_a_nul_byte_and_skips_other_files(
    tmp_path: Path, rg_path: str
) -> None:
    """A stray NUL made ripgrep treat the note as binary and report nothing in it."""
    (tmp_path / "nul.md").write_bytes(b"before\x00 needle\n")
    (tmp_path / "attachment.bin").write_bytes(b"\x00needle\n")
    result = subprocess.run(
        _build_command(rg_path, "needle", None),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    matches = [json.loads(line) for line in result.stdout.splitlines()]
    assert {
        Path(event["data"]["path"]["text"]).as_posix()
        for event in matches
        if event["type"] == "match"
    } == {"nul.md"}


def test_real_rg_anchors_end_of_line_in_crlf_notes(tmp_path: Path, rg_path: str) -> None:
    """``$`` must match before CRLF, as it does in the Python fallback.

    Without ``--crlf`` ripgrep treats the ``\\r`` as part of the line, so an
    anchored pattern silently missed every note saved by a Windows editor.
    """
    (tmp_path / "crlf.md").write_bytes(b"status: done\r\n")
    (tmp_path / "lf.md").write_bytes(b"status: done\n")
    result = subprocess.run(
        _build_command(rg_path, "^status: done$", None),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    matches = [json.loads(line) for line in result.stdout.splitlines()]
    assert {
        Path(event["data"]["path"]["text"]).as_posix()
        for event in matches
        if event["type"] == "match"
    } == {"crlf.md", "lf.md"}


@pytest.mark.parametrize("glob", [None, "*.md", "_memory/**/*.md"])
def test_real_rg_retains_default_hidden_directory_policy(
    tmp_path: Path, rg_path: str, glob: str | None
) -> None:
    for name in ("_memory/visible.md", ".git/objects/probe.md", ".datacron/probe.md"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("needle\n", encoding="utf-8")
    result = subprocess.run(
        _build_command(rg_path, "needle", glob),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    matches = [json.loads(line) for line in result.stdout.splitlines()]
    paths = {
        Path(event["data"]["path"]["text"]).as_posix()
        for event in matches
        if event["type"] == "match"
    }
    assert paths == {"_memory/visible.md"}


def test_real_rg_reads_no_ignore_file_and_skips_dot_folders(tmp_path: Path, rg_path: str) -> None:
    # The vault walk behind search_text reads no ignore file and admits dot files but
    # not dot folders; ripgrep must cover exactly the same notes.
    (tmp_path / ".ignore").write_text("ignored/\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("gitignored.md\n", encoding="utf-8")
    (tmp_path / "ignored").mkdir()
    (tmp_path / "ignored/probe.md").write_text("needle\n", encoding="utf-8")
    (tmp_path / "gitignored.md").write_text("needle\n", encoding="utf-8")
    (tmp_path / ".dotfile.md").write_text("needle\n", encoding="utf-8")
    (tmp_path / ".obsidian").mkdir()
    (tmp_path / ".obsidian/hidden.md").write_text("needle\n", encoding="utf-8")
    (tmp_path / "visible.md").write_text("needle\n", encoding="utf-8")
    result = subprocess.run(
        _build_command(rg_path, "needle", None),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    matches = [json.loads(line) for line in result.stdout.splitlines()]
    assert {
        Path(event["data"]["path"]["text"]).as_posix()
        for event in matches
        if event["type"] == "match"
    } == {"visible.md", "ignored/probe.md", "gitignored.md", ".dotfile.md"}


@pytest.fixture
def rg_path() -> str:
    resolved = shutil.which("rg")
    if resolved is None:
        pytest.skip("ripgrep binary not found on PATH")
    return resolved


@pytest.fixture
async def indexed_demo_vault(tmp_vault: Path) -> AsyncIterator[tuple[Path, SQLiteFTS5Store]]:
    reader = FilesystemVaultReader(tmp_vault)
    chunker = MarkdownChunker()
    notes = await reader.list_notes()
    store = SQLiteFTS5Store()
    await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
    for note in notes:
        await store.upsert_note(note, chunker.chunk(note))

    try:
        yield tmp_vault, store
    finally:
        await store.close()


async def test_real_rg_search_resolves_demo_vault_chunk(
    indexed_demo_vault: tuple[Path, SQLiteFTS5Store],
    rg_path: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault_root, store = indexed_demo_vault
    monkeypatch.setenv("DATACRON_RIPGREP_PATH", rg_path)

    results = await RipgrepWrapper().search("Datacron", vault_root, limit=5, store=store)

    assert results
    assert results[0].chunk.note_rel_path == "welcome.md"
    assert "**Datacron**" in results[0].snippet


async def test_real_rg_answers_the_installer_probe_the_fallback_refuses(
    tmp_path: Path, rg_path: str
) -> None:
    """The installer validation pattern must reach the fixture note through real ripgrep.

    ``scripts/verify_windows_install.py`` treats a hit on this pattern as proof that
    the installed build ran ripgrep, because the Python fallback refuses it.
    """
    (tmp_path / "welcome.md").write_text(
        "# InstallationCanary\n\nPreserve these bytes.\n", encoding="utf-8"
    )
    reader = FilesystemVaultReader(tmp_path)
    store = SQLiteFTS5Store()
    await store.open(tmp_path / ".datacron/index/datacron.db")
    try:
        for note in await reader.list_notes():
            await store.upsert_note(note, MarkdownChunker().chunk(note))
        results = await RipgrepWrapper().search(
            "(Installation|Canary)+", tmp_path, limit=5, store=store, rg_path=rg_path
        )
    finally:
        await store.close()

    assert {result.chunk.note_rel_path for result in results} == {"welcome.md"}


@pytest.mark.parametrize(
    ("glob", "expected"),
    [
        ("*.md", {"root.md", "_memory/direct.md", "_memory/deep/nested.md", "other/direct.md"}),
        ("_memory/*.md", {"_memory/direct.md"}),
        ("_memory/**/*.md", {"_memory/direct.md", "_memory/deep/nested.md"}),
        ("**/_memory/**/*.md", {"_memory/direct.md", "_memory/deep/nested.md"}),
        ("_MEMORY/*.md", set()),
        ("missing/*.md", set()),
    ],
)
async def test_relative_globs_match_identically_with_real_rg_and_fallback(
    tmp_path: Path, rg_path: str, glob: str, expected: set[str]
) -> None:
    for name in ("root.md", "_memory/direct.md", "_memory/deep/nested.md", "other/direct.md"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("needle\n", encoding="utf-8")
    reader = FilesystemVaultReader(tmp_path)
    store = SQLiteFTS5Store()
    await store.open(tmp_path / ".datacron/index/datacron.db")
    try:
        for note in await reader.list_notes():
            await store.upsert_note(note, MarkdownChunker().chunk(note))
        for binary in (rg_path, str(tmp_path / "missing-rg")):
            results = await RipgrepWrapper().search(
                "needle", tmp_path, glob=glob, store=store, rg_path=binary
            )
            assert {result.chunk.note_rel_path for result in results} == expected
    finally:
        await store.close()


async def test_mcp_distinguishes_empty_glob_from_empty_text_match(
    indexed_demo_vault: tuple[Path, SQLiteFTS5Store], rg_path: str
) -> None:
    from datacron.core.config import Settings
    from datacron.mcp.server import build_app
    from datacron.mcp.tools.search import _search_regex_impl

    root, store = indexed_demo_vault
    app = build_app(
        settings=Settings(vault_root=root, read_paths=[root], ripgrep_path=rg_path),
        vault_root=root,
        store=store,
    )
    missing = await _search_regex_impl(app, pattern="needle", glob="missing/*.md", limit=5)
    assert missing["error"]["code"] == "regex_glob_no_files"
    empty = await _search_regex_impl(app, pattern="unmatchedneedle", glob="welcome.md", limit=5)
    assert empty["returned"] == 0
    invalid = await _search_regex_impl(app, pattern="needle", glob="!*.md", limit=5)
    assert invalid["error"]["code"] == "regex_glob_invalid"
