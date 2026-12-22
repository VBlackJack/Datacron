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
"""A writer refused by a peer stays usable, and leaves the peer room to write."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import closing
from pathlib import Path

import pytest

from datacron.core.config import Settings, VaultConfig
from datacron.core.models import Chunk, Note
from datacron.core.vault import FilesystemVaultReader
from datacron.indexing import fts5_store
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.rebuild import rebuild_index_atomic
from datacron.indexing.reconcile import reconcile

_SHORT_TIMEOUT_SECONDS = 0.2
_ID = "01J5PEER000000000000000001"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "vault"
    root.mkdir()
    return root


@pytest.fixture
async def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SQLiteFTS5Store]:
    monkeypatch.setattr(fts5_store, "DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS", _SHORT_TIMEOUT_SECONDS)
    opened = SQLiteFTS5Store()
    await opened.open(tmp_path / "index.db")
    yield opened
    await opened.close()


@pytest.fixture
def peer(tmp_path: Path, store: SQLiteFTS5Store) -> Iterator[sqlite3.Connection]:
    with closing(
        sqlite3.connect(tmp_path / "index.db", timeout=_SHORT_TIMEOUT_SECONDS, isolation_level=None)
    ) as connection:
        yield connection


def _peer_writes(peer: sqlite3.Connection) -> None:
    peer.execute("BEGIN IMMEDIATE")
    peer.execute("INSERT OR REPLACE INTO index_meta(key, value) VALUES ('peer', '1')")
    peer.execute("COMMIT")


async def _index(store: SQLiteFTS5Store, path: Path) -> None:
    note = await FilesystemVaultReader(path.parent).read_note(path)
    await store.upsert_note(note, MarkdownChunker().chunk(note))


def _write_note(vault: Path, name: str) -> Path:
    path = vault / name
    path.write_text(f"---\nid: {_ID}\n---\n# Peer\n\nquartz\n", encoding="utf-8")
    return path


def _in_transaction(store: SQLiteFTS5Store) -> bool:
    return store._require_connection().in_transaction


async def test_a_sweep_refused_by_a_peer_does_not_break_the_next_one(
    vault: Path, store: SQLiteFTS5Store, peer: sqlite3.Connection
) -> None:
    reader = FilesystemVaultReader(vault)
    peer.execute("BEGIN IMMEDIATE")

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        await reconcile(store, reader, MarkdownChunker(), mtime_gate=True)

    peer.execute("COMMIT")
    _peer_writes(peer)
    _write_note(vault, "a.md")
    stats = await reconcile(store, reader, MarkdownChunker(), mtime_gate=True)

    assert stats["reindexed_notes"] == 1
    _peer_writes(peer)


@pytest.mark.parametrize("method", ["set_generation", "set_chunker_version"])
async def test_a_refused_meta_write_closes_its_transaction(
    store: SQLiteFTS5Store, peer: sqlite3.Connection, method: str
) -> None:
    peer.execute("BEGIN IMMEDIATE")

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        await getattr(store, method)(3)

    assert not _in_transaction(store)
    peer.execute("COMMIT")
    await getattr(store, method)(3)


@pytest.mark.parametrize("bulk", [False, True])
async def test_a_failed_commit_closes_its_transaction(
    vault: Path, store: SQLiteFTS5Store, monkeypatch: pytest.MonkeyPatch, bulk: bool
) -> None:
    path = _write_note(vault, "a.md")

    async def refuse() -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store._require_connection(), "commit", refuse)

    async def write() -> None:
        if not bulk:
            await _index(store, path)
            return
        async with store.bulk_writes():
            await _index(store, path)

    with pytest.raises(sqlite3.OperationalError):
        await write()

    assert not _in_transaction(store)


async def test_each_committed_batch_advances_the_generation_and_pauses(
    vault: Path, store: SQLiteFTS5Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_note(vault, "a.md")
    before = await store.get_generation()
    pauses: list[float] = []
    original_sleep = asyncio.sleep

    async def sleep(delay: float) -> None:
        pauses.append(delay)
        await original_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)

    async def die_after_the_first_batch() -> None:
        async with store.bulk_writes(commit_every=1):
            await _index(store, path)
            raise RuntimeError("the pass dies after its first batch")

    with pytest.raises(RuntimeError):
        await die_after_the_first_batch()

    assert await store.get_generation() == before + 1
    assert [delay for delay in pauses if delay >= 0.1], "no room left for a waiting peer"


async def test_the_purge_keeps_a_note_a_peer_has_moved(
    vault: Path, store: SQLiteFTS5Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _write_note(vault, "old.md")
    await _index(store, old)
    old.unlink()
    listed = store.list_indexed_notes_with_mtime

    async def list_then_move() -> dict[str, tuple[str, str, int | None]]:
        snapshot = await listed()
        await store.delete_note(_ID)
        await _index(store, _write_note(vault, "new.md"))
        return snapshot

    monkeypatch.setattr(store, "list_indexed_notes_with_mtime", list_then_move)

    stats = await reconcile(
        store, FilesystemVaultReader(vault), MarkdownChunker(), mtime_gate=True, live={}
    )

    assert stats["deleted_notes"] == 0
    assert await store.get_note_rel_path(_ID) == "new.md"


async def test_a_rebuild_in_several_batches_publishes_the_next_generation(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.md", "b.md", "c.md"):
        (vault / name).write_text(f"# {name}\n", encoding="utf-8")
    (vault / ".datacron" / "index").mkdir(parents=True)
    monkeypatch.setattr(fts5_store, "_BULK_COMMIT_SECONDS", 0.0)
    settings = Settings(read_paths=[vault], write_paths=[vault], vault_root=vault)

    stats = await rebuild_index_atomic(vault, settings, VaultConfig())

    assert stats["generation"] == 1


_PATIENT_TIMEOUT_MS = 5000
_QUEUE_SECONDS = 0.2


async def _operation(store: SQLiteFTS5Store, note: Note, chunks: list[Chunk], name: str) -> None:
    if name == "upsert":
        await store.upsert_note(note, chunks)
    elif name == "bulk":
        async with store.bulk_writes():
            await store.upsert_note(note, chunks)
    elif name == "record_mtime":
        await store.record_mtime(_ID, 1)
    elif name == "delete":
        await store.delete_note(_ID)
    elif name == "set_generation":
        await store.set_generation(7)
    elif name == "set_chunker_version":
        await store.set_chunker_version(7)
    else:
        await store.increment_generation()


@pytest.mark.parametrize("cancellations", [1, 2])
@pytest.mark.parametrize(
    "name",
    [
        "upsert",
        "bulk",
        "record_mtime",
        "delete",
        "set_generation",
        "set_chunker_version",
        "increment_generation",
    ],
)
async def test_a_cancelled_wait_for_the_writer_leaves_no_transaction(
    vault: Path, store: SQLiteFTS5Store, peer: sqlite3.Connection, name: str, cancellations: int
) -> None:
    # Read first: the cancellation must land on the wait for the writer, not on the file.
    note = await FilesystemVaultReader(vault).read_note(_write_note(vault, "a.md"))
    chunks = MarkdownChunker().chunk(note)
    connection = store._require_connection()
    await connection.execute(f"PRAGMA busy_timeout = {_PATIENT_TIMEOUT_MS};")
    peer.execute("BEGIN IMMEDIATE")
    call = asyncio.create_task(_operation(store, note, chunks, name))
    await asyncio.sleep(_QUEUE_SECONDS)

    for _ in range(cancellations):
        call.cancel()
        await asyncio.sleep(0)
    peer.execute("COMMIT")
    with pytest.raises(asyncio.CancelledError):
        await call
    # Runs after everything the cancelled call had queued on the connection thread.
    await connection.execute("SELECT 1")

    assert not _in_transaction(store)
    await _operation(store, note, chunks, name)
    _peer_writes(peer)


async def test_the_generation_is_not_reused_while_a_peer_advances_it(
    store: SQLiteFTS5Store, peer: sqlite3.Connection
) -> None:
    await store._require_connection().execute(f"PRAGMA busy_timeout = {_PATIENT_TIMEOUT_MS};")
    before = await store.get_generation()
    peer.execute("BEGIN IMMEDIATE")
    peer.execute(
        "UPDATE index_meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'generation'"
    )
    call = asyncio.create_task(store.increment_generation())
    await asyncio.sleep(_QUEUE_SECONDS)
    peer.execute("COMMIT")

    assert await call == before + 2
    assert await store.get_generation() == before + 2
