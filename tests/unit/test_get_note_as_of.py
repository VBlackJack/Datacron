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
"""Tests for point-in-time historical reads via ``get_note(as_of=...)``."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from datacron.core.config import Settings
from datacron.core.hashing import sha256_bytes
from datacron.core.operation_log import OperationJournal, OperationRecord
from datacron.core.paths import PathConfinementError, sidecar_index_db
from datacron.core.scope import (
    AccessMode,
    ScopedVaultWriter,
    SingleTenantVaultScope,
)
from datacron.core.security import REDACTED
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import (
    _append_journal_impl,
    _create_note_ai_impl,
    _get_note_impl,
    _patch_note_section_impl,
)


@pytest.fixture
async def hist_app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    cfg_dir = tmp_vault / ".datacron"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "VAULT.yaml").write_text("excluded_folders:\n  - Private\n", encoding="utf-8")
    settings = Settings(
        vault_root=tmp_vault,
        read_paths=[tmp_vault],
        write_paths=[tmp_vault],
        durability="best-effort",
    )
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(tmp_vault, settings=settings))
    try:
        yield build_app(
            settings=settings,
            vault_root=tmp_vault,
            chunker=MarkdownChunker(),
            store=store,
        )
    finally:
        await store.close()


async def test_get_note_as_of_reads_historical_snapshot_across_formats(
    hist_app: DatacronApp,
) -> None:
    rel = "_memory/facts/asof-note.md"
    v1 = await _create_note_ai_impl(
        hist_app,
        rel_path=rel,
        title="AsOf Note",
        body="# AsOf Note\n\n## Log\n\nVersion one marker.\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    recs_after_v1 = await hist_app.vault_writer.list_operations()
    op1 = next(r for r in recs_after_v1 if r.rel_path == rel)

    v2 = await _append_journal_impl(
        hist_app,
        rel_path=rel,
        heading="Log",
        entry="Version two marker.",
        expected_hash=v1["content_hash"],
    )
    assert v2["content_hash"] != v1["content_hash"]

    past_full = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of=op1.timestamp)
    assert "error" not in past_full
    assert past_full["historical"] is True
    assert past_full["as_of"] == op1.timestamp
    assert past_full["historical_op_id"] == op1.operation_id
    assert past_full["content_hash"] == v1["content_hash"]
    assert "Version one marker." in past_full["content"]
    assert "Version two marker." not in past_full["content"]

    past_meta = await _get_note_impl(hist_app, id_or_path=rel, fmt="metadata", as_of=op1.timestamp)
    assert past_meta["historical"] is True
    assert past_meta["content_hash"] == v1["content_hash"]

    past_map = await _get_note_impl(hist_app, id_or_path=rel, fmt="map", as_of=op1.timestamp)
    assert past_map["historical"] is True
    assert past_map["headings"]


async def test_get_note_as_of_redacts_secrets_in_historical_bytes(hist_app: DatacronApp) -> None:
    rel = "_memory/facts/asof-secret.md"
    v1 = await _create_note_ai_impl(
        hist_app,
        rel_path=rel,
        title="Secret History",
        body="# Secret History\n\n## Details\n\npassword=hist-secret-999\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    op1 = next(r for r in await hist_app.vault_writer.list_operations() if r.rel_path == rel)
    await _patch_note_section_impl(
        hist_app,
        rel_path=rel,
        heading="Details",
        new_content="password=cleared-now",
        expected_hash=v1["content_hash"],
    )

    past = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of=op1.timestamp)

    assert REDACTED in past["content"]
    assert "hist-secret-999" not in past["content"]


async def test_get_note_as_of_uses_before_hash_and_enforces_errors(
    hist_app: DatacronApp,
) -> None:
    rel = "_memory/facts/before-hash.md"
    v1_bytes = b"---\nid: 01J5B0F0000000000000000001\ntitle: Before\n---\n# Before\n\nInitial.\n"
    v2_bytes = b"---\nid: 01J5B0F0000000000000000001\ntitle: Before\n---\n# Before\n\nUpdated.\n"
    h1 = sha256_bytes(v1_bytes)
    h2 = sha256_bytes(v2_bytes)
    history_dir = hist_app.vault_root / ".datacron" / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    (history_dir / h1).write_bytes(v1_bytes)
    (history_dir / h2).write_bytes(v2_bytes)
    target_file = hist_app.vault_root / rel
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_bytes(v2_bytes)

    t_op = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    OperationJournal(hist_app.vault_root, retention_days=30, history_mode="full").append_record(
        OperationRecord(
            operation_id="01J5B0F0000000000000000099",
            timestamp=t_op.isoformat(),
            op="patch_section",
            tool="patch_note_section",
            note_id="01J5B0F0000000000000000001",
            rel_path=rel,
            before_hash=h1,
            after_hash=h2,
            actor="tester",
            parameters={},
            history_stored=True,
        )
    )

    prior_date = (t_op - timedelta(days=1)).date().isoformat()
    before = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of=prior_date)
    assert "error" not in before
    assert before["content_hash"] == h1
    assert "Initial." in before["content"]

    bad_chunk = await _get_note_impl(
        hist_app, id_or_path="01J5B0F0000000000000000001::0", fmt="full", as_of="2026-06-15"
    )
    assert "error" in bad_chunk

    bad_fmt = await _get_note_impl(hist_app, id_or_path=rel, fmt="chunk", as_of="2026-06-15")
    assert "error" in bad_fmt

    bad_date = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of="not-a-date")
    assert "error" in bad_date

    excluded = await _get_note_impl(
        hist_app, id_or_path="Private/secret.md", fmt="full", as_of="2026-06-15"
    )
    assert "error" in excluded


async def test_get_note_as_of_resolves_latest_version_and_unedited_note(
    hist_app: DatacronApp,
) -> None:
    rel = "_memory/facts/current-version.md"
    created = await _create_note_ai_impl(
        hist_app,
        rel_path=rel,
        title="Current Version",
        body="# Current Version\n\n## Details\n\nFirst state.\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    ops = [r for r in await hist_app.vault_writer.list_operations() if r.rel_path == rel]
    latest_ts = ops[-1].timestamp

    # Unedited created note resolved at its creation timestamp and today's UTC date
    at_create = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of=latest_ts)
    assert "error" not in at_create
    assert at_create["content_hash"] == created["content_hash"]
    assert "First state." in at_create["content"]

    # After patching, querying at the latest op timestamp resolves the live version
    patched = await _patch_note_section_impl(
        hist_app,
        rel_path=rel,
        heading="Details",
        new_content="Updated live state.",
        expected_hash=created["content_hash"],
    )
    ops_after = [r for r in await hist_app.vault_writer.list_operations() if r.rel_path == rel]
    at_latest = await _get_note_impl(
        hist_app, id_or_path=rel, fmt="full", as_of=ops_after[-1].timestamp
    )
    assert "error" not in at_latest
    assert at_latest["content_hash"] == patched["content_hash"]
    assert "Updated live state." in at_latest["content"]


async def test_get_note_as_of_isolates_reused_path_by_ulid(hist_app: DatacronApp) -> None:
    from datacron.mcp.tools.write import _create_note_ai_impl, _patch_note_section_impl

    rel = "_memory/facts/reused.md"
    first = await _create_note_ai_impl(
        hist_app,
        rel_path=rel,
        title="Note A",
        body="# Note A\n\n## Details\n\nAlpha #inline_a\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    await _patch_note_section_impl(
        hist_app,
        rel_path=rel,
        heading="Details",
        new_content="Alpha v2.",
        expected_hash=first["content_hash"],
    )
    first_path = hist_app.vault_root / rel
    first_path.unlink()
    second = await _create_note_ai_impl(
        hist_app,
        rel_path=rel,
        title="Note B",
        body="# Note B\n\n## Details\n\nBeta #inline_b\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    ops_b = [
        r
        for r in await hist_app.vault_writer.list_operations()
        if r.note_id == second["created"]["id"]
    ]
    # Inline #tag preserved on historical read and Note A's timestamp is not returned as Note B
    at_b = await _get_note_impl(
        hist_app, id_or_path=second["created"]["id"], fmt="full", as_of=ops_b[-1].timestamp
    )
    assert "error" not in at_b
    assert "inline_b" in at_b["tags"]
    assert "Beta" in at_b["content"]
    # Deleted Note A still resolvable by its ULID as_of its creation
    ops_a = [
        r
        for r in await hist_app.vault_writer.list_operations()
        if r.note_id == first["created"]["id"]
    ]
    at_a = await _get_note_impl(
        hist_app, id_or_path=first["created"]["id"], fmt="full", as_of=ops_a[0].timestamp
    )
    assert "error" not in at_a
    assert "Alpha" in at_a["content"]
    assert "inline_a" in at_a["tags"]
    b_before_birth = await _get_note_impl(
        hist_app, id_or_path=second["created"]["id"], fmt="full", as_of=ops_a[0].timestamp
    )
    assert "error" in b_before_birth


async def test_get_note_as_of_blocks_excluded_ulid_and_leading_slash(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Historical ULID reads must not bypass excluded_folders or accept rooted paths."""
    rel = "_memory/facts/will-exclude.md"
    created = await _create_note_ai_impl(
        hist_app,
        rel_path=rel,
        title="Secret later",
        body="# Secret later\n\nBody.\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    note_id = created["created"]["id"]
    ops = [r for r in await hist_app.vault_writer.list_operations() if r.note_id == note_id]
    (hist_app.vault_root / rel).unlink()
    await hist_app.store.delete_note(note_id)

    moved_record = OperationRecord(
        operation_id="01M8VHH00000000000000MOVED",
        timestamp=datetime.now(UTC).isoformat(),
        op="move",
        tool="apply_organization_manifest",
        note_id=note_id,
        rel_path="Private/moved.md",
        before_hash=ops[0].after_hash,
        after_hash=ops[0].after_hash,
        actor="test",
        parameters={},
        history_stored=False,
    )
    journal = _patch_journal_source(hist_app, monkeypatch, [*ops, moved_record])

    ulid_res = await _get_note_impl(
        hist_app, id_or_path=note_id, fmt="full", as_of=ops[0].timestamp
    )
    assert "error" in ulid_res

    slash_res = await _get_note_impl(
        hist_app, id_or_path=f"/{rel}", fmt="full", as_of=ops[0].timestamp
    )
    assert "error" in slash_res
    assert journal.calls >= 1


class _JournalSource:
    """Stand-in journal source that counts how often it is consulted."""

    def __init__(self, records: list[OperationRecord]) -> None:
        self.records = records
        self.calls = 0

    async def list_operations(self) -> list[OperationRecord]:
        self.calls += 1
        return list(self.records)


def _patch_journal_source(
    app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    records: list[OperationRecord],
) -> _JournalSource:
    """Feed ``records`` in below the scope so they pass the real readability check."""
    writer = app.vault_writer
    assert isinstance(writer, ScopedVaultWriter)
    source = _JournalSource(records)
    monkeypatch.setattr(writer._delegate, "list_operations", source.list_operations)
    return source


def test_build_historical_note_falls_back_on_corrupt_frontmatter() -> None:
    from datacron.mcp.tools.read import _build_historical_note

    note = _build_historical_note(
        b"---\ntitle: [unterminated\n---\n\nBody text\n",
        "_memory/facts/bad-yaml.md",
        "a" * 64,
        "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        datetime.now(UTC).isoformat(),
    )
    assert note.frontmatter == {}
    assert "Body text" in note.content


def _history_op(
    rel: str,
    *,
    op_id: str,
    stamp: datetime,
    note_id: str,
    before: bytes | None,
    after: bytes,
    parameters: dict[str, str | None] | None = None,
    op: str = "patch_section",
) -> OperationRecord:
    return OperationRecord(
        operation_id=op_id,
        timestamp=stamp.isoformat(),
        op=op,
        tool="apply_organization_manifest" if parameters else "patch_note_section",
        note_id=note_id,
        rel_path=rel,
        before_hash=sha256_bytes(before) if before is not None else None,
        after_hash=sha256_bytes(after),
        actor="tester",
        parameters=dict(parameters or {}),
        history_stored=before is not None,
    )


def _store_history(app: DatacronApp, *blobs: bytes) -> None:
    history_dir = app.vault_root / ".datacron" / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    for blob in blobs:
        (history_dir / sha256_bytes(blob)).write_bytes(blob)


async def test_get_note_as_of_by_path_refuses_note_moved_into_excluded_folder(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rel = "notes/plan.md"
    created = await _create_note_ai_impl(
        hist_app,
        rel_path=rel,
        title="Plan",
        body="# Plan\n\nOriginal plan.\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    note_id = created["created"]["id"]
    ops = [r for r in await hist_app.vault_writer.list_operations() if r.note_id == note_id]
    # Keep the snapshot retrievable so only the admission check can refuse the read.
    _store_history(hist_app, (hist_app.vault_root / rel).read_bytes())
    (hist_app.vault_root / rel).unlink()
    await hist_app.store.delete_note(note_id)
    moved = OperationRecord(
        operation_id="01M8VHH00000000000000MOVEP",
        timestamp=(datetime.now(UTC) + timedelta(seconds=5)).isoformat(),
        op="apply_organization_manifest",
        tool="apply_organization_manifest",
        note_id=note_id,
        rel_path="Private/plan.md",
        before_hash=ops[0].after_hash,
        after_hash=ops[0].after_hash,
        actor="test",
        parameters={},
        history_stored=False,
    )
    journal = _patch_journal_source(hist_app, monkeypatch, [*ops, moved])

    by_path = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of=ops[0].timestamp)
    by_id = await _get_note_impl(hist_app, id_or_path=note_id, fmt="full", as_of=ops[0].timestamp)

    assert "error" in by_id
    assert "error" in by_path
    assert "Access denied" in by_path["error"]["message"]
    assert "Original plan." not in json.dumps(by_path)
    assert journal.calls >= 1


async def test_get_note_as_of_batch_move_by_destination_path_is_not_found_before_move(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_bytes = b"---\nid: 01J5B0F0000000000000000002\ntitle: Moved\n---\n# Moved\n\nBody.\n"
    _store_history(hist_app, source_bytes)
    dest = "notes/dest.md"
    t_move = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    move = _history_op(
        dest,
        op_id="01J5B0F0000000000000000098",
        stamp=t_move,
        note_id="01J5B0F0000000000000000002",
        before=source_bytes,
        after=source_bytes,
        op="apply_organization_manifest",
        parameters={
            "batch_member_kind": "move_replace_exact",
            "source_rel_path": "notes/source.md",
            "target_before_hash": None,
        },
    )
    journal = _patch_journal_source(hist_app, monkeypatch, [move])

    before_move = await _get_note_impl(
        hist_app, id_or_path=dest, fmt="full", as_of=(t_move - timedelta(days=1)).isoformat()
    )
    after_move = await _get_note_impl(
        hist_app, id_or_path=dest, fmt="full", as_of=(t_move + timedelta(days=1)).isoformat()
    )

    assert "error" in before_move
    assert "Body." not in json.dumps(before_move)
    assert "error" not in after_move
    assert journal.calls >= 1


async def test_get_note_as_of_before_creation_outside_datacron_is_not_found(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rel = "notes/external.md"
    v1 = (
        b"---\nid: 01J5B0F0000000000000000003\ntitle: Ext\ncreated: 2026-06-10T00:00:00+00:00\n"
        b"---\n# Ext\n\nOld.\n"
    )
    v2 = v1 + b"More.\n"
    _store_history(hist_app, v1, v2)
    t_op = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    rec = _history_op(
        rel,
        op_id="01J5B0F0000000000000000097",
        stamp=t_op,
        note_id="01J5B0F0000000000000000003",
        before=v1,
        after=v2,
    )
    journal = _patch_journal_source(hist_app, monkeypatch, [rec])

    too_early = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of="2026-06-01")
    existed = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of="2026-06-12")

    assert "error" in too_early
    assert "error" not in existed
    assert "Old." in existed["content"]
    assert journal.calls >= 1


async def test_get_note_as_of_ignores_non_ulid_frontmatter_id(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rel = "notes/short-id.md"
    body = b"---\nid: my-note\ntitle: Short\n---\n# Short\n\nBody.\n"
    _store_history(hist_app, body)
    t_op = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    rec = _history_op(
        rel,
        op_id="01J5B0F0000000000000000096",
        stamp=t_op,
        note_id="01J5B0F0000000000000000004",
        before=None,
        after=body,
        op="create",
    )
    journal = _patch_journal_source(hist_app, monkeypatch, [rec])

    result = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of="2026-06-16")

    assert "error" not in result
    assert result["id"] == "01J5B0F0000000000000000004"
    assert journal.calls >= 1


async def _read_created_as_of(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    created_line: bytes,
    as_of: str,
) -> dict[str, object]:
    rel = "notes/created-variant.md"
    v1 = b"---\nid: 01J5B0F0000000000000000005\ntitle: Var\n" + created_line
    v1 += b"---\n# Var\n\nOld.\n"
    v2 = v1 + b"More.\n"
    _store_history(hist_app, v1, v2)
    rec = _history_op(
        rel,
        op_id="01J5B0F0000000000000000095",
        stamp=datetime(2026, 6, 15, 12, 0, tzinfo=UTC),
        note_id="01J5B0F0000000000000000005",
        before=v1,
        after=v2,
    )
    journal = _patch_journal_source(hist_app, monkeypatch, [rec])
    result = await _get_note_impl(hist_app, id_or_path=rel, fmt="full", as_of=as_of)
    assert journal.calls >= 1
    return result


@pytest.mark.parametrize(
    "created_line",
    [
        b"created: 05/03/2026\n",
        b'created: "{{date}}"\n',
        b'created: ""\n',
        b"created: 20260305\n",
    ],
)
async def test_get_note_as_of_unparseable_created_stays_readable(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    created_line: bytes,
) -> None:
    result = await _read_created_as_of(hist_app, monkeypatch, created_line, "2026-06-01")

    assert "error" not in result
    assert "Old." in str(result["content"])


@pytest.mark.parametrize(
    ("as_of", "readable"),
    [
        ("2026-03-04T09:59:00+00:00", False),
        ("2026-03-04T10:01:00+00:00", True),
    ],
)
async def test_get_note_as_of_date_only_created_uses_earliest_timezone(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    as_of: str,
    readable: bool,
) -> None:
    result = await _read_created_as_of(hist_app, monkeypatch, b"created: 2026-03-05\n", as_of)

    assert ("error" not in result) is readable


_DENIED_PREFIX: Final = "denied/"
_T0: Final = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
_NOTE_A: Final = "01J5B0F0000000000000000011"
_NOTE_B: Final = "01J5B0F0000000000000000012"
_NOTE_C: Final = "01J5B0F0000000000000000013"
_NEVER_SEEN: Final = "01J5B0F00000000000000000ZZ"
_BODY_A: Final = b"---\nid: 01J5B0F0000000000000000011\ntitle: A\n---\n# A\n\nSealed body A.\n"
_BODY_B: Final = b"---\nid: 01J5B0F0000000000000000012\ntitle: B\n---\n# B\n\nServed body B.\n"
_BODY_Y: Final = b"---\ntitle: Y\n---\n# Y\n\nSealed body Y.\n"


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


@pytest.fixture
async def deny_app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    settings = Settings(
        vault_root=tmp_vault,
        read_paths=[tmp_vault],
        write_paths=[tmp_vault],
        durability="best-effort",
    )
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(tmp_vault, settings=settings))
    try:
        yield build_app(
            settings=settings,
            vault_root=tmp_vault,
            chunker=MarkdownChunker(),
            store=store,
            scope=_DenyPrefixScope(tmp_vault, settings),
        )
    finally:
        await store.close()


def _at(minutes: int) -> datetime:
    return _T0 + timedelta(minutes=minutes)


def _move_params(source: str) -> dict[str, str | None]:
    return {
        "batch_member_kind": "move_replace_exact",
        "source_rel_path": source,
        "target_before_hash": None,
    }


def _create_op(op_id: str, rel: str, note_id: str, body: bytes, minute: int) -> OperationRecord:
    return _history_op(
        rel,
        op_id=op_id,
        stamp=_at(minute),
        note_id=note_id,
        before=None,
        after=body,
        op="create",
    )


def _move_op(
    op_id: str, source: str, dest: str, note_id: str, body: bytes, minute: int
) -> OperationRecord:
    return _history_op(
        dest,
        op_id=op_id,
        stamp=_at(minute),
        note_id=note_id,
        before=body,
        after=body,
        op="apply_organization_manifest",
        parameters=_move_params(source),
    )


def _refused(result: dict[str, Any], secret: str) -> dict[str, Any]:
    assert "error" in result, json.dumps(result)[:400]
    assert "Access denied" in result["error"]["message"]
    assert secret not in json.dumps(result)
    error = result["error"]
    assert isinstance(error, dict)
    return error


async def _as_of(app: DatacronApp, target: str, minute: int) -> dict[str, Any]:
    return await _get_note_impl(app, id_or_path=target, fmt="full", as_of=_at(minute).isoformat())


async def _setup_move_into_denied(
    app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    *,
    keep_on_disk: bool,
) -> tuple[str, str, list[OperationRecord], _JournalSource]:
    rel = "notes/plan.md"
    created = await _create_note_ai_impl(
        app,
        rel_path=rel,
        title="Plan",
        body="# Plan\n\nOriginal plan.\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
    )
    note_id = created["created"]["id"]
    ops = [r for r in await app.vault_writer.list_operations() if r.note_id == note_id]
    raw = (app.vault_root / rel).read_bytes()
    _store_history(app, raw)
    if keep_on_disk:
        dest = app.vault_root / "denied" / "plan.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
    (app.vault_root / rel).unlink()
    await app.store.delete_note(note_id)
    moved = OperationRecord(
        operation_id="01M8VHH00000000000000MOVEP",
        timestamp=(datetime.now(UTC) + timedelta(seconds=5)).isoformat(),
        op="apply_organization_manifest",
        tool="apply_organization_manifest",
        note_id=note_id,
        rel_path="denied/plan.md",
        before_hash=ops[0].after_hash,
        after_hash=ops[0].after_hash,
        actor="test",
        parameters={},
        history_stored=False,
    )
    journal = _patch_journal_source(app, monkeypatch, [*ops, moved])
    return rel, note_id, ops, journal


@pytest.mark.parametrize("keep_on_disk", [False, True], ids=["gone_from_disk", "live_in_denied"])
async def test_get_note_as_of_refuses_note_moved_into_scope_denied_folder(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    keep_on_disk: bool,
) -> None:
    rel, note_id, ops, journal = await _setup_move_into_denied(
        deny_app, monkeypatch, keep_on_disk=keep_on_disk
    )
    cutoff = ops[0].timestamp

    by_path = await _get_note_impl(deny_app, id_or_path=rel, fmt="full", as_of=cutoff)
    assert journal.calls == 1
    journal.calls = 0
    by_id = await _get_note_impl(deny_app, id_or_path=note_id, fmt="full", as_of=cutoff)

    _refused(by_path, "Original plan.")
    _refused(by_id, "Original plan.")
    assert by_path["error"]["message"] == f"Access denied for {rel!r}"
    assert by_id["error"]["message"] == f"Access denied for {note_id!r}"


async def test_get_note_as_of_reads_journal_once_per_call_for_sealed_note(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_history(deny_app, _BODY_A)
    journal = _patch_journal_source(
        deny_app,
        monkeypatch,
        [
            _create_op("01J5B0F0000000000000000101", "notes/a.md", _NOTE_A, _BODY_A, 0),
            _move_op(
                "01J5B0F0000000000000000102", "notes/a.md", "denied/a.md", _NOTE_A, _BODY_A, 5
            ),
        ],
    )
    for target in ("notes/a.md", _NOTE_A):
        journal.calls = 0
        result = await _as_of(deny_app, target, 1)
        _refused(result, "Sealed body A.")
        assert journal.calls == 1


async def test_get_note_as_of_refuses_realistic_batch_move_into_denied_folder(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_history(deny_app, _BODY_A)
    journal = _patch_journal_source(
        deny_app,
        monkeypatch,
        [
            _create_op("01J5B0F0000000000000000111", "notes/a.md", _NOTE_A, _BODY_A, 0),
            _move_op(
                "01J5B0F0000000000000000112", "notes/a.md", "denied/deep/a.md", _NOTE_A, _BODY_A, 5
            ),
        ],
    )
    by_path = await _as_of(deny_app, "notes/a.md", 2)
    by_id = await _as_of(deny_app, _NOTE_A, 2)
    _refused(by_path, "Sealed body A.")
    _refused(by_id, "Sealed body A.")
    assert "denied/" not in json.dumps(by_path)
    assert "denied/" not in json.dumps(by_id)
    assert journal.calls >= 1


async def test_get_note_as_of_serves_old_state_after_move_back_to_readable_path(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_history(deny_app, _BODY_A)
    _patch_journal_source(
        deny_app,
        monkeypatch,
        [
            _create_op("01J5B0F0000000000000000121", "notes/a.md", _NOTE_A, _BODY_A, 0),
            _move_op(
                "01J5B0F0000000000000000122", "notes/a.md", "denied/a.md", _NOTE_A, _BODY_A, 5
            ),
            _move_op(
                "01J5B0F0000000000000000123", "denied/a.md", "notes/back.md", _NOTE_A, _BODY_A, 9
            ),
        ],
    )
    by_path = await _as_of(deny_app, "notes/a.md", 2)
    by_id = await _as_of(deny_app, _NOTE_A, 2)
    assert "error" not in by_path, json.dumps(by_path)[:400]
    assert "Sealed body A." in by_path["content"]
    assert "error" not in by_id, json.dumps(by_id)[:400]
    assert "Sealed body A." in by_id["content"]


async def test_get_note_as_of_path_reuse_after_move_into_denied_folder(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_history(deny_app, _BODY_A, _BODY_B)
    _patch_journal_source(
        deny_app,
        monkeypatch,
        [
            _create_op("01J5B0F0000000000000000131", "notes/x.md", _NOTE_A, _BODY_A, 0),
            _move_op(
                "01J5B0F0000000000000000132", "notes/x.md", "denied/x.md", _NOTE_A, _BODY_A, 5
            ),
            _create_op("01J5B0F0000000000000000133", "notes/x.md", _NOTE_B, _BODY_B, 10),
        ],
    )
    after_reuse = await _as_of(deny_app, "notes/x.md", 12)
    assert "error" not in after_reuse, json.dumps(after_reuse)[:400]
    assert "Served body B." in after_reuse["content"]
    assert "Sealed body A." not in after_reuse["content"]

    before_move = await _as_of(deny_app, "notes/x.md", 2)
    _refused(before_move, "Sealed body A.")
    assert "Served body B." not in json.dumps(before_move)


@pytest.mark.parametrize(
    "move_has_identity", [True, False], ids=["move_with_id", "move_without_id"]
)
async def test_get_note_as_of_follows_move_of_identityless_records(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    move_has_identity: bool,
) -> None:
    _store_history(deny_app, _BODY_Y)
    anonymous = _history_op(
        "notes/y.md",
        op_id="01J5B0F0000000000000000141",
        stamp=_at(0),
        note_id=_NOTE_C,
        before=None,
        after=_BODY_Y,
        op="create",
    )
    anonymous = replace(anonymous, note_id=None)
    move = _move_op("01J5B0F0000000000000000142", "notes/y.md", "denied/y.md", _NOTE_C, _BODY_Y, 5)
    if not move_has_identity:
        move = replace(move, note_id=None)
    _patch_journal_source(deny_app, monkeypatch, [anonymous, move])

    by_path = await _as_of(deny_app, "notes/y.md", 2)

    _refused(by_path, "Sealed body Y.")


async def test_get_note_as_of_sealed_ulid_matches_unknown_ulid_not_found(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_history(deny_app, _BODY_A)
    _patch_journal_source(
        deny_app,
        monkeypatch,
        [_create_op("01J5B0F0000000000000000151", "denied/a.md", _NOTE_A, _BODY_A, 0)],
    )
    sealed = await _as_of(deny_app, _NOTE_A, 2)
    unknown = await _as_of(deny_app, _NEVER_SEEN, 2)

    assert "error" in sealed
    assert "error" in unknown
    assert sealed["error"]["type"] == unknown["error"]["type"]
    assert sealed["error"]["message"].replace(_NOTE_A, "<id>") == unknown["error"][
        "message"
    ].replace(_NEVER_SEEN, "<id>")
    assert "Sealed body A." not in json.dumps(sealed)


async def test_get_note_as_of_denial_shape_matches_excluded_folder_refusal(
    hist_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_history(hist_app, _BODY_A)
    _patch_journal_source(
        hist_app,
        monkeypatch,
        [
            _create_op("01J5B0F0000000000000000161", "notes/a.md", _NOTE_A, _BODY_A, 0),
            _move_op(
                "01J5B0F0000000000000000162", "notes/a.md", "Private/a.md", _NOTE_A, _BODY_A, 5
            ),
        ],
    )
    for target in ("notes/a.md", _NOTE_A):
        error = _refused(await _as_of(hist_app, target, 2), "Sealed body A.")
        assert error["message"] == f"Access denied for {target!r}"


def _anonymous_create(op_id: str, rel: str, body: bytes, minute: int) -> OperationRecord:
    return replace(_create_op(op_id, rel, _NOTE_C, body, minute), note_id=None)


@pytest.mark.parametrize("ends_denied", [True, False], ids=["ends_denied", "ends_readable"])
async def test_get_note_as_of_follows_two_hop_identityless_move_chain(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    ends_denied: bool,
) -> None:
    _store_history(deny_app, _BODY_Y)
    final = "denied/p.md" if ends_denied else "notes/r.md"
    first = replace(
        _move_op("01J5B0F0000000000000000171", "notes/p.md", "notes/q.md", _NOTE_C, _BODY_Y, 5),
        note_id=None,
    )
    second = replace(
        _move_op("01J5B0F0000000000000000172", "notes/q.md", final, _NOTE_C, _BODY_Y, 9),
        note_id=None,
    )
    journal = _patch_journal_source(
        deny_app,
        monkeypatch,
        [_anonymous_create("01J5B0F0000000000000000170", "notes/p.md", _BODY_Y, 0), first, second],
    )
    result = await _as_of(deny_app, "notes/p.md", 2)
    assert journal.calls == 1
    if ends_denied:
        _refused(result, "Sealed body Y.")
    else:
        assert "error" not in result, json.dumps(result)[:400]
        assert "Sealed body Y." in result["content"]


async def test_get_note_as_of_follows_identityless_record_through_sealed_identity(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_history(deny_app, _BODY_Y)
    _patch_journal_source(
        deny_app,
        monkeypatch,
        [
            _anonymous_create("01J5B0F0000000000000000180", "notes/y.md", _BODY_Y, 0),
            _move_op("01J5B0F0000000000000000181", "notes/y.md", "notes/z.md", _NOTE_C, _BODY_Y, 5),
            _move_op(
                "01J5B0F0000000000000000182", "notes/z.md", "denied/z.md", _NOTE_C, _BODY_Y, 9
            ),
        ],
    )
    _refused(await _as_of(deny_app, "notes/y.md", 2), "Sealed body Y.")


@pytest.mark.parametrize("target", ["notes/a.md", _NOTE_A], ids=["by_path", "by_ulid"])
async def test_get_note_as_of_sealed_note_is_denied_before_its_first_record(
    deny_app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
) -> None:
    _store_history(deny_app, _BODY_A)
    _patch_journal_source(
        deny_app,
        monkeypatch,
        [
            _create_op("01J5B0F0000000000000000191", "notes/a.md", _NOTE_A, _BODY_A, 10),
            _move_op(
                "01J5B0F0000000000000000192", "notes/a.md", "denied/a.md", _NOTE_A, _BODY_A, 15
            ),
        ],
    )
    for minute in (-30, 12, 20):
        result = await _as_of(deny_app, target, minute)
        _refused(result, "Sealed body A.")
        assert "No recorded history" not in json.dumps(result)
