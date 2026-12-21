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
"""Reads stay right when another process or an editor writes the same vault."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from datacron.core.config import Settings
from datacron.core.vault import FilesystemVaultReader
from datacron.indexing import fts5_store
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.reconcile import reconcile
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.search import _get_backlinks_impl, _search_text_impl

_TARGET = "# Target\n\nbody\n"
_SOURCE = "# Source\n\nSee [[Target]].\n"


async def _open_app(vault: Path, *, read_only: bool = False) -> DatacronApp:
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        read_only=read_only,
        repair_min_interval_seconds=0.0,
    )
    app = build_app(settings=settings, vault_root=vault)
    (vault / ".datacron" / "index").mkdir(parents=True, exist_ok=True)
    await app.store.open(vault / ".datacron" / "index" / "datacron.db")
    return app


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[DatacronApp]:
    opened = await _open_app(tmp_path.resolve())
    yield opened
    await opened.store.close()


async def _index_elsewhere(vault: Path) -> None:
    """Do what a second datacron process does: its own store, reader and sweep."""
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db")
    try:
        await reconcile(store, FilesystemVaultReader(vault), MarkdownChunker(), mtime_gate=True)
    finally:
        await store.close()


@pytest.mark.parametrize("indexed_elsewhere", [True, False])
async def test_backlinks_see_a_target_written_after_the_alias_cache_was_built(
    app: DatacronApp, indexed_elsewhere: bool
) -> None:
    vault = app.vault_root
    assert (await _get_backlinks_impl(app, target="Target", limit=5))["resolved_note_id"] is None

    (vault / "target.md").write_text(_TARGET, encoding="utf-8")
    (vault / "source.md").write_text(_SOURCE, encoding="utf-8")
    if indexed_elsewhere:
        await _index_elsewhere(vault)

    found = await _get_backlinks_impl(app, target="Target", limit=5)

    assert found["resolved_note_id"] is not None
    assert [row["source_note_rel_path"] for row in found["results"]] == ["source.md"]


async def test_a_bulk_pass_commits_on_elapsed_time(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = app.vault_root
    (vault / "a.md").write_text("# A\n\nbody\n", encoding="utf-8")
    reader = FilesystemVaultReader(vault)
    note = await reader.read_note(vault / "a.md")
    now = [100.0]
    monkeypatch.setattr(fts5_store, "_bulk_clock", lambda: now[0])
    store = app.store
    assert isinstance(store, SQLiteFTS5Store)
    database = vault / ".datacron" / "index" / "datacron.db"

    def visible() -> int:
        with sqlite3.connect(database) as other:
            return int(other.execute("SELECT COUNT(*) FROM notes").fetchone()[0])

    async with store.bulk_writes():
        await store.upsert_note(note, MarkdownChunker().chunk(note))
        await store.commit_bulk_if_due()
        assert visible() == 0
        now[0] += fts5_store._BULK_COMMIT_SECONDS
        # Nothing more is written: visiting a note is enough to release the writer.
        await store.commit_bulk_if_due()
        assert visible() == 1


def test_the_bulk_time_bound_is_well_under_the_busy_timeout() -> None:
    timeout = Settings().vault_lock_timeout_seconds
    assert timeout >= 2 * fts5_store._BULK_COMMIT_SECONDS


async def test_a_locked_index_is_served_as_it_stands(app: DatacronApp) -> None:
    vault = app.vault_root
    (vault / "a.md").write_text("# A\n\nquartz\n", encoding="utf-8")
    assert (await _search_text_impl(app, query="quartz", limit=5))["returned"] == 1
    (vault / "b.md").write_text("# B\n\nquartz\n", encoding="utf-8")
    store = app.store
    assert isinstance(store, SQLiteFTS5Store)
    connection = store._conn
    assert connection is not None
    await connection.execute("PRAGMA busy_timeout = 50;")
    holder = sqlite3.connect(vault / ".datacron" / "index" / "datacron.db")
    holder.execute("BEGIN IMMEDIATE")
    try:
        served = await _search_text_impl(app, query="quartz", limit=5)
    finally:
        holder.rollback()
        holder.close()

    assert "error" not in served
    assert served["returned"] == 1
    assert (await _search_text_impl(app, query="quartz", limit=5))["returned"] == 2


async def test_a_sweep_keeps_the_row_of_a_note_indexed_after_its_walk(app: DatacronApp) -> None:
    vault = app.vault_root
    (vault / "old.md").write_text("# Old\n", encoding="utf-8")
    walked = await app.vault_reader.stat_notes()
    (vault / "late.md").write_text("# Late\n", encoding="utf-8")
    await _index_elsewhere(vault)

    stats = await reconcile(app.store, app.vault_reader, app.chunker, mtime_gate=True, live=walked)

    assert stats["deleted_notes"] == 0
    assert sorted(await app.store.list_indexed_notes()) == ["late.md", "old.md"]

    (vault / "late.md").unlink()
    stats = await reconcile(app.store, app.vault_reader, app.chunker, mtime_gate=True)

    assert stats["deleted_notes"] == 1
    assert sorted(await app.store.list_indexed_notes()) == ["old.md"]


async def test_a_read_only_server_sees_a_new_alias(tmp_path: Path) -> None:
    vault = tmp_path.resolve()
    (vault / "source.md").write_text(_SOURCE, encoding="utf-8")
    (vault / ".datacron" / "index").mkdir(parents=True)
    await _index_elsewhere(vault)
    app = await _open_app(vault, read_only=True)
    try:
        assert (await _get_backlinks_impl(app, target="Target", limit=5))["returned"] == 0
        # An editor adds the target; nothing indexes it, so no generation moves.
        (vault / "target.md").write_text(_TARGET, encoding="utf-8")

        found = await _get_backlinks_impl(app, target="Target", limit=5)
    finally:
        await app.store.close()

    assert found["resolved_note_id"] is not None
    assert found["returned"] == 1
