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
"""A note another program holds for a moment is announced, then found again."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from datacron.core.config import Settings
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import _get_backlinks_impl, _list_notes_impl, _search_text_impl

from .core.test_write_path_held_handles import _held, windows_only


def _write(path: Path, note_id: str, title: str, body: str) -> None:
    path.write_bytes(f"---\nid: {note_id}\ntitle: {title}\n---\n\n{body}\n".encode())


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[DatacronApp]:
    vault = tmp_path / "vault"
    vault.mkdir()
    _write(vault / "source.md", "01HQXR7K9YZ8M2N3PQRSTV4WX1", "Source", "See [[Wanted]].")
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        repair_min_interval_seconds=0.0,
    )
    built = build_app(settings=settings, vault_root=vault)
    await built.store.open(vault / ".datacron" / "index" / "datacron.db")
    try:
        yield built
    finally:
        await built.store.close()


def _found(payload: dict[str, Any]) -> list[str]:
    assert "error" not in payload, payload
    return [item["source_note_rel_path"] for item in payload["results"]]


@windows_only
async def test_backlinks_of_a_held_note_are_announced_then_found(app: DatacronApp) -> None:
    target = app.vault_root / "target.md"
    _write(target, "01HQXR7K9YZ8M2N3PQRSTV4WX2", "Wanted", "Body.")
    await _get_backlinks_impl(app, target="Source", limit=10)

    # A new time drops the record, so the title has to be read again.
    target.write_bytes(target.read_bytes() + b"More.\n")
    await app.vault_reader.invalidate_alias_cache()
    with _held(target):
        held = await _get_backlinks_impl(app, target="Wanted", limit=10)
    after = await _get_backlinks_impl(app, target="Wanted", limit=10)

    assert held["skipped_unreadable_notes"] == 1
    assert _found(after) == ["source.md"]
    assert "skipped_unreadable_notes" not in after


@windows_only
async def test_a_new_held_note_is_counted_by_search_and_listing(app: DatacronApp) -> None:
    await _list_notes_impl(app, folder=None, tags=None, limit=10)
    fresh = app.vault_root / "fresh.md"
    _write(fresh, "01HQXR7K9YZ8M2N3PQRSTV4WX3", "Fresh", "A rare zanzibar word.")

    with _held(fresh):
        searched = await _search_text_impl(app, query="zanzibar", limit=10)
        listed = await _list_notes_impl(app, folder=None, tags=None, limit=10)
    after = await _search_text_impl(app, query="zanzibar", limit=10)

    assert searched["skipped_unreadable_notes"] == 1
    assert listed["skipped_unreadable_notes"] == 1
    assert [note["rel_path"] for note in listed["notes"]] == ["source.md"]
    assert after["returned"] == 1
    assert "skipped_unreadable_notes" not in after
