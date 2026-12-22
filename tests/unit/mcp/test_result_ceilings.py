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
"""A result ceiling is announced, and what lies past it can be reached."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from datacron.core.config import (
    DEFAULT_MAX_RESULT_COUNT,
    LIST_NOTES_MAX_RESULT_COUNT,
    Settings,
)
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.read import _list_notes_impl
from datacron.mcp.tools.search import _get_backlinks_impl, _search_regex_impl, _search_text_impl

_SOURCES = 5


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[DatacronApp]:
    vault = tmp_path.resolve()
    (vault / "target.md").write_text("# Target\n", encoding="utf-8")
    for index in range(_SOURCES):
        (vault / f"source{index}.md").write_text(
            f"# Source {index}\n\nSee [[Target]] about quartz.\n", encoding="utf-8"
        )
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        max_result_count=3,
        repair_min_interval_seconds=0.0,
    )
    opened = build_app(settings=settings, vault_root=vault)
    (vault / ".datacron" / "index").mkdir(parents=True)
    await opened.store.open(vault / ".datacron" / "index" / "datacron.db")
    yield opened
    await opened.store.close()


async def test_backlinks_past_the_ceiling_are_read_by_offset(app: DatacronApp) -> None:
    first = await _get_backlinks_impl(app, target="Target", limit=50)

    assert first["returned"] == 3
    assert first["truncated"] is True
    assert first["next_offset"] == 3

    rest = await _get_backlinks_impl(app, target="Target", limit=50, offset=first["next_offset"])

    assert rest["truncated"] is False
    assert rest["next_offset"] is None
    paths = [row["source_note_rel_path"] for row in first["results"] + rest["results"]]
    assert sorted(paths) == [f"source{index}.md" for index in range(_SOURCES)]


async def test_a_negative_backlink_offset_is_refused(app: DatacronApp) -> None:
    refused = await _get_backlinks_impl(app, target="Target", limit=3, offset=-1)

    assert "offset" in refused["error"]["message"]


async def test_searches_say_when_the_limit_was_reached(app: DatacronApp) -> None:
    assert (await _search_text_impl(app, query="quartz", limit=50))["limit_reached"] is True
    assert (await _search_text_impl(app, query="Target", limit=1))["limit_reached"] is True
    assert (await _search_text_impl(app, query="nothing", limit=3))["limit_reached"] is False
    assert (await _search_regex_impl(app, pattern="quartz", glob=None, limit=2))[
        "limit_reached"
    ] is True
    assert (await _search_regex_impl(app, pattern="absent", glob=None, limit=2))[
        "limit_reached"
    ] is False


@pytest.mark.parametrize(
    ("configured", "applied"),
    [
        (DEFAULT_MAX_RESULT_COUNT, LIST_NOTES_MAX_RESULT_COUNT),
        (LIST_NOTES_MAX_RESULT_COUNT + 1, LIST_NOTES_MAX_RESULT_COUNT + 1),
        (3, 3),
    ],
)
async def test_the_list_ceiling_is_higher_unless_the_operator_lowered_it(
    tmp_path: Path, configured: int, applied: int
) -> None:
    settings = Settings(read_paths=[tmp_path], vault_root=tmp_path, max_result_count=configured)
    app = build_app(settings=settings, vault_root=tmp_path)

    listed = await _list_notes_impl(app, folder=None, tags=None, limit=500)

    assert listed["limit_applied"] == applied


async def test_backlink_pages_follow_the_paths_not_the_indexing_order(app: DatacronApp) -> None:
    await _search_text_impl(app, query="quartz", limit=1)
    first_source = app.vault_root / "source0.md"
    note = await app.vault_reader.read_note(first_source)
    await app.store.upsert_note(note, app.chunker.chunk(note))

    page = await _get_backlinks_impl(app, target="Target", limit=2)

    assert [row["source_note_rel_path"] for row in page["results"]] == ["source0.md", "source1.md"]
