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
"""Equivalence of the narrowed as_of journal read with the full-journal reference.

``_reference_resolve_historical_note`` is the previous implementation kept as
the oracle: it reads the whole journal and admits every record before picking
the target's. The shipped implementation reads only the candidate records of
the requested note. Both must give the same payload, or the same error type and
message, on any journal.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final
from unittest.mock import patch

import pytest
from hypothesis import HealthCheck, Phase, example, given, settings
from hypothesis import strategies as st

from datacron.core.config import Settings
from datacron.core.frontmatter import serialize
from datacron.core.hashing import sha256_bytes
from datacron.core.models import Note
from datacron.core.operation_log import OperationRecord
from datacron.core.paths import (
    PathConfinementError,
    assert_vault_rel_path,
    normalize_rel_path_key,
)
from datacron.core.scope import (
    AccessMode,
    NoteAdmissionError,
    ScopedVaultWriter,
    SingleTenantVaultScope,
)
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.reconcile import reconcile
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import read as read_tools

pytestmark = pytest.mark.invariants

_EXAMPLES: Final = 40
_SUPPRESS: Final = [HealthCheck.function_scoped_fixture, HealthCheck.too_slow]
# Shrinking re-runs a full app build per attempt; a failing journal is already small.
_PHASES: Final = (Phase.explicit, Phase.reuse, Phase.generate)
_BASE_TIME: Final = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
_MAX_TIME_OFFSET_MINUTES: Final = 25
_MAX_JOURNAL_RECORDS: Final = 10
_DENIED_PREFIX: Final = "denied/"
_EXCLUDED_FOLDER: Final = "Private"

_PATHS: Final = (
    "notes/a.md",
    "Notes/A.md",
    "notes/b.md",
    "denied/x.md",
    "Private/p.md",
    "notes/sub/c.md",
)
_REQUESTS: Final = (*_PATHS, "NOTES/A.md", "/notes/a.md", "notes\\b.md")
_LIVE_CHOICES: Final = (None, "notes/a.md", "notes/b.md")
_NOTE_IDS: Final = tuple(f"01J7000000000000000000000{index}" for index in range(4))
_LIVE_NOTE_ID: Final = _NOTE_IDS[1]
_KINDS: Final = ("create", "patch", "delete", "move", "move_replace_exact")
_SOURCE_CHOICES: Final = (None, "same", "other", *(f"path:{i}" for i in range(len(_PATHS))))
_OTHER_SOURCE: Final = "notes/old-location.md"
_BLOB_COUNT: Final = 3
_VAULT_COUNTER = itertools.count()


def _blob(index: int) -> bytes:
    return (
        f"---\nid: {_NOTE_IDS[0]}\ntitle: Blob {index}\n---\n# Blob {index}\n\nBody {index}.\n"
    ).encode()


_BLOBS: Final = tuple(_blob(index) for index in range(_BLOB_COUNT))


@dataclass(frozen=True)
class _RecordSpec:
    path: int
    note: int | None
    kind: str
    source: str | None
    minute: int
    before: int
    after: int
    stored: bool


_record_specs = st.builds(
    _RecordSpec,
    path=st.integers(0, len(_PATHS) - 1),
    note=st.one_of(st.none(), st.integers(0, len(_NOTE_IDS) - 1)),
    kind=st.sampled_from(_KINDS),
    source=st.sampled_from(_SOURCE_CHOICES),
    minute=st.integers(0, _MAX_TIME_OFFSET_MINUTES),
    before=st.integers(0, _BLOB_COUNT - 1),
    after=st.integers(0, _BLOB_COUNT - 1),
    stored=st.booleans(),
)


def _to_record(spec: _RecordSpec, index: int) -> OperationRecord:
    rel = _PATHS[spec.path]
    parameters: dict[str, str | None] = {}
    if spec.kind in {"move", "move_replace_exact"}:
        if spec.kind == "move_replace_exact":
            parameters["batch_member_kind"] = "move_replace_exact"
        if spec.source == "same":
            parameters["source_rel_path"] = rel
        elif spec.source == "other":
            parameters["source_rel_path"] = _OTHER_SOURCE
        elif spec.source is not None and spec.source.startswith("path:"):
            parameters["source_rel_path"] = _PATHS[int(spec.source.removeprefix("path:"))]
    before = None if spec.kind == "create" else sha256_bytes(_BLOBS[spec.before])
    after = "" if spec.kind == "delete" else sha256_bytes(_BLOBS[spec.after])
    return OperationRecord(
        operation_id=f"01J7OP{index:020d}",
        timestamp=(_BASE_TIME + timedelta(minutes=spec.minute)).isoformat(),
        op=spec.kind,
        tool="apply_organization_manifest" if parameters else "patch_note_section",
        note_id=None if spec.note is None else _NOTE_IDS[spec.note],
        rel_path=rel,
        before_hash=before,
        after_hash=after,
        actor="tester",
        parameters=dict(parameters),
        history_stored=spec.stored,
    )


class _DenyPrefixScope:
    """Restriction scope that refuses every path under one folder."""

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


class _JournalSource:
    def __init__(self, records: Sequence[OperationRecord]) -> None:
        self._records = list(records)

    async def list_operations(self) -> list[OperationRecord]:
        return list(self._records)


def _reference_admitted(app: DatacronApp, rel_path: str) -> bool:
    """Whether the scope serves ``rel_path`` as a note location (written independently).

    The built scope is a conjunction whose own note-location check also answers
    for notes that are gone; a bare protocol scope answers for live notes only.
    """
    if not app.scope.allows_rel_path(rel_path, "read"):
        return False
    admits = getattr(app.scope, "admits_note_path", None)
    if callable(admits):
        return bool(admits(rel_path))
    return app.scope.allows_note_rel_path(rel_path)


def _reference_last_location_denied(
    app: DatacronApp, journal: Sequence[OperationRecord], note_id: str
) -> bool:
    """Whether the LAST record of ``note_id`` in the unfiltered journal is not admitted."""
    last = [rec for rec in journal if rec.note_id == note_id]
    return bool(last) and not _reference_admitted(app, last[-1].rel_path)


def _reference_moved_out_of_scope(
    app: DatacronApp,
    journal: Sequence[OperationRecord],
    op_id: str,
    fold_case: bool,
) -> bool:
    """Whether an identity-less record's content was taken somewhere not admitted by a move."""
    position = next((i for i, rec in enumerate(journal) if rec.operation_id == op_id), None)
    if position is None or journal[position].note_id is not None:
        return False
    key = normalize_rel_path_key(journal[position].rel_path, fold_case=fold_case)
    while True:
        hop = next(
            (
                i
                for i in range(position + 1, len(journal))
                if _moves_from(journal[i], key, fold_case)
            ),
            None,
        )
        if hop is None:
            return False
        move = journal[hop]
        if not _reference_admitted(app, move.rel_path):
            return True
        if move.note_id is not None and _reference_last_location_denied(app, journal, move.note_id):
            return True
        position = hop
        key = normalize_rel_path_key(move.rel_path, fold_case=fold_case)


