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
"""Text removed from a note does not stay readable in the index file."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import closing
from itertools import pairwise
from pathlib import Path
from typing import Final

import aiosqlite
import pytest
from typer.testing import CliRunner

from datacron.cli import app as cli_app
from datacron.companion.api import run_companion_sync
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.paths import sidecar_index_db
from datacron.core.vault import FilesystemVaultReader
from datacron.i18n import t
from datacron.indexing import fts5_store
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.reconcile import reconcile
from datacron.mcp.server import build_app
from datacron.mcp.tools import _create_note_ai_impl
from datacron.mcp.tools.search import _search_text_impl
from datacron.mcp.tools.write import _patch_note_section_impl

from .test_audit_20261221_companion import _profile, _run_page, needs_node

# Words no other term shares a first letter with, so the index stores them whole.
_WORD: Final[str] = "zyxomelette"
_PASSAGE: Final[str] = f"The cellar door opens with {_WORD} and nothing else."
_KEPT: Final[str] = "quartz"
_BOUND_SECONDS: Final[float] = 10.0
# The longest a SQLite busy handler sleeps between two tries.
_LONGEST_PEER_RETRY_SECONDS: Final[float] = 0.1
_DEFAULT_BUSY_TIMEOUT_MS: Final[int] = 5000


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    reset_settings_cache()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "vault"
    root.mkdir()
    for number in range(6):
        (root / f"note{number}.md").write_text(
            f"# Club {number}\n\nThe {_KEPT} meeting {number} is on a weekday.\n",
            encoding="utf-8",
        )
    return root


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path.resolve() / "index" / "datacron.db"


@pytest.fixture
async def store(db_path: Path) -> AsyncIterator[SQLiteFTS5Store]:
    opened = SQLiteFTS5Store()
    await opened.open(db_path)
    yield opened
    await opened.close()


@pytest.fixture
def peer(db_path: Path, store: SQLiteFTS5Store) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(db_path, timeout=0, isolation_level=None)) as connection:
        yield connection


def _secret(vault: Path, *, body: str = _PASSAGE) -> Path:
    path = vault / "secret.md"
    path.write_text(f"# Cellar\n\nAbout the cellar.\n\n{body}\n", encoding="utf-8")
    return path


async def _index(store: SQLiteFTS5Store, vault: Path) -> None:
    await reconcile(store, FilesystemVaultReader(vault), MarkdownChunker(), mtime_gate=False)


def _raw(db_path: Path) -> bytes:
    return db_path.read_bytes()


def _in_a_segment(db_path: Path, word: str) -> bool:
    with closing(sqlite3.connect(db_path)) as connection:
        blocks = [bytes(row[0]) for row in connection.execute("SELECT block FROM chunks_fts_data")]
        terms = [row[0] for row in connection.execute("SELECT term FROM chunks_fts_idx")]
    needle = word.encode()
    return any(needle in block for block in blocks) or any(
        needle in term for term in terms if isinstance(term, bytes)
    )


async def _remove_the_passage(store: SQLiteFTS5Store, vault: Path) -> None:
    _secret(vault)
    await _index(store, vault)
    _secret(vault, body="It is closed.")
    await _index(store, vault)


async def _busy_timeout(store: SQLiteFTS5Store) -> int:
    async with store._require_connection().execute("PRAGMA busy_timeout;") as cursor:
        row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("deleted", [False, True])
async def test_removed_text_leaves_the_file(
    vault: Path, db_path: Path, store: SQLiteFTS5Store, deleted: bool
) -> None:
    # A section of its own: its chunk goes away with it, and nothing is written over it.
    path = _secret(vault, body=f"## Door\n\n{_PASSAGE}")
    await _index(store, vault)
    assert _PASSAGE.encode() in _raw(db_path)

    if deleted:
        path.unlink()
    else:
        _secret(vault, body="")
    await _index(store, vault)

    assert _PASSAGE.encode() not in _raw(db_path)


async def test_the_purge_forgets_removed_words(
    vault: Path, db_path: Path, store: SQLiteFTS5Store
) -> None:
    await _remove_the_passage(store, vault)
    assert _WORD.encode() in _raw(db_path)
    assert _in_a_segment(db_path, _WORD)
    generation = await store.get_generation()

    assert await store.purge_deleted_words()

    assert _WORD.encode() not in _raw(db_path)
    assert not _in_a_segment(db_path, _WORD)
    assert await store.get_generation() == generation
    assert len(await store.search(_KEPT, limit=20)) == 6
    assert await store.search("closed")
    assert not await store.search(_WORD)
    assert await _busy_timeout(store) == _DEFAULT_BUSY_TIMEOUT_MS


async def _remove_the_passage_among_many_words(store: SQLiteFTS5Store, vault: Path) -> None:
    """Index enough distinct words for the full text to fill many pages."""
    for number in range(20):
        words = " ".join(f"term{number}x{rank}" for rank in range(300))
        (vault / f"long{number}.md").write_text(f"# Long {number}\n\n{words}\n", "utf-8")
    await _remove_the_passage(store, vault)


def _count_steps(monkeypatch: pytest.MonkeyPatch, started: Callable[[], None]) -> list[int]:
    """Make every merge step one page, and record what each one changed."""
    steps: list[int] = []
    real = fts5_store._merge_step

    async def step(connection: aiosqlite.Connection, pages: int) -> int:
        if not steps:
            started()
        steps.append(await real(connection, pages))
        return steps[-1]

    monkeypatch.setattr(fts5_store, "_PURGE_MERGE_PAGES", 1)
    monkeypatch.setattr(fts5_store, "_merge_step", step)
    return steps


async def test_a_purge_of_several_steps_leaves_no_word(
    vault: Path, db_path: Path, store: SQLiteFTS5Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _remove_the_passage_among_many_words(store, vault)
    assert _in_a_segment(db_path, _WORD)
    monkeypatch.setattr(fts5_store, "_BULK_PEER_PAUSE_SECONDS", 0.0)
    steps = _count_steps(monkeypatch, lambda: None)

    assert await store.purge_deleted_words()

    assert len(steps) > 2
    assert not _in_a_segment(db_path, _WORD)
    assert _WORD.encode() not in _raw(db_path)


async def test_another_connection_writes_while_a_purge_runs(
    vault: Path, db_path: Path, store: SQLiteFTS5Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _remove_the_passage_among_many_words(store, vault)
    writes: list[asyncio.Task[int]] = []

    def write() -> int:
        with closing(sqlite3.connect(db_path, timeout=_BOUND_SECONDS)) as connection:
            with connection:
                connection.execute("INSERT INTO index_meta(key, value) VALUES ('peer', '1')")
            return len(steps)

    steps = _count_steps(
        monkeypatch, lambda: writes.append(asyncio.create_task(asyncio.to_thread(write)))
    )
    counted = fts5_store._merge_step
    spans: list[tuple[float, float]] = []

    async def timed(connection: aiosqlite.Connection, pages: int) -> int:
        begun = time.monotonic()
        changed = await counted(connection, pages)
        spans.append((begun, time.monotonic()))
        return changed

    monkeypatch.setattr(fts5_store, "_merge_step", timed)

    assert await store.purge_deleted_words()

    # The peer committed with merge steps still to come.
    assert await writes[0] < len(steps) - 1
    # And every step left the writer free long enough for one that retries to get it.
    gaps = [later[0] - earlier[1] for earlier, later in pairwise(spans)]
    assert min(gaps) >= _LONGEST_PEER_RETRY_SECONDS * 0.8


async def test_progress_restarts_the_time_a_purge_waits(
    store: SQLiteFTS5Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy = sqlite3.OperationalError("database is locked")
    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
    outcomes: list[sqlite3.OperationalError | int] = [busy, 10, busy, 0]
    limit = 0.2

    async def step(_connection: aiosqlite.Connection, _pages: int) -> int:
        outcome = outcomes.pop(0)
        if isinstance(outcome, int):
            # Longer than the limit: only a restarted count survives the next refusal.
            await asyncio.sleep(2 * limit)
            return outcome
        raise outcome

    monkeypatch.setattr(fts5_store, "_PURGE_BUSY_SECONDS", limit)
    monkeypatch.setattr(fts5_store, "_merge_step", step)

    assert await store.purge_deleted_words()

    assert not outcomes


async def test_the_purge_changes_nothing_on_a_clean_index(
    vault: Path, db_path: Path, store: SQLiteFTS5Store
) -> None:
    await _remove_the_passage(store, vault)
    assert await store.purge_deleted_words()
    before = _raw(db_path)

    assert await store.purge_deleted_words()

    assert _raw(db_path) == before


async def test_the_purge_of_an_empty_index_is_done(store: SQLiteFTS5Store) -> None:
    assert await store.purge_deleted_words()


@pytest.mark.parametrize("held", ["reader", "writer"])
async def test_the_purge_gives_up_while_a_peer_holds_the_index(
    vault: Path, db_path: Path, store: SQLiteFTS5Store, peer: sqlite3.Connection, held: str
) -> None:
    await _remove_the_passage(store, vault)
    if held == "reader":
        peer.execute("BEGIN")
        peer.execute("SELECT COUNT(*) FROM notes").fetchone()
    else:
        peer.execute("BEGIN IMMEDIATE")
    started = time.monotonic()

    assert not await store.purge_deleted_words()

    assert time.monotonic() - started < _BOUND_SECONDS
    assert not store._require_connection().in_transaction
    assert await _busy_timeout(store) == _DEFAULT_BUSY_TIMEOUT_MS
    assert await store.search(_KEPT)
    peer.execute("COMMIT")
    assert await store.purge_deleted_words()
    assert _WORD.encode() not in _raw(db_path)


async def test_the_purge_leaves_damage_to_be_reported_by_a_search(
    vault: Path, db_path: Path, store: SQLiteFTS5Store
) -> None:
    await _remove_the_passage(store, vault)
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute(
            "UPDATE chunks_fts_data SET block = zeroblob(length(block)) WHERE id > 10"
        )

    assert await store.purge_deleted_words()

    assert not store._require_connection().in_transaction
    assert await _busy_timeout(store) == _DEFAULT_BUSY_TIMEOUT_MS


async def test_the_purge_is_refused_inside_a_bulk_scope(store: SQLiteFTS5Store) -> None:
    async with store.bulk_writes():
        with pytest.raises(RuntimeError, match="bulk"):
            await store.purge_deleted_words()


async def test_the_purge_is_refused_on_a_read_only_store(
    db_path: Path, store: SQLiteFTS5Store
) -> None:
    reader = SQLiteFTS5Store()
    await reader.open(db_path, read_only=True)
    try:
        with pytest.raises(PermissionError):
            await reader.purge_deleted_words()
    finally:
        await reader.close()


def _cli_index(vault: Path) -> tuple[int, str]:
    result = CliRunner().invoke(cli_app, ["index", "--vault", str(vault)])
    return result.exit_code, result.stderr


def test_the_index_command_purges_removed_words(vault: Path) -> None:
    _secret(vault)
    assert _cli_index(vault)[0] == 0
    db_path = sidecar_index_db(vault)
    _secret(vault, body="It is closed.")

    code, errors = _cli_index(vault)

    assert code == 0, errors
    assert _WORD.encode() not in _raw(db_path)
    assert t("cli.index.words_left") not in errors


def test_the_index_command_warns_when_words_are_left(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(self: SQLiteFTS5Store) -> bool:
        return False

    monkeypatch.setattr(SQLiteFTS5Store, "purge_deleted_words", refused)

    code, errors = _cli_index(vault)

    assert code == 0, errors
    assert t("cli.index.words_left") != "cli.index.words_left"
    assert t("cli.index.words_left") in errors


@pytest.mark.parametrize("purged", [True, False])
def test_an_update_from_the_panel_says_whether_words_are_left(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, purged: bool
) -> None:
    calls: list[bool] = []

    async def purge(self: SQLiteFTS5Store) -> bool:
        calls.append(True)
        return purged

    monkeypatch.setattr(SQLiteFTS5Store, "purge_deleted_words", purge)
    profile = _profile(tmp_path, vault_path=str(vault), ui_language="en")

    out = asyncio.run(run_companion_sync({"rebuild": False}, profile_path=profile))

    assert calls == [True]
    assert out["words_left"] is not purged


async def test_writes_and_searches_of_an_assistant_do_not_purge(
    vault: Path, db_path: Path, store: SQLiteFTS5Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def forbidden(self: SQLiteFTS5Store) -> bool:
        raise AssertionError("purged")

    monkeypatch.setattr(SQLiteFTS5Store, "purge_deleted_words", forbidden)
    settings = Settings(
        read_paths=[vault], write_paths=[vault], vault_root=vault, repair_min_interval_seconds=0
    )
    served = build_app(settings=settings, vault_root=vault, chunker=MarkdownChunker(), store=store)

    created = await _create_note_ai_impl(
        served,
        rel_path="cellar.md",
        title="Cellar",
        body=f"# Cellar\n\n## Door\n\n{_PASSAGE}\n",
        origin="ai",
        confidence="high",
        tags=["memory/project"],
    )
    assert "error" not in created, created
    patched = await _patch_note_section_impl(
        served, rel_path="cellar.md", heading="Door", new_content="It is closed."
    )
    assert "error" not in patched, patched
    assert (await _search_text_impl(served, query=_KEPT, limit=5))["returned"] > 0


@needs_node
def test_the_page_says_that_words_are_left_with_the_result(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const result = { mode: "incremental", stats: { checked_notes: 1, reindexed_notes: 0 },
  unreadable: { count: 0, paths: [] }, undecodable: { count: 0, paths: [] } };
for (const left of [false, true]) {
  result.words_left = left;
  renderSync(result);
  announceSync(result);
  out[left] = [byId("vaults-output").textContent, byId("status-message").textContent,
    byId("status-error").textContent];
}
""",
    )
    sentence = t("companion.vaults.words_left")

    assert sentence != "companion.vaults.words_left"
    assert not any(sentence in text for text in out["false"])
    box, _, warning = out["true"]
    assert sentence in box
    assert sentence in warning
