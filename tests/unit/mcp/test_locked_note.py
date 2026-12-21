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
from typing import Any

import pytest

from datacron.core.config import Settings
from datacron.core.models import Note
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.read import _list_notes_impl
from datacron.mcp.tools.search import _search_text_impl
from datacron.mcp.tools.session import session_context

_LOCKED = "b.md"


@pytest.fixture
async def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[DatacronApp]:
    vault = tmp_path.resolve()
    for name in ("a.md", _LOCKED, "c.md"):
        (vault / name).write_text(f"# {name}\n\nquartz\n", encoding="utf-8")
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