def _moves_from(rec: OperationRecord, key: str, fold_case: bool) -> bool:
    source = rec.parameters.get("source_rel_path")
    return isinstance(source, str) and normalize_rel_path_key(source, fold_case=fold_case) == key


async def _reference_resolve_historical_note(
    app: DatacronApp,
    id_or_path: str,
    as_of_raw: str,
    fold_case: bool,
    journal: Sequence[OperationRecord],
) -> tuple[Note, dict[str, Any]]:
    """The implementation before the narrowing: whole journal, admit everything.

    The latest-location check is computed here from the unfiltered ``journal``.
    """
    if read_tools._CHUNK_ID_SEPARATOR in id_or_path:
        raise ValueError("as_of cannot be combined with chunk_id lookup")
    is_ulid = bool(read_tools._ULID_PATTERN.match(id_or_path.strip()))
    if not is_ulid:
        assert_vault_rel_path(id_or_path)
    try:
        cutoff = read_tools._parse_as_of(as_of_raw)
    except ValueError as exc:
        raise ValueError(read_tools._AS_OF_FORMAT_MESSAGE) from exc

    admission_error: NoteAdmissionError | None = None
    try:
        live_note: Note | None = await read_tools._resolve_note(app, id_or_path)
    except FileNotFoundError:
        live_note = None
    except NoteAdmissionError as exc:
        live_note = None
        admission_error = exc

    if is_ulid and admission_error is not None:
        raise admission_error

    raw_records = await app.vault_writer.list_operations()
    admitted = await asyncio.to_thread(read_tools._admit_historical_records, app, raw_records)
    try:
        target_id, target_rel = read_tools._resolve_historical_target(
            app, id_or_path, live_note, admitted, is_ulid=is_ulid, fold_case=fold_case
        )
    except FileNotFoundError:
        if admission_error is not None:
            raise admission_error from None
        raise
    if target_id and _reference_last_location_denied(app, journal, target_id):
        raise NoteAdmissionError(f"Access denied for {id_or_path!r}")
    matched = read_tools._collect_matching_operations(
        admitted, target_id, target_rel, is_ulid=is_ulid, fold_case=fold_case
    )
    target_hash, hist_ts, hist_op_id, hist_rel, hist_note_id, pre_history = (
        read_tools._select_historical_record(
            matched,
            cutoff,
            id_or_path=id_or_path,
            as_of_raw=as_of_raw,
            is_ulid=is_ulid,
            fold_case=fold_case,
        )
    )
    if any(
        _reference_last_location_denied(app, journal, note_id)
        for note_id in {target_id, hist_note_id}
        if note_id
    ) or _reference_moved_out_of_scope(app, journal, hist_op_id, fold_case):
        raise NoteAdmissionError(f"Access denied for {id_or_path!r}")
    raw_bytes = await read_tools._load_historical_bytes(
        app, target_hash, hist_rel, live_note, id_or_path=id_or_path
    )
    note = read_tools._build_historical_note(
        raw_bytes, hist_rel, target_hash, hist_note_id or target_id, hist_ts
    )
    if pre_history:
        earliest = read_tools._declared_creation_floor(note.frontmatter.get("created"))
        if earliest is not None and earliest > cutoff:
            raise FileNotFoundError(f"Note {id_or_path!r} did not exist at {as_of_raw!r}")
    extra = {
        "as_of": as_of_raw.strip(),
        "historical": True,
        "historical_timestamp": hist_ts,
        "historical_op_id": hist_op_id,
    }
    return note, extra


