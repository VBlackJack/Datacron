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
"""One note the system refuses to open does not fail the call."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.types import CallToolResult

from datacron.core.config import Settings
from datacron.core.models import Note
from datacron.core.scope import ScopedVaultReader
from datacron.mcp.server import DatacronApp, build_app, create_server
from datacron.mcp.tools.essential import _recall_impl
from datacron.mcp.tools.read import _list_notes_impl
from datacron.mcp.tools.search import _search_text_impl
from datacron.mcp.tools.session import session_context

_LOCKED = "b.md"


@pytest.fixture
async def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[DatacronApp]:
    vault = tmp_path.resolve()
    for name in ("a.md", _LOCKED, "c.md"):
        word = "zircon" if name == _LOCKED else "plain"
        (vault / name).write_text(f"# {name}\n\nquartz {word}\n", encoding="utf-8")
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        repair_min_interval_seconds=0.0,
        session_context_paths=[],
    )
    opened = build_app(settings=settings, vault_root=vault)
    (vault / ".datacron" / "index").mkdir(parents=True)
    await opened.store.open(vault / ".datacron" / "index" / "datacron.db")
    await _search_text_impl(opened, query="quartz", limit=5)
    original = opened.vault_reader.read_note

    async def read_note(path: Path) -> Note:
        if path.name == _LOCKED:
            raise PermissionError("locked by another program")
        return await original(path)

    monkeypatch.setattr(opened.vault_reader, "read_note", read_note)
    yield opened
    await opened.store.close()


@pytest.mark.parametrize(("offset", "expected"), [(0, ["a.md", "c.md"]), (1, ["c.md"])])
async def test_a_listing_skips_and_counts_a_locked_note(
    app: DatacronApp, offset: int, expected: list[str]
) -> None:
    listed = await _list_notes_impl(app, folder=None, tags=None, limit=10, offset=offset)

    assert [row["rel_path"] for row in listed["notes"]] == expected
    assert listed["skipped_unreadable_notes"] == 1
    assert listed["next_offset"] is None


async def test_the_page_after_a_locked_note_starts_past_it(app: DatacronApp) -> None:
    first = await _list_notes_impl(app, folder=None, tags=None, limit=2)

    assert [row["rel_path"] for row in first["notes"]] == ["a.md"]
    assert first["next_offset"] == 2


async def test_a_search_skips_and_counts_a_locked_note(app: DatacronApp) -> None:
    found = await _search_text_impl(app, query="quartz", limit=5)

    assert sorted(row["note_rel_path"] for row in found["results"]) == ["a.md", "c.md"]
    assert found["skipped_unreadable_notes"] == 1
    assert not app.repair_state.stale_note_paths


async def test_session_context_counts_a_locked_note(app: DatacronApp) -> None:
    result: dict[str, Any] = await session_context(app, note_paths=["a.md", _LOCKED])

    assert result["unavailable"] == 1
    assert [source["rel_path"] for source in result["sources"]] == ["a.md"]


async def test_recall_says_that_a_match_could_not_be_read(app: DatacronApp) -> None:
    found = await _recall_impl(app, question="zircon")

    assert found["results"] == []
    assert found["skipped_unreadable_notes"] == 1


async def test_recall_counts_a_hit_it_cannot_excerpt(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreadable(*args: object, **kwargs: object) -> dict[str, Any]:
        return {"error": {"message": "locked"}}

    monkeypatch.setattr("datacron.mcp.tools.essential._get_note_impl", unreadable)

    found = await _recall_impl(app, question="quartz")

    assert found["results"] == []
    assert found["skipped_unreadable_notes"] == 3


async def test_a_limit_is_reached_even_when_a_hit_is_dropped(app: DatacronApp) -> None:
    found = await _search_text_impl(app, query="quartz", limit=3)

    assert found["returned"] == 2
    assert found["limit_reached"] is True


async def test_the_listing_count_reaches_the_structured_result(app: DatacronApp) -> None:
    result = cast("CallToolResult", await create_server(app).call_tool("list_notes", {}))

    assert (result.structured_content or {})["skipped_unreadable_notes"] == 1


async def test_the_filesystem_listing_counts_a_locked_note(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_index(**kwargs: object) -> tuple[list[str], int]:
        raise RuntimeError("index not open")

    monkeypatch.setattr(app.store, "list_note_paths", no_index)
    # The walk reads through the reader behind the scope, not through the scope.
    inner = cast("ScopedVaultReader", app.vault_reader)._delegate
    original = inner.read_note

    async def read_note(path: Path) -> Note:
        if path.name == _LOCKED:
            raise PermissionError("locked by another program")
        return await original(path)

    monkeypatch.setattr(inner, "read_note", read_note)

    listed = await _list_notes_impl(app, folder=None, tags=None, limit=10)

    assert [row["rel_path"] for row in listed["notes"]] == ["a.md", "c.md"]
    assert listed["skipped_unreadable_notes"] == 1
