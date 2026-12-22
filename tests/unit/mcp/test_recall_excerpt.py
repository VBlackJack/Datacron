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
"""A recall excerpt shows the text that matched, wherever it sits in the note."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from datacron.core.config import ESSENTIAL_RECALL_EXCERPT_MAX_CHARS, Settings
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.essential import _recall_impl
from datacron.mcp.tools.read import _get_note_impl

_FILLER = "Ordinary words about nothing in particular.\n\n" * 80


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[DatacronApp]:
    vault = tmp_path.resolve()
    settings = Settings(read_paths=[vault], vault_root=vault, repair_min_interval_seconds=0.0)
    opened = build_app(settings=settings, vault_root=vault)
    (vault / ".datacron" / "index").mkdir(parents=True)
    await opened.store.open(vault / ".datacron" / "index" / "datacron.db")
    yield opened
    await opened.store.close()


async def _recall(app: DatacronApp, body: str) -> dict[str, Any]:
    path = app.vault_root / "note.md"
    path.write_text(body, encoding="utf-8")
    note = await app.vault_reader.read_note(path)
    await app.store.upsert_note(note, app.chunker.chunk(note))
    found = await _recall_impl(app, question="zirconium")
    assert found["returned"] == 1, found
    item: dict[str, Any] = found["results"][0]
    return item


async def _read_more(app: DatacronApp, item: dict[str, Any]) -> dict[str, Any]:
    arguments = dict(item["read_more"])
    del arguments["tool"]
    return await _get_note_impl(app, fmt="full", **arguments)


async def test_a_heading_holding_the_separator_is_followed(app: DatacronApp) -> None:
    item = await _recall(app, f"# Top\n\n{_FILLER}## Input / output\n\nThe zirconium port.\n")

    assert "zirconium port" in item["excerpt"]
    assert item["heading_path"] == ["Top", "Input / output"]
    assert "zirconium port" in (await _read_more(app, item))["content"]


async def test_a_repeated_heading_shows_the_occurrence_that_matched(app: DatacronApp) -> None:
    item = await _recall(app, "# Top\n\n## Step\n\nfirst\n\n## Step\n\nThe zirconium valve.\n")

    assert "zirconium valve" in item["excerpt"]
    assert item["read_more"]["heading_occurrence"] == 2
    assert "zirconium valve" in (await _read_more(app, item))["content"]


@pytest.mark.parametrize("heading", ["## Long section\n\n", ""])
async def test_a_match_far_into_its_section_is_in_the_excerpt(
    app: DatacronApp, heading: str
) -> None:
    assert len(_FILLER) > ESSENTIAL_RECALL_EXCERPT_MAX_CHARS

    item = await _recall(app, f"{heading}{_FILLER}The zirconium ledger.\n\n{_FILLER}")

    assert "zirconium ledger" in item["excerpt"]
    assert item["excerpt_truncated"] is True
    assert item["heading_path"] == (["Long section"] if heading else [])


async def test_a_match_near_the_start_keeps_the_heading_in_the_excerpt(app: DatacronApp) -> None:
    item = await _recall(app, f"## Head\n\nThe zirconium start.\n\n{_FILLER}")

    assert "## Head" in item["excerpt"]
