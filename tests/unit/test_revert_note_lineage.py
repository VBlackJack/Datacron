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
"""A revert only restores versions recorded for the note now at the path."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from datacron.core import vault_writer as vault_writer_module
from datacron.core.config import Settings
from datacron.core.hashing import sha256_bytes
from datacron.core.operation_log import OperationRecord
from datacron.core.paths import PathConfinementError, sidecar_index_db
from datacron.core.revert_lineage import revert_lineage_hashes
from datacron.core.scope import AccessMode, ScopedVaultWriter, SingleTenantVaultScope
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import _append_journal_impl, _create_note_ai_impl, _get_note_impl
from datacron.mcp.tools.ops import _get_note_history_impl
from datacron.mcp.tools.write import _revert_note_impl

_MARKER_A: Final = "Sealed marker of note A."
_MARKER_C: Final = "Private marker of note C."
_DENIED_PREFIX: Final = "denied/"


class _DenyPrefixScope:
    """Restriction scope that refuses every path under one folder, for read and write."""

    def __init__(self, vault: Path, config: Settings) -> None:
        self._vault = vault.resolve()
        self._delegate = SingleTenantVaultScope(vault, config)

    @staticmethod
    def _denied(rel_path: str) -> bool:
        return rel_path.replace("\\", "/").strip("/").casefold().startswith(_DENIED_PREFIX)

    def _check(self, resolved: Path) -> Path:
        rel = resolved.relative_to(self._vault).as_posix()
        if self._denied(rel):
            raise PathConfinementError(f"Path {rel} is outside the active vault scope")
        return resolved

    def authorize_path(self, path: Path, access: AccessMode) -> Path:
        return self._check(self._delegate.authorize_path(path, access))

    def authorize_rel_path(self, rel_path: str, access: AccessMode) -> Path:
        return self._check(self._delegate.authorize_rel_path(rel_path, access))

    def allows_rel_path(self, rel_path: str, access: AccessMode) -> bool:
        return not self._denied(rel_path) and self._delegate.allows_rel_path(rel_path, access)

    def authorize_note_rel_path(self, rel_path: str) -> Path:
        return self._check(self._delegate.authorize_note_rel_path(rel_path))

    def allows_note_rel_path(self, rel_path: str) -> bool:
        return not self._denied(rel_path) and self._delegate.allows_note_rel_path(rel_path)

    def admits_walked_note(self, rel_path: str, path: Path) -> bool:
        return not self._denied(rel_path) and self._delegate.admits_walked_note(rel_path, path)


async def _make_app(
    tmp_vault: Path,
    *,
    deny_scope: bool,
    write_paths: list[Path] | None = None,
) -> tuple[DatacronApp, SQLiteFTS5Store]:
    cfg_dir = tmp_vault / ".datacron"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "VAULT.yaml").write_text("excluded_folders:\n  - Private\n", encoding="utf-8")
    settings = Settings(
        vault_root=tmp_vault,
        read_paths=[tmp_vault],
        write_paths=[tmp_vault] if write_paths is None else write_paths,
        durability="best-effort",
    )
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(tmp_vault, settings=settings))
    app = build_app(
        settings=settings,
        vault_root=tmp_vault,
        chunker=MarkdownChunker(),
        store=store,
        scope=_DenyPrefixScope(tmp_vault, settings) if deny_scope else None,
    )
    return app, store


@pytest.fixture
async def excl_app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    app, store = await _make_app(tmp_vault, deny_scope=False)
    try:
        yield app
    finally:
        await store.close()


@pytest.fixture
async def deny_app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    app, store = await _make_app(tmp_vault, deny_scope=True)
    try:
        yield app
    finally:
        await store.close()


async def _create_with_history(
    app: DatacronApp, rel: str, title: str, marker: str
) -> tuple[str, str]:
    """Create a note, append once so v1 lands in history; return (note_id, v1_hash)."""
    created = await _create_note_ai_impl(
        app,
        rel_path=rel,
        title=title,
        body=f"# {title}\n\n## Log\n\n{marker}\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    assert "error" not in created, created
    v1 = created["content_hash"]
    appended = await _append_journal_impl(
        app, rel_path=rel, heading="Log", entry="Second entry.", expected_hash=v1
    )
    assert "error" not in appended, appended
    return created["created"]["id"], v1


def _journal_move(
    app: DatacronApp,
    note_id: str,
    source: str,
    dest: str,
    *,
    journal_source: str | None = None,
) -> None:
    """Move the file on disk and journal it the way a manifest move does (record at dest).

    ``journal_source`` lets the record spell the source differently from the
    path on disk, so a case-variant spelling can be journaled on a
    case-sensitive filesystem too.
    """
    writer = app.vault_writer
    assert isinstance(writer, ScopedVaultWriter)
    delegate: Any = writer._delegate
    src = app.vault_root / source
    dst = app.vault_root / dest
    dst.parent.mkdir(parents=True, exist_ok=True)
    raw = src.read_bytes()
    src.rename(dst)
    h = sha256_bytes(raw)
    delegate._operation_journal.append_record(
        OperationRecord(
            operation_id="01M8VHH00000000000000MOVEP",
            timestamp=(datetime.now(UTC) + timedelta(seconds=2)).isoformat(),
            op="apply_organization_manifest",
            tool="apply_organization_manifest",
            note_id=note_id,
            rel_path=dest,
            before_hash=h,
            after_hash=h,
            actor="test",
            parameters={
                "batch_member_kind": "move_replace_exact",
                "source_rel_path": journal_source or source,
                "target_before_hash": None,
            },
            history_stored=False,
        )
    )


def _dump(result: dict[str, Any]) -> str:
    return json.dumps(result, default=str)


async def _create_b(app: DatacronApp, rel: str) -> tuple[str, bytes]:
    created = await _create_note_ai_impl(
        app,
        rel_path=rel,
        title="B",
        body="# B\n\nPublic body of B.\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    assert "error" not in created, created
    return created["created"]["id"], (app.vault_root / rel).read_bytes()


async def _path_reuse_scenario(app: DatacronApp, dest: str) -> None:
    rel = "notes/x.md"
    a_id, a_v1 = await _create_with_history(app, rel, "A", _MARKER_A)
    _journal_move(app, a_id, rel, dest)
    await app.store.delete_note(a_id)
    b_id, b_bytes = await _create_b(app, rel)

    reverted = await _revert_note_impl(app, note=b_id, to_hash=a_v1)

    assert "error" in reverted, "revert of B to A's hash was accepted"
    assert (app.vault_root / rel).read_bytes() == b_bytes
    for target in (rel, b_id):
        read = await _get_note_impl(app, id_or_path=target, fmt="full")
        assert _MARKER_A not in _dump(read)


async def test_path_reuse_after_move_into_excluded_folder(excl_app: DatacronApp) -> None:
    await _path_reuse_scenario(excl_app, "Private/x.md")


async def test_path_reuse_after_move_into_scope_denied_folder(deny_app: DatacronApp) -> None:
    await _path_reuse_scenario(deny_app, "denied/x.md")


async def test_cross_note_hash_without_move_is_refused(excl_app: DatacronApp) -> None:
    _c_id, c_v1 = await _create_with_history(excl_app, "notes/c.md", "C", _MARKER_C)
    d_id, d_bytes = await _create_b(excl_app, "notes/d.md")

    reverted = await _revert_note_impl(excl_app, note=d_id, to_hash=c_v1)

    assert "error" in reverted
    assert (excl_app.vault_root / "notes/d.md").read_bytes() == d_bytes


async def test_manifest_move_out_then_file_written_outside_datacron(
    excl_app: DatacronApp,
) -> None:
    rel = "notes/x.md"
    a_id, a_v1 = await _create_with_history(excl_app, rel, "A", _MARKER_A)
    _journal_move(excl_app, a_id, rel, "Private/x.md")
    foreign = b"# B\n\nWritten straight to disk.\n"
    (excl_app.vault_root / rel).write_bytes(foreign)

    reverted = await _revert_note_impl(
        excl_app, note=rel, to_hash=a_v1, expected_hash=sha256_bytes(foreign)
    )

    assert "error" in reverted
    assert (excl_app.vault_root / rel).read_bytes() == foreign


async def test_case_variant_move_source_is_a_departure(
    excl_app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault_writer_module, "filesystem_folds_case", lambda _root: True)
    rel = "notes/x.md"
    a_id, a_v1 = await _create_with_history(excl_app, rel, "A", _MARKER_A)
    _journal_move(excl_app, a_id, rel, "Private/x.md", journal_source="Notes/X.md")
    foreign = b"# B\n\nWritten straight to disk.\n"
    (excl_app.vault_root / rel).write_bytes(foreign)

    reverted = await _revert_note_impl(
        excl_app, note=rel, to_hash=a_v1, expected_hash=sha256_bytes(foreign)
    )

    assert "error" in reverted


async def test_create_over_file_deleted_outside_datacron_starts_a_new_lineage(
    excl_app: DatacronApp,
) -> None:
    rel = "notes/x.md"
    _a_id, a_v1 = await _create_with_history(excl_app, rel, "A", _MARKER_A)
    (excl_app.vault_root / rel).unlink()
    b_id, b_bytes = await _create_b(excl_app, rel)

    reverted = await _revert_note_impl(excl_app, note=b_id, to_hash=a_v1)

    assert "error" in reverted
    assert (excl_app.vault_root / rel).read_bytes() == b_bytes


async def test_refused_hash_reads_like_an_unknown_hash(excl_app: DatacronApp) -> None:
    rel = "notes/x.md"
    a_id, a_v1 = await _create_with_history(excl_app, rel, "A", _MARKER_A)
    _journal_move(excl_app, a_id, rel, "Private/x.md")
    b_id, _b_bytes = await _create_b(excl_app, rel)

    refused = await _revert_note_impl(excl_app, note=b_id, to_hash=a_v1)
    unknown = await _revert_note_impl(excl_app, note=b_id, to_hash="0" * 64)

    assert "error" in refused
    assert "error" in unknown
    assert refused["error"]["message"].replace(a_v1, "H") == unknown["error"]["message"].replace(
        "0" * 64, "H"
    )


async def test_own_revert_to_earlier_version_still_works(excl_app: DatacronApp) -> None:
    rel = "notes/x.md"
    a_id, a_v1 = await _create_with_history(excl_app, rel, "A", _MARKER_A)

    reverted = await _revert_note_impl(excl_app, note=a_id, to_hash=a_v1)

    assert "error" not in reverted, reverted
    assert _MARKER_A in (excl_app.vault_root / rel).read_text(encoding="utf-8")
    assert "Second entry." not in (excl_app.vault_root / rel).read_text(encoding="utf-8")


async def test_revert_to_the_create_after_hash_still_works(excl_app: DatacronApp) -> None:
    rel = "notes/x.md"
    created = await _create_note_ai_impl(
        excl_app,
        rel_path=rel,
        title="A",
        body="# A\n\n## Log\n\nFirst.\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    v1 = created["content_hash"]
    appended = await _append_journal_impl(
        excl_app, rel_path=rel, heading="Log", entry="Second.", expected_hash=v1
    )
    assert "error" not in appended, appended

    reverted = await _revert_note_impl(excl_app, note=rel, to_hash=v1)

    assert "error" not in reverted, reverted


async def test_history_by_path_flags_only_the_current_notes_restore_points(
    excl_app: DatacronApp,
) -> None:
    rel = "notes/x.md"
    a_id, a_v1 = await _create_with_history(excl_app, rel, "A", _MARKER_A)
    _journal_move(excl_app, a_id, rel, "Private/x.md")
    b_id, b_bytes = await _create_b(excl_app, rel)
    b_v1 = sha256_bytes(b_bytes)
    appended = await _append_journal_impl(
        excl_app, rel_path=rel, heading="B", entry="Own entry.", expected_hash=b_v1
    )
    assert "error" not in appended, appended

    history = await _get_note_history_impl(excl_app, note=rel, limit=50)

    flags = {
        op["before_hash"]: op["restore_available"]
        for op in history["operations"]
        if op["before_hash"] is not None
    }
    assert flags[a_v1] is False
    assert flags[b_v1] is True
    assert history["operations"], b_id
    assert all(op["rel_path"] == rel for op in history["operations"])


# Pure lineage function over synthetic journals.

_NOTE_A: Final = "01AAAAAAAAAAAAAAAAAAAAAAAA"
_NOTE_B: Final = "01BBBBBBBBBBBBBBBBBBBBBBBB"
_NOTE_C: Final = "01CCCCCCCCCCCCCCCCCCCCCCCC"


def _rec(
    op: str,
    path: str,
    before: str | None,
    after: str,
    note_id: str | None,
    **parameters: str | None,
) -> OperationRecord:
    return OperationRecord(
        operation_id="01M8VHH00000000000000TEST0",
        timestamp="2026-01-01T00:00:00+00:00",
        op=op,
        tool=op,
        note_id=note_id,
        rel_path=path,
        before_hash=before,
        after_hash=after,
        actor="test",
        parameters=dict(parameters),
        history_stored=True,
    )


def _lineage(
    records: list[OperationRecord],
    live_id: str | None,
    *,
    path: str = "n/x.md",
    fold_case: bool = False,
) -> frozenset[str]:
    return revert_lineage_hashes(
        records,
        path,
        b"live",
        fold_case=fold_case,
        resolve_note_id=lambda _data, _path: live_id,
    )


def test_lineage_arrival_with_before_hash_none_is_a_boundary_without_ids() -> None:
    records = [
        _rec("create", "n/x.md", None, "a1", None),
        _rec("append", "n/x.md", "a1", "a2", None),
        _rec("compact_memory_digest", "n/x.md", None, "d1", None),
        _rec("append", "n/x.md", "d1", "d2", None),
    ]

    assert _lineage(records, None) == {"d1", "d2"}


def test_lineage_departure_cuts_records_before_it_without_ids() -> None:
    records = [
        _rec("create", "n/x.md", None, "a1", None),
        _rec("append", "n/x.md", "a1", "a2", None),
        _rec("apply_organization_manifest", "P/x.md", "a2", "a2", None, source_rel_path="n/x.md"),
        _rec("create", "n/x.md", None, "b1", None),
    ]

    assert _lineage(records, None) == {"b1"}


def test_lineage_departure_record_itself_is_not_at_the_path() -> None:
    records = [
        _rec("append", "n/x.md", "a1", "a2", None),
        _rec("apply_organization_manifest", "n/x.md", "a2", "a3", None, source_rel_path="n/x.md"),
        _rec("append", "n/x.md", "a3", "a4", None),
    ]

    assert _lineage(records, None) == {"a3", "a4"}


def test_lineage_move_back_in_after_a_move_out_is_an_arrival() -> None:
    records = [
        _rec("create", "n/x.md", None, "a1", _NOTE_A),
        _rec(
            "apply_organization_manifest", "P/x.md", "a1", "a2", _NOTE_A, source_rel_path="n/x.md"
        ),
        _rec(
            "apply_organization_manifest", "n/x.md", "a2", "a3", _NOTE_A, source_rel_path="P/x.md"
        ),
    ]

    assert _lineage(records, _NOTE_A) == {"a2", "a3"}


def test_lineage_departure_matches_case_variant_only_when_folding() -> None:
    records = [
        _rec("create", "n/x.md", None, "a1", None),
        _rec("apply_organization_manifest", "P/x.md", "a1", "a1", None, source_rel_path="N/X.md"),
        _rec("append", "n/x.md", "h9", "b2", None),
    ]

    assert _lineage(records, None, fold_case=True) == {"h9", "b2"}
    assert "a1" in _lineage(records, None, fold_case=False)


def test_lineage_stops_at_a_record_of_another_identity() -> None:
    records = [
        _rec("create", "n/x.md", None, "a1", _NOTE_A),
        _rec("append", "n/x.md", "h9", "b2", _NOTE_B),
    ]

    assert _lineage(records, _NOTE_B) == {"h9", "b2"}


def test_lineage_uses_live_identity_not_the_latest_record() -> None:
    records = [
        _rec("create", "n/x.md", None, "a1", _NOTE_A),
        _rec("append", "n/x.md", "a1", "a2", _NOTE_A),
    ]

    assert _lineage(records, _NOTE_B) == frozenset()
    assert _lineage(records, _NOTE_A) == {"a1", "a2"}


def test_lineage_survives_a_journaled_id_repair_in_both_directions() -> None:
    gained = [
        _rec("create", "n/x.md", None, "a1", _NOTE_A),
        _rec("append", "n/x.md", "a1", "a2", _NOTE_A),
        _rec("repair_id", "n/x.md", "a3", "a4", _NOTE_A),
    ]
    assert {"a1", "a2", "a4"} <= _lineage(gained, _NOTE_A)

    replaced = [
        _rec("create", "n/x.md", None, "a1", _NOTE_A),
        _rec("repair_id", "n/x.md", "a1", "a2", _NOTE_C),
    ]
    assert _lineage(replaced, _NOTE_C) == {"a1", "a2"}
    assert _lineage(replaced, _NOTE_A) == frozenset()

    replaced_after_history = [
        _rec("create", "n/x.md", None, "a1", _NOTE_A),
        _rec("append", "n/x.md", "a1", "a2", _NOTE_A),
        _rec("repair_id", "n/x.md", "a2", "a3", _NOTE_C),
    ]
    assert _lineage(replaced_after_history, _NOTE_C) == {"a1", "a2", "a3"}


def test_lineage_revert_record_is_not_an_arrival() -> None:
    records = [
        _rec("create", "n/x.md", None, "a0", _NOTE_A),
        _rec("append", "n/x.md", "a0", "a1", _NOTE_A),
        _rec("append", "n/x.md", "a1", "a2", _NOTE_A),
        _rec("revert", "n/x.md", "a2", "a1", _NOTE_A),
    ]

    assert _lineage(records, _NOTE_A) == {"a0", "a1", "a2"}


def test_lineage_revert_record_without_id_does_not_end_the_walk_early() -> None:
    records = [
        _rec("create", "n/x.md", None, "a0", None),
        _rec("append", "n/x.md", "a0", "a1", None),
        _rec("append", "n/x.md", "a1", "a2", None),
        _rec("revert", "n/x.md", "a2", "a1", None),
    ]

    assert _lineage(records, None) == {"a0", "a1", "a2"}


def test_lineage_move_in_before_hash_is_restorable() -> None:
    records = [
        _rec("create", "old/x.md", None, "a1", _NOTE_A),
        _rec(
            "apply_organization_manifest", "n/x.md", "a2", "a3", _NOTE_A, source_rel_path="old/x.md"
        ),
        _rec("append", "n/x.md", "a3", "a4", _NOTE_A),
    ]

    assert _lineage(records, _NOTE_A) == {"a2", "a3", "a4"}


def test_lineage_batch_replace_is_in_lineage() -> None:
    records = [
        _rec("create", "n/x.md", None, "a1", _NOTE_A),
        _rec(
            "apply_organization_manifest",
            "n/x.md",
            "a1",
            "a2",
            _NOTE_A,
            batch_member_kind="replace_exact",
            source_rel_path=None,
        ),
    ]

    assert _lineage(records, _NOTE_A) == {"a1", "a2"}


def test_lineage_note_without_id_never_created_in_datacron() -> None:
    records = [
        _rec("append", "n/x.md", "a1", "a2", None),
        _rec("append", "n/x.md", "a2", "a3", None),
    ]

    assert _lineage(records, None) == {"a1", "a2", "a3"}


def test_lineage_unrelated_path_records_are_ignored() -> None:
    records = [_rec("create", "n/other.md", None, "z1", _NOTE_A)]

    assert _lineage(records, _NOTE_A) == frozenset()
    assert _lineage(records, _NOTE_A, path="n/other.md") == {"z1"}


def test_lineage_idless_record_between_repair_and_older_id_ends_admission() -> None:
    records = [
        _rec("create", "n/x.md", None, "a0", _NOTE_A),
        _rec("append", "n/x.md", "a1", "a2", None),
        _rec("repair_id", "n/x.md", "a2", "a3", _NOTE_C),
    ]

    # The admission of the older identity lasts for the one record right after the
    # repair; the id-less record clears it, so the walk stops before the older id.
    assert _lineage(records, _NOTE_C) == {"a1", "a2", "a3"}


async def _history_flags_with_write_paths(
    tmp_vault: Path, write_paths: list[Path], rel: str
) -> dict[str, bool]:
    full, full_store = await _make_app(tmp_vault, deny_scope=False)
    try:
        _note_id, v1 = await _create_with_history(full, rel, "A", _MARKER_A)
    finally:
        await full_store.close()
    app, store = await _make_app(tmp_vault, deny_scope=False, write_paths=write_paths)
    try:
        history = await _get_note_history_impl(app, note=rel, limit=50)
    finally:
        await store.close()
    assert "error" not in history, history
    flags = {
        op["before_hash"]: op["restore_available"]
        for op in history["operations"]
        if op["before_hash"] is not None
    }
    assert flags == {v1: True}
    return flags


async def test_history_by_path_works_on_a_read_only_deployment(tmp_vault: Path) -> None:
    await _history_flags_with_write_paths(tmp_vault, [], "notes/x.md")


async def test_history_by_path_works_for_a_readable_note_outside_write_paths(
    tmp_vault: Path,
) -> None:
    await _history_flags_with_write_paths(tmp_vault, [tmp_vault / "other"], "notes/x.md")
