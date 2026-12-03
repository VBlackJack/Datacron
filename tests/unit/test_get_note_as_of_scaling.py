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
"""Work guard: an as_of read must not pay path resolution per journal path.

Counts calls to the realpath helper, never wall-clock time: the cost of
``get_note(as_of=...)`` used to grow with the number of distinct paths in the
whole operation journal instead of with the history of the requested note.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import pytest

from datacron.core import paths as core_paths
from datacron.core.config import Settings
from datacron.core.operation_log import OperationRecord
from datacron.core.paths import sidecar_index_db
from datacron.core.scope import ScopedVaultWriter
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import _append_journal_impl, _create_note_ai_impl, _get_note_impl

_SMALL_JOURNAL_NOTES: Final = 5
_LARGE_JOURNAL_NOTES: Final = 200
_OPERATIONS_PER_UNRELATED_NOTE: Final = 3
_UNRELATED_HASH: Final = "0" * 64
_TARGET_REL: Final = "notes/target.md"
_ULID_PREFIX: Final = "01J7"
_ULID_WIDTH: Final = 26
_UNRELATED_TIME_STEP: Final = timedelta(seconds=1)


def _unrelated_records(count: int, start: datetime) -> list[OperationRecord]:
    records: list[OperationRecord] = []
    for index in range(count):
        note_id = f"{_ULID_PREFIX}{index:0{_ULID_WIDTH - len(_ULID_PREFIX)}d}"
        for step in range(_OPERATIONS_PER_UNRELATED_NOTE):
            stamp = start + _UNRELATED_TIME_STEP * (index * _OPERATIONS_PER_UNRELATED_NOTE + step)
            records.append(
                OperationRecord(
                    operation_id=f"op-{index}-{step}",
                    timestamp=stamp.isoformat(),
                    op="create" if step == 0 else "patch_section",
                    tool="patch_note_section",
                    note_id=note_id,
                    rel_path=f"unrelated/note-{index}.md",
                    before_hash=None if step == 0 else _UNRELATED_HASH,
                    after_hash=_UNRELATED_HASH,
                    actor="tester",
                    parameters={},
                    history_stored=False,
                )
            )
    return records


async def _count_as_of_resolves(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    unrelated_notes: int,
    by_ulid: bool,
) -> int:
    vault = root / f"vault-{unrelated_notes}"
    vault.mkdir(parents=True)
    settings = Settings(
        vault_root=vault,
        read_paths=[vault],
        write_paths=[vault],
        durability="best-effort",
    )
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(vault, settings=settings))
    try:
        app: DatacronApp = build_app(
            settings=settings, vault_root=vault, chunker=MarkdownChunker(), store=store
        )
        created = await _create_note_ai_impl(
            app,
            rel_path=_TARGET_REL,
            title="Target",
            body="# Target\n\n## Log\n\nOne.\n",
            origin="human",
            confidence="high",
            tags=["memory/fact"],
        )
        await _append_journal_impl(
            app,
            rel_path=_TARGET_REL,
            heading="Log",
            entry="Two.",
            expected_hash=created["content_hash"],
            actor="tester",
        )
        writer = app.vault_writer
        assert isinstance(writer, ScopedVaultWriter)
        real_list = writer._delegate.list_operations
        first_stamp = datetime(2000, 1, 1, tzinfo=UTC)

        async def with_unrelated() -> list[OperationRecord]:
            return [*_unrelated_records(unrelated_notes, first_stamp), *await real_list()]

        monkeypatch.setattr(writer._delegate, "list_operations", with_unrelated)

        calls = 0
        original = core_paths._resolve

        def counting_resolve(path: Path) -> Path:
            nonlocal calls
            calls += 1
            return original(path)

        monkeypatch.setattr(core_paths, "_resolve", counting_resolve)
        as_of = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        identifier = created["created"]["id"] if by_ulid else _TARGET_REL
        result = await _get_note_impl(app, id_or_path=identifier, fmt="full", as_of=as_of)
        monkeypatch.setattr(core_paths, "_resolve", original)
        assert "error" not in result
        assert "Two." in result["content"]
        return calls
    finally:
        await store.close()


@pytest.mark.parametrize("by_ulid", [False, True], ids=["by-path", "by-ulid"])
async def test_as_of_realpath_count_does_not_grow_with_journal_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    by_ulid: bool,
) -> None:
    small = await _count_as_of_resolves(
        tmp_path, monkeypatch, unrelated_notes=_SMALL_JOURNAL_NOTES, by_ulid=by_ulid
    )
    large = await _count_as_of_resolves(
        tmp_path, monkeypatch, unrelated_notes=_LARGE_JOURNAL_NOTES, by_ulid=by_ulid
    )

    assert small > 0
    assert large == small
