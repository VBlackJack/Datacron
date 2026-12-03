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
"""Invariant properties for byte-exact, fence-aware, atomic full reindex."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
import sys
import tracemalloc
from pathlib import Path

import pytest

from datacron.core.config import Settings, VaultConfig
from datacron.core.durability import DurabilityStatus
from datacron.core.frontmatter import serialize
from datacron.core.paths import sidecar_index_db
from datacron.core.vault import build_configured_reader
from datacron.indexing import rebuild as rebuild_module
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.rebuild import (
    REBUILD_FAULT_POINTS,
    IndexRebuildError,
    _live_note_identities,
    rebuild_index_atomic,
)
from datacron.mcp.health import build_health
from datacron.mcp.server import build_app

pytestmark = pytest.mark.invariants

_NOTE_A = "01J00000000000000000000071"
_NOTE_B = "01J00000000000000000000072"
_SUPPORTED = DurabilityStatus(backend="property-supported", directory_flush_supported=True)


def _settings(vault: Path, *, read_only: bool = False) -> Settings:
    return Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        read_only=read_only,
        max_result_count=100,
        max_result_tokens=100_000,
    )


def _serialized(note_id: str, title: str, body: str) -> str:
    return serialize(
        {
            "id": note_id,
            "title": title,
            "created": "2026-01-01T00:00:00+00:00",
            "updated": "2026-01-01T00:00:00+00:00",
            "tags": ["lot7"],
        },
        body,
    )


async def _health(vault: Path) -> tuple[dict[str, object], SQLiteFTS5Store]:
    db_path = vault / ".datacron" / "index" / "datacron.db"
    store = SQLiteFTS5Store()
    await store.open(db_path, read_only=True)
    app = build_app(
        settings=_settings(vault, read_only=True),
        vault_root=vault,
        store=store,
        durability_status=_SUPPORTED,
    )
    return await build_health(app), store


async def test_empty_vault_rebuild_publishes_each_generation(tmp_path: Path) -> None:
    """A fresh or already-indexed empty vault still publishes one complete generation."""
    vault = tmp_path / "vault"
    vault.mkdir()

    first = await rebuild_index_atomic(vault, _settings(vault), VaultConfig())
    second = await rebuild_index_atomic(vault, _settings(vault), VaultConfig())
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(vault), read_only=True)
    try:
        stats = await store.stats()
        indexed = await store.list_indexed_notes()
    finally:
        await store.close()

    assert first == {
        "checked_notes": 0,
        "reindexed_notes": 0,
        "chunk_count": 0,
        "generation": 1,
        "db_path": str(sidecar_index_db(vault)),
    }
    assert second["generation"] == 2
    assert stats.generation == 2
    assert stats.note_count == 0
    assert stats.chunk_count == 0
    assert indexed == {}
    assert not list(sidecar_index_db(vault).parent.glob("*.rebuild*"))


async def test_prop_fresh_index_zero_hash_divergence(tmp_path: Path) -> None:
    """Fresh full rebuild stores exact BOM/EOL hashes and only real wikilinks."""
    vault = tmp_path / "vault"
    vault.mkdir()
    lf_path = vault / "lf.md"
    crlf_bom_path = vault / "crlf-bom.md"
    sidecar = vault / ".datacron"
    sidecar.mkdir()
    migrated_ids = sidecar / "ulids.json.migrated"
    migrated_raw = json.dumps({"retired.md": _NOTE_A}).encode("ascii")
    migrated_ids.write_bytes(migrated_raw)
    lf_raw = _serialized(
        _NOTE_A,
        "Fence aware",
        (
            "# Fence aware\n\n"
            "```text\n[[fenced-false-positive]]\n```\n\n"
            "if [[ value != other ]]; then\n  echo safe\nfi\n\n"
            "[[real-missing-target]]\n"
        ),
    ).encode("utf-8")
    crlf_bom_raw = b"\xef\xbb\xbf" + _serialized(
        _NOTE_B,
        "Byte exact",
        "# Byte exact\n\nCRLF and BOM remain significant.\n",
    ).replace("\n", "\r\n").encode("utf-8")
    lf_path.write_bytes(lf_raw)
    crlf_bom_path.write_bytes(crlf_bom_raw)
    before = {path.name: path.read_bytes() for path in (lf_path, crlf_bom_path)}

    rebuilt = await rebuild_index_atomic(vault, _settings(vault), VaultConfig())
    health, store = await _health(vault)
    try:
        indexed = await store.list_indexed_notes()
        wikilink_chunks = await store.list_chunks_with_wikilinks()
    finally:
        await store.close()

    assert rebuilt["generation"] == 1
    assert health["index"]["hash_divergences"] == 0  # type: ignore[index]
    assert health["index"]["consistent_with_vault"] is True  # type: ignore[index]
    assert indexed["lf.md"][1] == hashlib.sha256(lf_raw).hexdigest()
    assert indexed["crlf-bom.md"][1] == hashlib.sha256(crlf_bom_raw).hexdigest()
    assert (
        indexed["crlf-bom.md"][1]
        != hashlib.sha256(
            crlf_bom_raw.decode("utf-8").lstrip("\ufeff").replace("\r\n", "\n").encode("utf-8")
        ).hexdigest()
    )
    indexed_targets = {target for chunk in wikilink_chunks for target in chunk.wikilinks_out}
    assert indexed_targets == {"real-missing-target"}
    assert health["integrity"]["broken_wikilinks"] == 1  # type: ignore[index]
    assert {path.name: path.read_bytes() for path in (lf_path, crlf_bom_path)} == before
    assert migrated_ids.read_bytes() == migrated_raw
    assert not (sidecar / "ulids.json").exists()


@pytest.mark.parametrize("fault_point", REBUILD_FAULT_POINTS)
async def test_atomic_reindex_crash_boundaries(tmp_path: Path, fault_point: str) -> None:
    """Every injected publication crash leaves the complete old or new generation."""
    vault = tmp_path / "vault"
    vault.mkdir()
    note_path = vault / "note.md"
    old_raw = _serialized(_NOTE_A, "Atomic", "# Atomic\n\nold-generation\n").encode()
    new_raw = _serialized(_NOTE_A, "Atomic", "# Atomic\n\nnew-generation\n").encode()
    note_path.write_bytes(old_raw)
    initial = await rebuild_index_atomic(vault, _settings(vault), VaultConfig())
    assert initial["generation"] == 1
    note_path.write_bytes(new_raw)

    def crash_at(point: str) -> None:
        if point == fault_point:
            raise RuntimeError(f"simulated crash at {point}")

    with pytest.raises(RuntimeError, match=fault_point):
        await rebuild_index_atomic(
            vault,
            _settings(vault),
            VaultConfig(),
            fault_injector=crash_at,
        )

    health, store = await _health(vault)
    try:
        indexed = await store.list_indexed_notes()
        stats = await store.stats()
    finally:
        await store.close()

    published_new = fault_point == "after_swap"
    expected_hash = hashlib.sha256(new_raw if published_new else old_raw).hexdigest()
    assert indexed["note.md"][1] == expected_hash
    assert stats.generation == (2 if published_new else 1)
    assert health["index"]["hash_divergences"] == (0 if published_new else 1)  # type: ignore[index]
    assert note_path.read_bytes() == new_raw
    assert not list((vault / ".datacron" / "index").glob("*.rebuild*"))


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows reports a sharing violation")
def test_publication_failure_names_the_cause_and_the_remedy(tmp_path: Path) -> None:
    """A held index must not surface as a bare WinError 32 from `os.replace`.

    The operator has no way to guess from `PermissionError` that the MCP server is
    what holds the file. Reading the source was the only route.
    """
    db_path = tmp_path / "datacron.db"
    db_path.write_bytes(b"live index")
    temp_path = tmp_path / "datacron.db.rebuild"
    temp_path.write_bytes(b"rebuilt index")

    def _sharing_violation(_source: object, _destination: object) -> None:
        raise PermissionError(13, "The process cannot access the file", None, 32)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("datacron.indexing.rebuild.os.replace", _sharing_violation)
        with pytest.raises(IndexRebuildError) as caught:
            rebuild_module._publish_index(temp_path, db_path)

    message = str(caught.value)
    assert "held open by another process" in message
    assert "datacron mcp serve" in message
    assert "Stop every MCP client and server" in message
    assert "the existing index is untouched" in message
    assert db_path.read_bytes() == b"live index"


def test_publication_failure_unrelated_to_sharing_is_not_relabelled(tmp_path: Path) -> None:
    """A denied ACL is not a held file, and POSIX replaces open files happily.

    Naming a cause the platform cannot have sends the operator hunting servers that
    are not the problem, so anything that is not a sharing violation is re-raised
    exactly as it came.
    """
    db_path = tmp_path / "datacron.db"
    db_path.write_bytes(b"live index")
    temp_path = tmp_path / "datacron.db.rebuild"
    temp_path.write_bytes(b"rebuilt index")

    def _denied(_source: object, _destination: object) -> None:
        raise PermissionError(13, "Permission denied")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("datacron.indexing.rebuild.os.replace", _denied)
        with pytest.raises(PermissionError):
            rebuild_module._publish_index(temp_path, db_path)

    assert db_path.read_bytes() == b"live index"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to replace open files")
def test_publication_over_an_index_a_server_holds_names_the_servers(tmp_path: Path) -> None:
    """A server opening the index during the rebuild fails the swap with WinError 5.

    Measured on 2026-10-01: a 14-minute rebuild of a 4410-note vault ended in a raw
    traceback because two MCP servers respawned mid-run, and the swap reported
    ERROR_ACCESS_DENIED rather than a sharing violation. No mock here: a real SQLite
    connection holds the live index the way a running server does.
    """
    db_path = tmp_path / "datacron.db"
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE live (x)")
    connection.commit()
    temp_path = tmp_path / "datacron.db.rebuild"
    temp_path.write_bytes(b"rebuilt index")
    try:
        with pytest.raises(IndexRebuildError) as caught:
            rebuild_module._publish_index(temp_path, db_path)
    finally:
        connection.close()

    assert "held open by another process" in str(caught.value)
    assert temp_path.read_bytes() == b"rebuilt index"


@pytest.mark.skipif(sys.platform != "win32", reason="the read-only attribute is a Windows case")
def test_publication_over_a_read_only_index_is_not_blamed_on_servers(tmp_path: Path) -> None:
    """The same WinError 5 from a read-only attribute is re-raised, not relabelled."""
    db_path = tmp_path / "datacron.db"
    db_path.write_bytes(b"live index")
    temp_path = tmp_path / "datacron.db.rebuild"
    temp_path.write_bytes(b"rebuilt index")
    db_path.chmod(stat.S_IREAD)
    try:
        with pytest.raises(PermissionError) as caught:
            rebuild_module._publish_index(temp_path, db_path)
    finally:
        db_path.chmod(stat.S_IREAD | stat.S_IWRITE)

    assert not isinstance(caught.value, IndexRebuildError)
    assert db_path.read_bytes() == b"live index"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to replace open files")
async def test_rebuild_refuses_up_front_when_the_index_is_held_open(tmp_path: Path) -> None:
    """The condition is knowable before the rebuild, not after minutes of work.

    BL-0103 measured the old behaviour: 2290 notes indexed, then a raw traceback at
    the swap. The whole rebuild was thrown away for a condition one handle can test.
    The reconcile sentinel is what makes this test about *up front*: without it, the
    publication path raises the same message and every other assertion still holds.
    """
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_bytes(
        _serialized(_NOTE_A, "Held", "# Held\n\nBody.\n").encode("utf-8")
    )
    await rebuild_index_atomic(vault, _settings(vault), VaultConfig())
    db_path = sidecar_index_db(vault)
    before = db_path.read_bytes()

    async def _must_not_run(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("reconcile ran: the refusal was not up front")

    holder = sqlite3.connect(db_path)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("datacron.indexing.rebuild.reconcile", _must_not_run)
            with pytest.raises(IndexRebuildError) as caught:
                await rebuild_index_atomic(vault, _settings(vault), VaultConfig())
    finally:
        holder.close()

    assert "held open by another process" in str(caught.value)
    assert db_path.read_bytes() == before
    assert not list(db_path.parent.glob("*.rebuild*"))


async def test_rebuild_validation_memory_does_not_follow_the_vault(tmp_path: Path) -> None:
    """The check that lets a rebuild publish must not need the vault in RAM to run.

    It compares the temp index against the live vault, and it built that comparison
    by listing every note: each one carries its body and the whole file, all alive at
    once, to produce a mapping of two short strings per note. ``reconcile`` avoids
    exactly that, keeping identities rather than notes and saying so in its
    docstring, and the validation undid it three statements later. On a large vault
    it is the rebuild's peak, and being killed there wastes the expensive part after
    it has already succeeded.

    The two vaults hold the same number of notes and twenty times the text. The peak
    must follow the identities, which are two short strings per note, and not the
    content. Comparing the two forms against each other inside one process does not
    work: whichever runs first measures about three times higher, for identical code.

    The warm-up enumeration is kept alive across the measured window on purpose.
    CPython's pathlib interns every path component with ``sys.intern`` (3.11 to
    3.13). On 3.11 and 3.13 those interned strings are mortal: when the warm-up's
    Path objects were dropped, their components left the interpreter-wide interned
    string table, and the measured pass interned them again. That table resizes once
    its usable slots run out, at a point set by the whole process history, and the
    new table (1,922,416 bytes at 2^17 slots locally, about 3.9 MB on the CI runner
    that failed) was traced in whichever window triggered it. When it landed in the
    second window the test failed (``peak went from 144867 to 4029799 bytes``,
    Windows, Python 3.13.17) without anything following the vault. Holding the
    warm-up means the measured pass only looks those strings up and inserts nothing,
    so the table cannot resize inside the window.
    """
    note_count = 100
    peaks: list[int] = []
    for repeats in (20, 400):
        body = "lorem ipsum dolor sit amet consectetur adipiscing elit. " * repeats
        vault = tmp_path / f"vault-{repeats}"
        (vault / "notes").mkdir(parents=True)
        for index in range(note_count):
            (vault / "notes" / f"note-{index:04d}.md").write_text(
                f"# Note {index}" + chr(10) + chr(10) + body + chr(10),
                encoding="utf-8",
            )
        reader = build_configured_reader(vault, read_only=True)
        warm_paths = await reader.note_paths()

        tracemalloc.start()
        identities = await _live_note_identities(reader)
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
        assert len(identities) == note_count
        assert len(warm_paths) == note_count

    # Twenty times the text, the same notes: the peak must barely move, because only
    # one note is alive at a time and what is kept is two short strings per note.
    assert peaks[1] < peaks[0] * 2, f"peak went from {peaks[0]} to {peaks[1]} bytes"


async def test_rebuild_validation_sees_a_note_edited_while_it_ran(tmp_path: Path) -> None:
    """The check reads the vault again on purpose, and that is why it must keep doing so.

    Taking the identities from the pass that built the index would also remove a read
    of the vault, and it is what the audit proposed. It would also stop the check
    catching a note edited while the rebuild ran, which is the one case where
    publishing the index would publish something already wrong. This pins the
    independence rather than the number of reads.
    """
    vault = tmp_path / "vault"
    (vault / "notes").mkdir(parents=True)
    target = vault / "notes" / "edited.md"
    target.write_text("# Before" + chr(10) + chr(10) + "original body" + chr(10), "utf-8")
    stable = vault / "notes" / "stable.md"
    stable.write_text("# Stable" + chr(10) + chr(10) + "body" + chr(10), "utf-8")
    reader = build_configured_reader(vault, read_only=True)

    before = await _live_note_identities(reader)
    target.write_text("# After" + chr(10) + chr(10) + "edited body" + chr(10), "utf-8")
    after = await _live_note_identities(reader)

    assert before["notes/stable.md"] == after["notes/stable.md"]
    assert before["notes/edited.md"] != after["notes/edited.md"]


async def test_rebuild_publishes_despite_an_undecodable_note(tmp_path: Path) -> None:
    """The index build skips a legacy-encoded note, so the check must skip it too.

    The check read every note without handling errors, and one file saved in
    cp1252 failed every rebuild with UnicodeDecodeError: the command meant to
    repair the index could not run while the vault held such a note.
    """
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "good.md").write_text(_serialized(_NOTE_A, "Good", "# Good\n\nbody\n"), "utf-8")
    (vault / "legacy.md").write_bytes("# Café\n\ncrème\n".encode("cp1252"))

    rebuilt = await rebuild_index_atomic(vault, _settings(vault), VaultConfig())

    assert rebuilt["checked_notes"] == 2
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(vault), read_only=True)
    try:
        indexed = await store.list_indexed_notes()
    finally:
        await store.close()
    assert set(indexed) == {"good.md"}


async def test_note_paths_enumerates_exactly_what_stat_notes_does(tmp_path: Path) -> None:
    """Three enumerations of the same vault must agree on which notes exist.

    The rebuild's validation walks the vault a third time, and the whole point of
    reusing this walk is that it is the one ``reconcile`` and the read repair use.
    A different answer here would not look like a bug: the validation would report
    the index as divergent from a vault that matches it, and refuse to publish a
    rebuild that was correct.
    """
    vault = tmp_path / "vault"
    (vault / "notes" / "nested").mkdir(parents=True)
    (vault / ".datacron").mkdir()
    (vault / "notes" / "plain.md").write_text("# Plain" + chr(10), encoding="utf-8")
    (vault / "notes" / "with space.md").write_text("# Spaced" + chr(10), encoding="utf-8")
    (vault / "notes" / "nested" / "accentue.md").write_text("# Accent" + chr(10), encoding="utf-8")
    (vault / "notes" / "not-a-note.txt").write_text("ignored", encoding="utf-8")
    (vault / ".datacron" / "hidden.md").write_text("# Hidden" + chr(10), encoding="utf-8")
    reader = build_configured_reader(vault, read_only=True)

    walked = await reader.note_paths()
    statted = await reader.stat_notes()
    listed = await reader.list_notes()

    assert walked == {rel_path: path for rel_path, (path, _mtime) in statted.items()}
    assert sorted(walked) == sorted(note.rel_path for note in listed)
    assert "notes/nested/accentue.md" in walked


async def test_note_paths_does_not_stat_the_files_it_enumerates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skipping the stat sweep is the reason this exists, so it is pinned.

    The validation opens every note it enumerates, so the mtimes ``stat_notes``
    collects are gathered and thrown away. Measured alone on 1200 notes, the sweep
    is 88 ms against 18 ms without it.
    """
    vault = tmp_path / "vault"
    (vault / "notes").mkdir(parents=True)
    for index in range(5):
        (vault / "notes" / f"note-{index}.md").write_text(f"# {index}" + chr(10), encoding="utf-8")
    reader = build_configured_reader(vault, read_only=True)

    monkeypatch.setattr(
        Path, "stat", lambda *_args, **_kwargs: pytest.fail("note_paths stat()ed a note")
    )

    assert len(await reader.note_paths()) == 5


async def test_a_rollback_journal_blocks_the_atomic_rebuild(tmp_path: Path) -> None:
    """The offline guard listed the sidecars this configuration never creates.

    Nothing sets a journal mode, so the store runs in SQLite's default delete
    mode: a write transaction writes ``<db>-journal`` and no ``-wal`` or
    ``-shm`` ever appears. The guard could therefore only ever see files that
    do not exist here, and passed over both a concurrent writer and a hot
    rollback journal left by a crashed one - after which a brand new database
    is published beside a journal belonging to an unrelated transaction, and
    the next open replays those pages into it.
    """
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_bytes(_serialized(_NOTE_A, "Note", "# Note\n\nBody.\n").encode())
    await rebuild_index_atomic(vault, _settings(vault), VaultConfig())

    db_path = sidecar_index_db(vault)
    journal = db_path.with_name(f"{db_path.name}-journal")
    journal.write_bytes(b"not a real journal, but the guard must not step over it")

    with pytest.raises(IndexRebuildError, match="offline index"):
        await rebuild_index_atomic(vault, _settings(vault), VaultConfig())

    assert journal.exists(), "refusing must not delete the evidence it refused on"
