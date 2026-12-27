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
"""A note reference typed another way finds the same journal records."""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import Settings
from datacron.core.frontmatter import serialize
from datacron.core.paths import normalize_rel_path_key, sidecar_index_db
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import payloads
from datacron.mcp.tools import write_progress as progress
from datacron.mcp.tools.ops import _audit_query_impl, _get_note_history_impl
from datacron.mcp.tools.write import _append_journal_impl
from datacron.mcp.tools.write_progress import WriteReference, get_write_progress

_NOTE = "sub/Note.md"
_SPELLINGS = ["sub/Note.md", "./sub/Note.md", "sub\\Note.md", "sub//Note.md"]
_REFUSED = ["/sub/Note.md", "//server/share/sub/Note.md"]


@pytest.fixture
async def written(tmp_path: Path) -> AsyncIterator[tuple[DatacronApp, str]]:
    target = tmp_path / _NOTE
    target.parent.mkdir()
    target.write_text(serialize({"title": "Note"}, "# Note\n\n## Journal\n"), encoding="utf-8")
    settings = Settings(
        vault_root=tmp_path,
        read_paths=[tmp_path],
        write_paths=[tmp_path],
        session_context_paths=[],
        log_dir=tmp_path / "logs",
        repair_min_interval_seconds=0,
    )
    app = build_app(settings=settings, vault_root=tmp_path)
    await app.store.open(sidecar_index_db(tmp_path))
    result = await _append_journal_impl(
        app, rel_path=_NOTE, heading="Journal", entry="one", request_id="req-1"
    )
    assert "error" not in result, result
    try:
        yield app, result["content_hash"]
    finally:
        await app.store.close()


def _spellings(app: DatacronApp) -> list[str]:
    other_case = ["SUB/note.md"] if filesystem_folds_case(app.vault_root) else []
    return _SPELLINGS + other_case


async def test_write_progress_finds_the_write_under_any_spelling(
    written: tuple[DatacronApp, str],
) -> None:
    app, _ = written
    for spelling in _spellings(app):
        if "\\" in spelling and sys.platform != "win32":
            continue  # A backslash is an ordinary filename character there.
        reference = WriteReference(note=spelling, request_id="req-1", expected_hash="0" * 64)

        result = await get_write_progress(app, [reference])

        assert result["items"][0]["status"] == "committed_current", spelling


async def test_history_and_audit_query_find_the_record_under_any_spelling(
    written: tuple[DatacronApp, str],
) -> None:
    app, _ = written
    for spelling in _spellings(app):
        history = await _get_note_history_impl(app, note=spelling, limit=5)
        audit = await _audit_query_impl(
            app, start=None, end=None, tool=None, note=spelling, limit=5
        )

        assert history["total"] == 1, spelling
        assert audit["total"] == 1, spelling


async def test_history_of_a_vanished_note_accepts_another_spelling(
    written: tuple[DatacronApp, str],
) -> None:
    app, _ = written
    (app.vault_root / _NOTE).unlink()

    history = await _get_note_history_impl(app, note=".\\sub\\Note.md", limit=5)

    assert history["total"] == 1


async def test_history_hands_the_journal_path_to_the_revert_lineage(
    written: tuple[DatacronApp, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = written
    asked: list[str] = []
    original = app.vault_writer.revert_lineage_for

    async def lineage(rel_path: str) -> frozenset[str]:
        asked.append(rel_path)
        return await original(rel_path)

    monkeypatch.setattr(app.vault_writer, "revert_lineage_for", lineage)

    await _get_note_history_impl(app, note="./sub//Note.md", limit=5)

    assert asked == [_NOTE]


@pytest.mark.parametrize("reference", _REFUSED)
async def test_an_absolute_reference_stays_refused(
    written: tuple[DatacronApp, str], reference: str
) -> None:
    app, _ = written

    progress_result = await get_write_progress(
        app, [WriteReference(note=reference, request_id="req-1")]
    )
    history = await _get_note_history_impl(app, note=reference, limit=5)
    audit = await _audit_query_impl(app, start=None, end=None, tool=None, note=reference, limit=5)

    assert progress_result["error"]["type"] == "NoteAdmissionError"
    assert history["total"] == 0
    assert audit["total"] == 0


async def test_write_progress_writes_an_audit_line_without_request_ids(
    written: tuple[DatacronApp, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = written
    lines: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        progress,
        "_audit",
        lambda tool, started, **fields: lines.append((tool, fields)),
        raising=False,
    )

    await get_write_progress(app, [WriteReference(note=_NOTE, request_id="req-1")])

    assert lines == [("get_write_progress", {"total": 1, "counts": {"committed_current": 1}})]


async def test_the_index_entry_is_found_when_resolving_keeps_the_typed_case(
    written: tuple[DatacronApp, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = written
    if not filesystem_folds_case(app.vault_root):
        pytest.skip("another case names another file on a case-sensitive volume")

    def resolve(self: Path, strict: bool = False) -> Path:
        # What a POSIX realpath does on a volume that folds case.
        if strict:
            os.stat(self)
        return Path(os.path.abspath(self))

    monkeypatch.setattr(Path, "resolve", resolve)

    result = await get_write_progress(app, [WriteReference(note="SUB/note.md", request_id="req-1")])

    assert result["items"][0]["status"] == "committed_current"
    assert result["items"][0]["indexed"] is True


async def test_only_records_of_the_request_id_are_compared_by_path(
    written: tuple[DatacronApp, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = written
    for request_id in ("req-2", "req-3"):
        added = await _append_journal_impl(
            app, rel_path=_NOTE, heading="Journal", entry=request_id, request_id=request_id
        )
        assert "error" not in added, added
    compared: list[str] = []
    original = payloads._journal_path_matcher

    def matcher(app_: DatacronApp, reference: str) -> Callable[[str], bool]:
        same_path = original(app_, reference)

        def counting(rel_path: str) -> bool:
            compared.append(rel_path)
            return same_path(rel_path)

        return counting

    monkeypatch.setattr(progress, "_journal_path_matcher", matcher)

    await get_write_progress(app, [WriteReference(note=_NOTE, request_id="req-1")])

    assert compared == [_NOTE]


async def test_the_index_is_folded_once_for_all_the_references(
    written: tuple[DatacronApp, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = written
    real_entries = await app.store.list_indexed_notes_with_mtime()
    others = {f"other/{number}.md": ("id", "hash", None) for number in range(200)}

    async def listed() -> dict[str, tuple[str, str, int | None]]:
        return {**others, **real_entries}

    monkeypatch.setattr(app.store, "list_indexed_notes_with_mtime", listed)
    folded: list[str] = []

    def counting(rel_path: str, *, fold_case: bool) -> str:
        folded.append(rel_path)
        return normalize_rel_path_key(rel_path, fold_case=fold_case)

    monkeypatch.setattr("datacron.mcp.tools.payloads.normalize_rel_path_key", counting)
    references = [
        WriteReference(note=spelling, request_id="req-1")
        for spelling in ("./sub/Note.md", "sub//Note.md", "sub/./Note.md")
    ]

    result = await get_write_progress(app, references)

    assert [item["status"] for item in result["items"]] == ["committed_current"] * 3
    assert folded.count("other/0.md") == 1

    folded.clear()
    await get_write_progress(app, [WriteReference(note=_NOTE, request_id="req-1")])

    assert "other/0.md" not in folded