async def _outcome(call: Awaitable[tuple[Note, dict[str, Any]]]) -> tuple[Any, ...]:
    try:
        note, extra = await call
    except Exception as exc:
        return ("error", type(exc).__name__, str(exc))
    return ("ok", note.rel_path, note.content_hash, note.id, note.raw_content, extra)


async def _build(tmp_root: Path, live: str | None) -> tuple[DatacronApp, SQLiteFTS5Store]:
    vault = tmp_root / f"vault-{next(_VAULT_COUNTER)}"
    (vault / ".datacron").mkdir(parents=True)
    (vault / ".datacron" / "VAULT.yaml").write_text(
        f"excluded_folders:\n  - {_EXCLUDED_FOLDER}\n", encoding="utf-8"
    )
    history = vault / ".datacron" / "history"
    history.mkdir()
    for blob in _BLOBS:
        (history / sha256_bytes(blob)).write_bytes(blob)
    config = Settings(
        vault_root=vault, read_paths=[vault], write_paths=[vault], durability="best-effort"
    )
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db")
    if live is not None:
        target = vault / live
        target.parent.mkdir(parents=True, exist_ok=True)
        metadata = {
            "id": _LIVE_NOTE_ID,
            "title": "Live",
            "created": "2026-01-01T00:00:00+00:00",
            "updated": "2026-01-01T00:00:00+00:00",
        }
        target.write_text(serialize(metadata, "# Live\n\nLive body.\n"), encoding="utf-8")
    app = build_app(
        settings=config,
        vault_root=vault,
        store=store,
        scope=_DenyPrefixScope(vault, config),
    )
    if live is not None:
        await reconcile(app.store, app.vault_reader, app.chunker, mtime_gate=True)
    return app, store


@settings(
    max_examples=_EXAMPLES,
    deadline=None,
    suppress_health_check=_SUPPRESS,
    phases=_PHASES,
)
@given(
    specs=st.lists(_record_specs, max_size=_MAX_JOURNAL_RECORDS),
    live=st.sampled_from(_LIVE_CHOICES),
    request=st.sampled_from((*_REQUESTS, *_NOTE_IDS)),
    as_of_minute=st.integers(-1, _MAX_TIME_OFFSET_MINUTES + 1),
    fold_case=st.booleans(),
)
@example(
    # A live note whose spelling differs from the request, journal records without an
    # identity: only the live path key can find them.
    specs=[
        _RecordSpec(
            path=0,
            note=None,
            kind="create",
            source=None,
            minute=0,
            before=0,
            after=1,
            stored=True,
        )
    ],
    live="notes/a.md",
    request="NOTES/A.md",
    as_of_minute=5,
    fold_case=False,
)
@example(
    # The note was written at notes/a.md and later has a record in the denied folder:
    # its history must not be served by path or by identity.
    specs=[
        _RecordSpec(
            path=0,
            note=0,
            kind="create",
            source=None,
            minute=0,
            before=0,
            after=1,
            stored=True,
        ),
        _RecordSpec(
            path=3,
            note=0,
            kind="move",
            source="other",
            minute=5,
            before=1,
            after=1,
            stored=True,
        ),
    ],
    live=None,
    request="notes/a.md",
    as_of_minute=2,
    fold_case=False,
)
@example(
    specs=[
        _RecordSpec(
            path=0,
            note=0,
            kind="create",
            source=None,
            minute=0,
            before=0,
            after=1,
            stored=True,
        ),
        _RecordSpec(
            path=3,
            note=0,
            kind="move",
            source="other",
            minute=5,
            before=1,
            after=1,
            stored=True,
        ),
    ],
    live=None,
    request=_NOTE_IDS[0],
    as_of_minute=2,
    fold_case=False,
)
async def test_prop_as_of_narrowed_read_matches_full_journal_reference(
    tmp_path: Path,
    specs: list[_RecordSpec],
    live: str | None,
    request: str,
    as_of_minute: int,
    fold_case: bool,
) -> None:
    """Reading only the requested note's records never changes the outcome."""
    records = [_to_record(spec, index) for index, spec in enumerate(specs)]
    as_of = (_BASE_TIME + timedelta(minutes=as_of_minute)).isoformat()
    app, store = await _build(tmp_path, live)
    try:
        writer = app.vault_writer
        assert isinstance(writer, ScopedVaultWriter)
        source = _JournalSource(records)
        with (
            patch.object(writer._delegate, "list_operations", source.list_operations),
            patch.object(read_tools, "filesystem_folds_case", return_value=fold_case),
        ):
            expected = await _outcome(
                _reference_resolve_historical_note(app, request, as_of, fold_case, source._records)
            )
            actual = await _outcome(read_tools._resolve_historical_note(app, request, as_of))
    finally:
        await store.close()

    assert actual == expected
