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
"""Note listing and retrieval tool implementations."""

from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from pydantic_core import to_jsonable_python

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    CANONICAL_ULID_PATTERN,
    CHUNK_CONTEXT_SEPARATOR,
    DEFAULT_MAX_RESULT_COUNT,
    ESSENTIAL_RECALL_MATCH_LEAD_CHARS,
    LIST_NOTES_MAX_RESULT_COUNT,
    TOKEN_ESTIMATE_CHARS_PER_TOKEN,
)
from datacron.core.durability import single_attempt_reads
from datacron.core.frontmatter import (
    FrontmatterError,
    coerce_string_list,
    extract_tags,
    matches_frontmatter_filter,
    normalize_tag_filter,
    resolve_note_title,
)
from datacron.core.frontmatter import (
    parse as parse_frontmatter,
)
from datacron.core.hashing import (
    FRESHNESS_CONTRACT_ID,
    NOTE_ID_LENGTH,
    derive_note_id,
    sha256_bytes,
)
from datacron.core.markdown_headings import MarkdownHeading, markdown_headings, split_markdown_lines
from datacron.core.markdown_sections import HEADING_SUGGESTION_MAX_CHARS, heading_ancestry
from datacron.core.models import Chunk, ChunkType, Note
from datacron.core.operation_log import OperationLogError, OperationRecord
from datacron.core.paths import (
    PathConfinementError,
    assert_vault_rel_path,
    normalize_rel_path_key,
    read_ulid_mappings,
    sidecar_dir,
)
from datacron.core.scope import (
    MOVE_SOURCE_PARAMETER,
    HistoryCandidates,
    NoteAdmissionError,
    ScopedVaultWriter,
    admits_note_path,
    history_candidates,
)
from datacron.core.vault import ULID_SIDECAR_FILENAME, collect_unreadable_notes
from datacron.indexing.chunker import content_line_offset
from datacron.mcp.sandbox import (
    boundary_context,
    sanitize_payload_strings,
    wrap_vault_content,
)
from datacron.mcp.tool_contract import GetNoteOutput
from datacron.mcp.tools.payloads import (
    _LOGGER,
    _audit,
    _bounded_count,
    _error_response,
    _estimate_tokens,
    _internal_error_response,
    _note_source,
    _redact_retrieval_text,
    _sanitize_retrieval_metadata,
    _validate_frontmatter_filter,
)
from datacron.mcp.tools.retrieval import (
    OPAQUE_CHUNK_PATTERN,
    opaque_chunk_id,
    protect_chunk_metadata,
    protect_note_title,
)
from datacron.mcp.tools.search import (
    _repair_clock,
    _repair_index_on_read,
    collect_skipped_repairs,
    unswept_notes,
)
from datacron.organization.freshness import freshness_payload, utc_today

if TYPE_CHECKING:
    from datacron.mcp.server import DatacronApp

_VALID_FORMATS: Final[frozenset[str]] = frozenset({"full", "map", "chunk", "metadata"})
_METADATA_BUDGET_DIVISOR: Final[int] = 4
_ULID_PATTERN: Final[re.Pattern[str]] = CANONICAL_ULID_PATTERN
_HEADING_HASH_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\s{0,3}(#{1,6})\s+")
_CHUNK_ID_SEPARATOR: Final[str] = "::"
# Every admitted path is needed before the page can be cut, because
# admission is decided in Python after the query. SQLite takes this as
# its maximum row count.
_ALL_NOTE_PATHS: Final[int] = 2**31 - 1
_MAX_HEADING_PATH_DEPTH: Final[int] = 6
# Same separator as the search results' header_path and the map's path, so a trail
# copied from either can be passed back to get_note as one string.
HEADING_PATH_SEPARATOR: Final[str] = CHUNK_CONTEXT_SEPARATOR
_MAX_HEADING_PATH_STRING_CHARS: Final[int] = 1024
HEADING_PATH_CANDIDATE_LIMIT: Final[int] = 5
_HEADING_PATH_FALLBACK_MAX_DEPTH: Final[int] = 2
HEADING_PATH_NOT_FOUND_CODE: Final[str] = "heading_path_not_found"
HEADING_PATH_AMBIGUOUS_CODE: Final[str] = "heading_path_ambiguous"
_HEADING_PATH_NOT_FOUND_MESSAGE: Final[str] = (
    "No heading ancestry of this note equals the requested heading_path"
)
_HEADING_PATH_AMBIGUOUS_MESSAGE: Final[str] = (
    "The requested heading_path is ambiguous: several heading ancestries of this note equal it"
)
_AS_OF_FORMAT_MESSAGE: Final[str] = (
    "as_of must be an ISO 8601 date or timestamp, for example 2026-12-01 or "
    "2026-12-01T09:00:00Z; a time without an offset is read as UTC"
)
# Unknown note IDs remembered between walks; a caller cycling through fresh IDs
# empties the cache rather than growing it.
MISSING_NOTE_ID_CACHE_SIZE: Final[int] = 1024
_AS_OF_DATE_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_H1_TITLE_PATTERN: Final[re.Pattern[str]] = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_OPTIONAL_UNPADDED_GET_NOTE_KEYS: Final[frozenset[str]] = frozenset(
    {"freshness", "as_of", "historical", "historical_timestamp", "historical_op_id"}
)


class HeadingPathError(ValueError):
    """A get_note heading_path that selects no section or several, with candidates.

    ``code`` feeds the shared error payload (stable code and next_action); the
    candidates are attached to the payload by the tool, never put in the message.
    """

    def __init__(
        self,
        code: str,
        message: str,
        candidates: list[dict[str, Any]],
        candidate_count: int,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.candidates = candidates
        self.candidate_count = candidate_count


class StaleChunkError(ValueError):
    """Raised when a chunk belongs to an older byte version of its note."""


def _admitted_note_paths(app: DatacronApp, rel_paths: Sequence[str]) -> list[str]:
    """Keep the indexed paths this scope admits as live notes.

    The sweep that stood here resolved and stat-ed every indexed path, about 340
    microseconds each measured, so a vault of twenty thousand notes spent close to
    seven seconds re-deciding admission for paths the caller never asked for. It
    never had to. The read repair runs immediately before this and walks the whole
    vault, and ``ScopedVaultReader.stat_notes`` returns only the paths that passed
    this exact admission, so the sweep was buying an answer already in hand.

    The published set is a positive cache: membership proves admission at the
    sweep, absence proves nothing, so a path it does not hold is still checked
    here. A note a targeted write indexed after the sweep is therefore still
    counted, an organization batch that moved notes pays a check per moved note,
    and a set some future caller forgets to refresh costs checks rather than
    notes. The set is rebound as a whole, never mutated, so a concurrent sweep can
    only swap one valid cache for another under this thread's read.

    What it gets wrong, for at most ``repair_min_interval_seconds``: a note deleted
    outside Datacron while the sweep is throttled, whose index row falls outside
    the requested page, is still counted in ``total``. The page itself is not
    affected, because every note on it goes through full admission when it is read
    and a stale one falls back to the filesystem listing. That window is the same
    one in which ``search_text`` still returns hits for the deleted note.
    """
    live = app.repair_state.live_note_paths
    if live is None:
        return [rel_path for rel_path in rel_paths if app.scope.allows_note_rel_path(rel_path)]
    return [
        rel_path
        for rel_path in rel_paths
        if rel_path in live or app.scope.allows_note_rel_path(rel_path)
    ]


async def _list_notes_impl(
    app: DatacronApp,
    *,
    folder: str | None,
    tags: list[str] | None,
    limit: int,
    offset: int = 0,
    frontmatter: dict[str, str] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    # A ceiling lowered below the default was lowered on purpose and still holds.
    ceiling = app.settings.max_result_count
    if ceiling >= DEFAULT_MAX_RESULT_COUNT:
        ceiling = max(ceiling, LIST_NOTES_MAX_RESULT_COUNT)
    bounded_limit = _bounded_count(limit, ceiling)
    validation_error = _validate_list_notes_request(offset=offset, frontmatter=frontmatter)
    if validation_error is not None:
        exc, context = validation_error
        return _error_response(
            "list_notes",
            exc,
            started,
            folder=folder,
            frontmatter=frontmatter,
            **context,
        )
    try:
        with collect_skipped_repairs() as stale_index:
            indexed_page = await _list_notes_from_index(
                app,
                folder=folder,
                tags=tags,
                frontmatter=frontmatter,
                limit=bounded_limit,
                offset=offset,
            )
        skipped = 0
        unlisted: list[str] = []
        consumed: list[int] | None = None
        if indexed_page is None:
            with collect_unreadable_notes() as unreadable:
                notes = await app.vault_reader.list_notes(folder=folder)
            # A path this scope does not admit is not even counted.
            unlisted = [path for path in unreadable if app.scope.allows_note_rel_path(path)]
            filtered = [
                note
                for note in _filter_by_tags(notes, tags)
                if matches_frontmatter_filter(note.frontmatter, frontmatter)
            ]
            total = len(filtered)
            start = min(offset, total)
            returned = filtered[start : start + bounded_limit]
        else:
            returned, total, consumed = indexed_page
            start = min(offset, total)
            skipped = consumed[-1] - len(returned)
            # A new note the sweep could not read has no row to be listed from.
            unlisted = [
                path
                for path in unswept_notes(app, folder)
                if await app.store.get_note_id(path) is None
            ]
    except (FileNotFoundError, ValueError, PathConfinementError) as exc:
        return _error_response(
            "list_notes",
            exc,
            started,
            folder=folder,
            tags=tags,
            frontmatter=frontmatter,
        )
    except Exception:
        # Defensive: per brief, any unexpected tool failure must log a
        # traceback and return an error rather than crashing the server.
        return _internal_error_response(
            "list_notes", started, folder=folder, tags=tags, frontmatter=frontmatter
        )

    end = min(start + len(returned) + skipped, total)
    next_offset = end if end < total else None
    payload = {
        "notes": [_note_summary(app, note) for note in returned],
        "total": total,
        "returned": len(returned),
        "offset": start,
        "next_offset": next_offset,
        "truncated": start > 0 or next_offset is not None,
        "limit_applied": bounded_limit,
    }
    if skipped or unlisted:
        payload["skipped_unreadable_notes"] = skipped + len(unlisted)
    if stale_index:
        payload["index_repair_skipped"] = True
    try:
        payload = _fit_list_page(app, payload, "notes", consumed=consumed)
    except ValueError as exc:
        return _error_response("list_notes", exc, started)
    _audit(
        "list_notes",
        started,
        folder=folder,
        tags=tags,
        frontmatter=frontmatter,
        limit=limit,
        offset=offset,
        bounded_limit=bounded_limit,
        total=total,
        returned=payload["returned"],
    )
    return payload


list_notes_impl = _list_notes_impl


async def _list_notes_from_index(
    app: DatacronApp,
    *,
    folder: str | None,
    tags: list[str] | None,
    frontmatter: dict[str, str] | None,
    limit: int,
    offset: int,
) -> tuple[list[Note], int, list[int]] | None:
    """Return an index-selected note page, or ``None`` for filesystem fallback."""
    app.scope.authorize_rel_path(folder or "", "read")
    cleaned_folder = (folder or "").strip().replace("\\", "/").strip("/")
    normalized_folder = cleaned_folder or None
    try:
        repair = await _repair_index_on_read(app)
        # One call, not two. The first asked for a single row purely to learn
        # the total and the second then asked for that many, so every listing
        # ran the selection twice - and on an index predating the frontmatter
        # pair table, where the filter is applied in Python, that means parsing
        # the frontmatter of every note in the vault twice.
        rel_paths, _indexed_total = await app.store.list_note_paths(
            folder=normalized_folder,
            tags=tags or [],
            frontmatter=frontmatter,
            limit=_ALL_NOTE_PATHS,
            offset=0,
        )
    except RuntimeError:
        return None

    indexed_after = (
        repair["indexed_notes_before"] + repair["reindexed_notes"] - repair["deleted_notes"]
    )
    if repair["checked_notes"] and indexed_after <= 0:
        return None
    admitted_paths = await asyncio.to_thread(_admitted_note_paths, app, rel_paths)
    total = len(admitted_paths)
    start = min(offset, total)
    page_paths = admitted_paths[start : start + limit]

    notes: list[Note] = []
    consumed = [0]
    for position, rel_path in enumerate(page_paths, start=1):
        try:
            notes.append(await _read_note_by_rel_path(app, rel_path))
        except (FileNotFoundError, NoteAdmissionError, UnicodeDecodeError):
            # A note re-saved in a legacy encoding between the repair and this read
            # must not fail the whole listing; the walk below skips it.
            return None
        except PathConfinementError:
            raise
        except OSError as exc:
            _LOGGER.warning("list_notes: skipping unreadable note %s: %s", rel_path, exc)
            continue
        consumed.append(position)
    # The last entry covers the whole page, skipped notes included.
    consumed[-1] = len(page_paths)
    return notes, total, consumed


_BATCH_MEMBER_KIND_KEY: Final = "batch_member_kind"
_MOVE_MEMBER_KIND: Final = "move_replace_exact"


def _parse_as_of(raw: str) -> datetime:
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("as_of must not be empty")
    if _AS_OF_DATE_PATTERN.fullmatch(cleaned):
        day = date.fromisoformat(cleaned)
        return datetime(day.year, day.month, day.day, 23, 59, 59, 999999, tzinfo=UTC)
    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_note_dt(value: object, fallback_iso: str) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    fallback = datetime.fromisoformat(fallback_iso)
    return fallback if fallback.tzinfo is not None else fallback.replace(tzinfo=UTC)


# A date-only ``created`` carries no timezone: the note may have been written
# on that calendar day anywhere, so the earliest instant it can have existed is
# the start of that day in the furthest-ahead timezone (UTC+14).
_DATE_ONLY_EARLIEST_UTC_OFFSET = timedelta(hours=14)


def _declared_creation_floor(declared: object) -> datetime | None:
    """Earliest instant a frontmatter ``created`` value allows, or None when unusable."""
    if isinstance(declared, datetime):
        return declared if declared.tzinfo is not None else declared.replace(tzinfo=UTC)
    day: date | None = None
    if isinstance(declared, date):
        day = declared
    elif isinstance(declared, str) and declared.strip():
        text = declared.strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if (
            len(text) == len("YYYY-MM-DD")
            and parsed.hour == parsed.minute == parsed.second == parsed.microsecond == 0
        ):
            day = parsed.date()
        else:
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    if day is None:
        return None
    return datetime(day.year, day.month, day.day, tzinfo=UTC) - _DATE_ONLY_EARLIEST_UTC_OFFSET


def _before_state_at_record_path(rec: OperationRecord, *, fold_case: bool) -> bool:
    """Whether ``rec.before_hash`` is content that sat at ``rec.rel_path``.

    A create has no before state. An organization move records the bytes of its
    source (or the replaced bytes) against the destination path, so its before
    state never existed at that path.
    """
    if rec.before_hash is None:
        return False
    if rec.parameters.get(_BATCH_MEMBER_KIND_KEY) == _MOVE_MEMBER_KIND:
        return False
    source = rec.parameters.get(MOVE_SOURCE_PARAMETER)
    if isinstance(source, str) and source:
        return normalize_rel_path_key(source, fold_case=fold_case) == normalize_rel_path_key(
            rec.rel_path, fold_case=fold_case
        )
    return True


def _select_historical_record(
    matched: list[tuple[datetime, OperationRecord]],
    cutoff: datetime,
    *,
    id_or_path: str,
    as_of_raw: str,
    is_ulid: bool,
    fold_case: bool,
) -> tuple[str, str, str, str, str | None, bool]:
    before = [(ts, rec) for ts, rec in matched if ts <= cutoff]
    if before:
        _ts, rec = before[-1]
        if not rec.after_hash:
            raise FileNotFoundError(f"Note {id_or_path!r} had no content at {as_of_raw!r}")
        return rec.after_hash, rec.timestamp, rec.operation_id, rec.rel_path, rec.note_id, False
    if matched:
        _ts, earliest = matched[0]
        # By identity a move keeps the note's content; by path only a before state
        # that sat at the requested path proves the note existed there.
        if earliest.before_hash is not None and (
            is_ulid or _before_state_at_record_path(earliest, fold_case=fold_case)
        ):
            return (
                earliest.before_hash,
                earliest.timestamp,
                earliest.operation_id,
                earliest.rel_path,
                earliest.note_id,
                True,
            )
    raise FileNotFoundError(f"No recorded history for {id_or_path!r} at or before {as_of_raw!r}")


def _resolve_historical_target(
    app: DatacronApp,
    id_or_path: str,
    live_note: Note | None,
    admitted: Sequence[OperationRecord],
    *,
    is_ulid: bool,
    fold_case: bool,
) -> tuple[str | None, str]:
    target_id = live_note.id if live_note is not None else None
    target_rel = live_note.rel_path if live_note is not None else None
    if is_ulid:
        target_id = id_or_path.strip()
        if target_rel is None:
            for rec in reversed(admitted):
                if rec.note_id == target_id:
                    target_rel = rec.rel_path
                    break
    elif target_rel is None:
        key = normalize_rel_path_key(id_or_path, fold_case=fold_case)
        if not app.scope.allows_rel_path(key, "read") or not admits_note_path(app.scope, key):
            raise NoteAdmissionError(f"Access denied for {id_or_path!r}")
        for rec in reversed(admitted):
            if normalize_rel_path_key(rec.rel_path, fold_case=fold_case) == key:
                target_id = rec.note_id
                target_rel = rec.rel_path
                break
    if target_rel is None:
        raise FileNotFoundError(f"No note or history found for {id_or_path!r}")
    if not app.scope.allows_rel_path(target_rel, "read") or not admits_note_path(
        app.scope, target_rel
    ):
        raise NoteAdmissionError(f"Access denied for {id_or_path!r}")
    return target_id, target_rel


def _admit_historical_records(
    app: DatacronApp,
    raw_records: Sequence[OperationRecord],
) -> list[OperationRecord]:
    admission_cache: dict[str, bool] = {}
    admitted: list[OperationRecord] = []
    for rec in raw_records:
        allowed = admission_cache.get(rec.rel_path)
        if allowed is None:
            allowed = app.scope.allows_rel_path(rec.rel_path, "read") and admits_note_path(
                app.scope, rec.rel_path
            )
            admission_cache[rec.rel_path] = allowed
        if allowed:
            admitted.append(rec)
    return admitted


def _collect_matching_operations(
    admitted: Sequence[OperationRecord],
    target_id: str | None,
    target_rel: str,
    *,
    is_ulid: bool,
    fold_case: bool,
) -> list[tuple[datetime, OperationRecord]]:
    target_key = normalize_rel_path_key(target_rel, fold_case=fold_case)
    matched: list[tuple[datetime, OperationRecord]] = []
    for rec in admitted:
        if is_ulid:
            if target_id is None or rec.note_id != target_id:
                continue
        elif normalize_rel_path_key(rec.rel_path, fold_case=fold_case) != target_key:
            continue
        stamp = datetime.fromisoformat(rec.timestamp)
        stamp = stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)
        matched.append((stamp.astimezone(UTC), rec))
    matched.sort(key=lambda item: item[0])
    return matched


async def _load_historical_bytes(
    app: DatacronApp,
    target_hash: str,
    target_rel: str,
    live_note: Note | None,
    *,
    id_or_path: str,
) -> bytes:
    raw_bytes = await app.vault_writer.read_history_bytes(target_hash)
    if raw_bytes is not None:
        return raw_bytes
    if live_note is not None and live_note.content_hash == target_hash:
        return live_note.raw_content.encode("utf-8")
    try:
        live_path = app.scope.authorize_note_rel_path(target_rel)
        current_bytes = await asyncio.to_thread(live_path.read_bytes)
    except (OSError, NoteAdmissionError, PathConfinementError):
        current_bytes = None
    if current_bytes is not None and sha256_bytes(current_bytes) == target_hash:
        return current_bytes
    raise ValueError(
        f"Historical snapshot {target_hash[:12]} for {id_or_path!r} is no longer retained"
    )


def _build_historical_note(
    raw_bytes: bytes,
    target_rel: str,
    target_hash: str,
    target_id: str | None,
    hist_ts: str,
) -> Note:
    text = raw_bytes.decode("utf-8")
    parse_source = text[1:] if text.startswith("\ufeff") else text
    try:
        metadata, body = parse_frontmatter(parse_source)
    except FrontmatterError:
        metadata = {}
        body = parse_source
    meta_id = metadata.get("id")
    if isinstance(meta_id, str) and len(meta_id) == NOTE_ID_LENGTH:
        note_id = meta_id
    elif target_id is not None and len(target_id) == NOTE_ID_LENGTH:
        note_id = target_id
    else:
        note_id = derive_note_id(target_rel)
    return Note(
        id=note_id,
        path=Path(target_rel),
        rel_path=target_rel,
        title=resolve_note_title(metadata, body, Path(target_rel), h1_pattern=_H1_TITLE_PATTERN),
        frontmatter=metadata,
        content=body,
        raw_content=text,
        created=_parse_note_dt(metadata.get("created"), hist_ts),
        updated=_parse_note_dt(metadata.get("updated"), hist_ts),
        content_hash=target_hash,
        tags=extract_tags(metadata, body),
        aliases=coerce_string_list(metadata.get("aliases")),
    )


async def _list_historical_candidates(
    app: DatacronApp,
    id_or_path: str,
    live_note: Note | None,
    *,
    is_ulid: bool,
    fold_case: bool,
) -> HistoryCandidates:
    """List the journal records an as_of lookup can need, in journal order.

    Every helper after this one re-applies its own note-id or path-key filter,
    so a superset of the target's records gives the same outcome as the whole
    journal while the scope layer decides readability only for that superset.
    The journal is read exactly once: the result also names the identities whose
    last location this scope does not admit (see ``history_candidates``). An
    injected writer that is not scope-mediated is read in full.
    """
    if is_ulid:
        rel_path_key = None
        note_ids = frozenset({id_or_path.strip()})
    elif live_note is not None:
        rel_path_key = normalize_rel_path_key(live_note.rel_path, fold_case=fold_case)
        note_ids = frozenset({live_note.id})
    else:
        rel_path_key = normalize_rel_path_key(id_or_path, fold_case=fold_case)
        note_ids = frozenset()
    writer = app.vault_writer
    if isinstance(writer, ScopedVaultWriter):
        return await writer.history_candidates_for(
            rel_path_key=rel_path_key, fold_case=fold_case, note_ids=note_ids
        )
    return await asyncio.to_thread(
        history_candidates,
        await writer.list_operations(),
        app.scope,
        rel_path_key=rel_path_key,
        fold_case=fold_case,
        note_ids=note_ids,
        readable=lambda _rel_path: True,
    )


async def _resolve_historical_note(
    app: DatacronApp,
    id_or_path: str,
    as_of_raw: str,
) -> tuple[Note, dict[str, Any]]:
    if _CHUNK_ID_SEPARATOR in id_or_path:
        raise ValueError("as_of cannot be combined with chunk_id lookup")
    is_ulid = bool(_ULID_PATTERN.match(id_or_path.strip()))
    if not is_ulid:
        assert_vault_rel_path(id_or_path)
    try:
        cutoff = _parse_as_of(as_of_raw)
    except ValueError as exc:
        raise ValueError(_AS_OF_FORMAT_MESSAGE) from exc
    fold_case = filesystem_folds_case(app.vault_root)

    admission_error: NoteAdmissionError | None = None
    try:
        live_note: Note | None = await _resolve_note(app, id_or_path)
    except FileNotFoundError:
        live_note = None
    except NoteAdmissionError as exc:
        live_note = None
        admission_error = exc

    if is_ulid and admission_error is not None:
        raise admission_error

    candidates = await _list_historical_candidates(
        app,
        id_or_path,
        live_note,
        is_ulid=is_ulid,
        fold_case=fold_case,
    )
    admitted = await asyncio.to_thread(_admit_historical_records, app, candidates.records)
    try:
        target_id, target_rel = _resolve_historical_target(
            app, id_or_path, live_note, admitted, is_ulid=is_ulid, fold_case=fold_case
        )
    except FileNotFoundError:
        if admission_error is not None:
            raise admission_error from None
        raise
    # A sealed identity is refused whatever the cutoff, so the answer does not
    # reveal when the note was first recorded.
    if target_id is not None and target_id in candidates.sealed_ids:
        raise NoteAdmissionError(f"Access denied for {id_or_path!r}")
    matched = _collect_matching_operations(
        admitted, target_id, target_rel, is_ulid=is_ulid, fold_case=fold_case
    )
    target_hash, hist_ts, hist_op_id, hist_rel, hist_note_id, pre_history = (
        _select_historical_record(
            matched,
            cutoff,
            id_or_path=id_or_path,
            as_of_raw=as_of_raw,
            is_ulid=is_ulid,
            fold_case=fold_case,
        )
    )
    # A note that moved somewhere this scope does not admit leaves a record only
    # at its destination, which the readable view drops: the sealed sets say so
    # by identifier. Same text as every other denial, never the destination.
    selected_ids = {i for i in (target_id, hist_note_id) if i}
    if selected_ids & candidates.sealed_ids or hist_op_id in candidates.sealed_op_ids:
        raise NoteAdmissionError(f"Access denied for {id_or_path!r}")
    raw_bytes = await _load_historical_bytes(
        app, target_hash, hist_rel, live_note, id_or_path=id_or_path
    )
    note = _build_historical_note(
        raw_bytes, hist_rel, target_hash, hist_note_id or target_id, hist_ts
    )
    if pre_history:
        earliest = _declared_creation_floor(note.frontmatter.get("created"))
        if earliest is not None and earliest > cutoff:
            raise FileNotFoundError(f"Note {id_or_path!r} did not exist at {as_of_raw!r}")
    extra = {
        "as_of": as_of_raw.strip(),
        "historical": True,
        "historical_timestamp": hist_ts,
        "historical_op_id": hist_op_id,
    }
    return note, extra


@dataclass(frozen=True, slots=True)
class ExcerptFocus:
    """Where a search matched a note, so its excerpt can be cut around the match.

    The lines are those of the matched chunk, counted in the whole file. ``terms``
    are the words to look for inside them.
    """

    line_start: int
    line_end: int
    terms: tuple[str, ...]


def fold_in_place(text: str) -> str:
    """Drop case and accents one character at a time, so offsets stay valid."""
    return "".join(
        unicodedata.normalize("NFKD", character)[:1].casefold()[:1] or character
        for character in text
    )


def _excerpt_offset(content: str, first: int, last: int, focus: ExcerptFocus, limit: int) -> int:
    """Return the page offset that shows the match found in ``content[first:last]``.

    Zero when the first page already holds it. Otherwise the page starts a little
    before the line that carries the most of the terms, or before the chunk when
    none of them is spelled out in it.
    """
    lines = split_markdown_lines(content)
    first = max(first, 0)
    position = sum(len(line) for line in lines[:first])
    match, best = position, 0
    terms = {fold_in_place(term) for term in focus.terms}
    for line in lines[first:last]:
        folded = fold_in_place(line)
        found = [term for term in terms if term in folded]
        score = sum(len(term) for term in found)
        if score > best:
            match, best = position + min(folded.find(term) for term in found), score
        position += len(line)
    if match + ESSENTIAL_RECALL_MATCH_LEAD_CHARS <= limit:
        return 0
    start = match - ESSENTIAL_RECALL_MATCH_LEAD_CHARS
    line_start = content.rfind("\n", 0, start) + 1
    return line_start if match - line_start < limit // 2 else max(start, 0)


def _build_focused_payload(
    app: DatacronApp,
    note: Note,
    focus: ExcerptFocus,
    *,
    limit: int,
    freshness: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Page the section that holds the matched chunk, at the match.

    The section is found by the chunk's line, not by its heading trail: the trail
    is a joined string that a heading containing the separator splits wrongly, and
    that a repeated heading leaves ambiguous.
    """
    lines = split_markdown_lines(note.content)
    offset = content_line_offset(note)
    first = min(max(focus.line_start - offset - 1, 0), max(len(lines) - 1, 0))
    last = max(focus.line_end - offset, first + 1)
    headings = markdown_headings(lines)
    enclosing = [index for index, item in enumerate(headings) if item.start <= first]
    if not enclosing:
        return _build_full_payload(
            app,
            note,
            offset=0,
            limit=limit,
            freshness=freshness,
            focus=(focus, first, last),
        )
    ancestries = heading_ancestry(headings)
    index = enclosing[-1]
    trail = [ancestor.text for ancestor in ancestries[index]]
    occurrence = sum(
        [ancestor.text for ancestor in ancestors] == trail for ancestors in ancestries[: index + 1]
    )
    start = headings[index].start
    return _build_section_payload(
        app,
        note,
        trail,
        occurrence,
        offset=0,
        limit=limit,
        freshness=freshness,
        focus=(focus, first - start, last - start),
    )


async def _get_note_impl(
    app: DatacronApp,
    *,
    id_or_path: str,
    fmt: str,
    offset: int = 0,
    limit: int | None = None,
    heading_path: list[str] | str | None = None,
    heading_occurrence: int | None = None,
    with_freshness: bool = True,
    as_of: str | None = None,
    focus: ExcerptFocus | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    validation_error = _validate_get_note_request(fmt=fmt, offset=offset, limit=limit)
    if validation_error is None:
        section_error = _validate_section_request(id_or_path, fmt, heading_path, heading_occurrence)
        if section_error is not None:
            validation_error = (section_error, {})
    if validation_error is None and as_of is not None and fmt == "chunk":
        validation_error = (ValueError("as_of cannot be combined with format='chunk'"), {})
    if validation_error is not None:
        exc, fields = validation_error
        return _error_response(
            "get_note",
            exc,
            started,
            id_or_path=id_or_path,
            fmt=fmt,
            **fields,
        )

    historical_fields: dict[str, Any] | None = None
    try:
        if as_of is not None:
            note, historical_fields = await _resolve_historical_note(app, id_or_path, as_of)
        else:
            chunk_payload = await _resolve_chunk_payload(app, id_or_path)
            if chunk_payload is not None:
                _require_response_budget(app, chunk_payload)
                _audit(
                    "get_note",
                    started,
                    id_or_path=id_or_path,
                    fmt="chunk",
                    note_id=chunk_payload["note_id"],
                    note_rel_path=chunk_payload["rel_path"],
                    chunk_id=chunk_payload["chunk_id"],
                    truncated=False,
                )
                return chunk_payload

            if fmt == "chunk":
                raise ValueError("format='chunk' requires an indexed chunk_id")

            resolved = await _resolve_note(app, id_or_path)
            if resolved is None:
                raise FileNotFoundError(f"No note found for {id_or_path!r}")
            note = resolved
    except (
        NoteAdmissionError,
        FileNotFoundError,
        ValueError,
        PathConfinementError,
        OperationLogError,
    ) as exc:
        return _error_response("get_note", exc, started, id_or_path=id_or_path, fmt=fmt)
    except Exception:
        return _internal_error_response("get_note", started, id_or_path=id_or_path, fmt=fmt)

    try:
        # One verdict per read, computed before any builder fits the page to the budget.
        freshness = _note_freshness(app, note) if with_freshness else None
        payload = (
            _build_focused_payload(
                app,
                note,
                focus,
                limit=limit or app.settings.get_note_max_tokens * TOKEN_ESTIMATE_CHARS_PER_TOKEN,
                freshness=freshness,
            )
            if focus is not None
            else _build_section_payload(
                app,
                note,
                heading_path,
                heading_occurrence,
                offset=offset,
                limit=limit,
                freshness=freshness,
                extra=historical_fields,
            )
            if heading_path is not None
            else _build_map_payload(
                app, note, offset=offset, limit=limit, freshness=freshness, extra=historical_fields
            )
            if fmt == "map"
            else _build_metadata_payload(
                app, note, offset=offset, limit=limit, freshness=freshness, extra=historical_fields
            )
            if fmt == "metadata"
            else _build_full_payload(
                app, note, offset=offset, limit=limit, freshness=freshness, extra=historical_fields
            )
        )
    except ValueError as exc:
        return _section_error_response(exc, started, id_or_path=id_or_path, fmt=fmt)

    _audit(
        "get_note",
        started,
        id_or_path=id_or_path,
        fmt=fmt,
        offset=offset,
        limit=limit,
        note_id=note.id,
        note_rel_path=note.rel_path,
        truncated=bool(payload.get("truncated", False)),
        as_of=as_of.strip() if as_of is not None else None,
        historical=historical_fields is not None,
    )
    return payload


def _note_freshness(app: DatacronApp, note: Note) -> dict[str, Any] | None:
    """The review verdict ``get_note`` attaches, or ``None`` in a vault without windows."""
    return freshness_payload(
        note.tags,
        note.frontmatter,
        app.organization,
        today=utc_today(),
        rel_path=note.rel_path,
        fold_case=filesystem_folds_case(app.vault_root),
    )


def _section_error_response(
    exc: ValueError, started: float, *, id_or_path: str, fmt: str
) -> dict[str, Any]:
    """The get_note error payload, with heading candidates when the path was refused."""
    payload = _error_response("get_note", exc, started, id_or_path=id_or_path, fmt=fmt)
    if isinstance(exc, HeadingPathError):
        payload["error"]["candidates"] = exc.candidates
        payload["error"]["candidate_count"] = exc.candidate_count
    return payload


def _heading_path_shape_error(heading_path: list[str] | str) -> ValueError | None:
    if isinstance(heading_path, str):
        if heading_path.strip() and len(heading_path.strip()) <= _MAX_HEADING_PATH_STRING_CHARS:
            return None
        return ValueError(
            "heading_path as a string must be a nonempty heading trail of at most "
            f"{_MAX_HEADING_PATH_STRING_CHARS} characters"
        )
    if (
        not isinstance(heading_path, list)
        or not heading_path
        or len(heading_path) > _MAX_HEADING_PATH_DEPTH
        or any(not isinstance(part, str) or not part.strip() for part in heading_path)
    ):
        return ValueError("heading_path must contain 1 to 6 nonempty heading strings")
    return None


def _validate_section_request(
    id_or_path: str,
    fmt: str,
    heading_path: list[str] | str | None,
    heading_occurrence: int | None,
) -> ValueError | None:
    if heading_path is None:
        if heading_occurrence is not None:
            return ValueError("heading_occurrence requires heading_path")
        return None
    if fmt != "full" or _CHUNK_ID_SEPARATOR in id_or_path:
        return ValueError("heading_path requires a note input with format='full'")
    shape_error = _heading_path_shape_error(heading_path)
    if shape_error is not None:
        return shape_error
    if heading_occurrence is not None and (
        type(heading_occurrence) is not int or heading_occurrence < 1
    ):
        return ValueError("heading_occurrence must be a positive 1-based integer")
    return None


def _heading_path_candidates(
    app: DatacronApp,
    note: Note,
    ancestries: list[list[MarkdownHeading]],
    selected: list[tuple[int, int]],
) -> list[dict[str, Any]]:
    """Render ``(ancestry index, occurrence)`` pairs like ``section.heading_path``."""
    line_offset = content_line_offset(note)
    redacting = app.secret_redactor.retrieval_enabled(app.settings)
    rendered: list[dict[str, Any]] = []
    for index, occurrence in selected:
        texts: list[str] = []
        ready = True
        for ancestor in ancestries[index]:
            text = ancestor.text
            if redacting:
                text = app.secret_redactor.redact_fragment(
                    text,
                    note.raw_content,
                    line_offset + ancestor.start + 1,
                    line_offset + ancestor.end,
                )
            safe = _sanitize_retrieval_metadata(app, text)[:HEADING_SUGGESTION_MAX_CHARS]
            ready = ready and safe == ancestor.text
            texts.append(safe)
        rendered.append(
            {"heading_path": texts, "heading_occurrence": occurrence, "selection_ready": ready}
        )
    return rendered


def _number_per_ancestry(
    ancestries: list[list[MarkdownHeading]], indexes: Sequence[int]
) -> list[tuple[int, int]]:
    """Pair each heading index with its 1-based occurrence among identical list-form paths."""
    seen: dict[tuple[str, ...], int] = {}
    numbered: list[tuple[int, int]] = []
    for index in indexes:
        key = tuple(ancestor.text for ancestor in ancestries[index])
        seen[key] = seen.get(key, 0) + 1
        numbered.append((index, seen[key]))
    return numbered


def _heading_path_not_found(
    app: DatacronApp,
    note: Note,
    ancestries: list[list[MarkdownHeading]],
    heading_path: list[str] | str,
) -> HeadingPathError:
    wanted = (
        (
            heading_path[-1]
            if isinstance(heading_path, list)
            else heading_path.rsplit(HEADING_PATH_SEPARATOR, 1)[-1]
        )
        .strip()
        .casefold()
    )
    numbered = _number_per_ancestry(ancestries, range(len(ancestries)))
    chosen = [
        pair for pair in numbered if ancestries[pair[0]][-1].text.strip().casefold() == wanted
    ]
    if not chosen:
        chosen = [
            pair
            for pair in numbered
            if len(ancestries[pair[0]]) <= _HEADING_PATH_FALLBACK_MAX_DEPTH
        ]
    return HeadingPathError(
        HEADING_PATH_NOT_FOUND_CODE,
        _HEADING_PATH_NOT_FOUND_MESSAGE,
        _heading_path_candidates(app, note, ancestries, chosen[:HEADING_PATH_CANDIDATE_LIMIT]),
        len(chosen),
    )


def _build_section_payload(
    app: DatacronApp,
    note: Note,
    heading_path: list[str] | str,
    heading_occurrence: int | None,
    *,
    offset: int,
    limit: int | None,
    freshness: dict[str, Any] | None = None,
    extra: Mapping[str, Any] | None = None,
    focus: tuple[ExcerptFocus, int, int] | None = None,
) -> dict[str, Any]:
    lines = split_markdown_lines(note.content)
    headings = markdown_headings(lines)
    ancestries = heading_ancestry(headings)
    # A string is compared to the joined trail, never split, so a heading that itself
    # contains the separator still matches.
    wanted_text = heading_path.strip() if isinstance(heading_path, str) else None
    matches: list[tuple[int, list[MarkdownHeading]]] = [
        (index, ancestors)
        for index, ancestors in enumerate(ancestries)
        if (
            HEADING_PATH_SEPARATOR.join(ancestor.text for ancestor in ancestors) == wanted_text
            if wanted_text is not None
            else [ancestor.text for ancestor in ancestors] == heading_path
        )
    ]
    if not matches:
        raise _heading_path_not_found(app, note, ancestries, heading_path)
    if len(matches) > 1 and heading_occurrence is None:
        raise HeadingPathError(
            HEADING_PATH_AMBIGUOUS_CODE,
            _HEADING_PATH_AMBIGUOUS_MESSAGE,
            _heading_path_candidates(
                app,
                note,
                ancestries,
                _number_per_ancestry(ancestries, [index for index, _ in matches])[
                    :HEADING_PATH_CANDIDATE_LIMIT
                ],
            ),
            len(matches),
        )
    occurrence = heading_occurrence if heading_occurrence is not None else 1
    if occurrence > len(matches):
        raise ValueError("heading_occurrence exceeds the number of matching headings")
    selected_index, selected_ancestors = matches[occurrence - 1]
    selected = headings[selected_index]
    end = next(
        (item.start for item in headings[selected_index + 1 :] if item.level <= selected.level),
        len(lines),
    )
    content = "".join(lines[selected.start : end])
    line_offset = content_line_offset(note)
    line_start, line_end = line_offset + selected.start + 1, line_offset + end
    returned_path = [ancestor.text for ancestor in selected_ancestors]
    if app.secret_redactor.retrieval_enabled(app.settings):
        redactor = app.secret_redactor.fragment_redactor(note.raw_content)
        content = redactor.redact(content, line_start, line_end)
        returned_path = [
            redactor.redact(
                ancestor.text,
                line_offset + ancestor.start + 1,
                line_offset + ancestor.end,
            )
            for ancestor in selected_ancestors
        ]
    section = {
        "heading_path": [_sanitize_retrieval_metadata(app, part) for part in returned_path],
        "heading_occurrence": occurrence,
        "matching_headings": len(matches),
        "line_start": line_start,
        "line_end": line_end,
    }
    return _build_full_payload(
        app,
        note,
        offset=offset,
        limit=limit,
        retrieval_content=content,
        section=section,
        freshness=freshness,
        extra=extra,
        focus=focus,
    )


def _validate_get_note_request(
    *,
    fmt: str,
    offset: int,
    limit: int | None,
) -> tuple[BaseException, dict[str, int | None]] | None:
    if fmt not in _VALID_FORMATS:
        return ValueError(f"format must be one of {sorted(_VALID_FORMATS)}"), {}
    if offset < 0:
        return ValueError("offset must be >= 0"), {"offset": offset}
    if limit is not None and limit <= 0:
        return ValueError("limit must be > 0"), {"limit": limit}
    return None


def _validate_list_notes_request(
    *,
    offset: int,
    frontmatter: dict[str, str] | None,
) -> tuple[BaseException, dict[str, object]] | None:
    if offset < 0:
        return ValueError("offset must be >= 0"), {"offset": offset}
    return _validate_frontmatter_filter(frontmatter)


def _filter_by_tags(notes: list[Note], tags: list[str] | None) -> list[Note]:
    if not tags:
        return notes
    required = set(normalize_tag_filter(tags))
    if not required:
        return notes
    return [note for note in notes if required.issubset(set(note.tags))]


def _note_provenance(app: DatacronApp, rel_path: str) -> dict[str, Any]:
    return {
        **_note_source(app, rel_path),
        "writable": bool(
            app.write_policy.writes_allowed and app.scope.allows_rel_path(rel_path, "write")
        ),
    }


def _note_summary(app: DatacronApp, note: Note) -> dict[str, Any]:
    return {
        "id": note.id,
        "rel_path": _redact_retrieval_text(app, note.rel_path),
        **_sanitized_note_metadata(app, note),
        "created": note.created.isoformat(),
        "updated": note.updated.isoformat(),
        **_note_provenance(app, note.rel_path),
    }


def _sanitized_note_metadata(app: DatacronApp, note: Note) -> dict[str, Any]:
    sanitized = _retrieval_note_metadata(app, note)
    if _serialized_chars(sanitized) <= (
        app.settings.max_read_response_chars // _METADATA_BUDGET_DIVISOR
    ):
        return sanitized
    return {
        "title": "",
        "tags": [],
        "aliases": [],
        "frontmatter": {},
        "metadata_truncated": True,
    }


def _retrieval_note_metadata(app: DatacronApp, note: Note) -> dict[str, Any]:
    metadata = {
        "title": protect_note_title(app, note),
        "tags": list(note.tags),
        "aliases": list(note.aliases),
        "frontmatter": dict(note.frontmatter),
    }
    if app.secret_redactor.retrieval_enabled(app.settings):
        metadata = app.secret_redactor.redact_value(metadata)
        if metadata["frontmatter"].get("title") == note.title:
            metadata["frontmatter"]["title"] = metadata["title"]
    return sanitize_payload_strings(metadata)


_PADDED_GET_NOTE_KEYS = tuple(
    key for key in GetNoteOutput.__annotations__ if key not in _OPTIONAL_UNPADDED_GET_NOTE_KEYS
)


def _serialized_chars(payload: dict[str, Any]) -> int:
    # MCP's text block uses indented JSON. ASCII escaping is conservative for Unicode.
    # Its structured model also fills absent optional fields with null, except
    # ``freshness``, which stays absent without a verdict (a real one is counted
    # because the payload wins in the merge).
    normalized = payload
    if payload.get("format") in _VALID_FORMATS:
        normalized = {**dict.fromkeys(_PADDED_GET_NOTE_KEYS), **payload}
    elif "notes" in payload:
        normalized = {
            **payload,
            "notes": [{"metadata_truncated": None, **note} for note in payload["notes"]],
        }
    return len(json.dumps(to_jsonable_python(normalized), indent=2, ensure_ascii=True))


def _require_response_budget(app: DatacronApp, payload: dict[str, Any]) -> None:
    if _serialized_chars(payload) > app.settings.max_read_response_chars:
        raise ValueError(
            "Read response cannot fit the serialized budget without losing its identity "
            "or selectors; use a paginated full/metadata read or increase "
            "DATACRON_MAX_READ_RESPONSE_CHARS"
        )


def _fit_list_page(
    app: DatacronApp,
    payload: dict[str, Any],
    key: str,
    *,
    consumed: list[int] | None = None,
) -> dict[str, Any]:
    """Fit a page of rows into the response budget.

    ``consumed[count]`` is how far past the page offset the first ``count`` rows
    reach, when that is more than ``count`` because entries were skipped.
    """
    rows = payload[key]
    total = payload["total"]
    start = payload["offset"]

    def candidate(count: int) -> dict[str, Any]:
        end = start + (count if consumed is None else consumed[count])
        return {
            **payload,
            key: rows[:count],
            "returned": count,
            "next_offset": end if end < total else None,
            "truncated": start > 0 or end < total,
        }

    complete = candidate(len(rows))
    if _serialized_chars(complete) <= app.settings.max_read_response_chars:
        return complete
    low, high = 0, len(rows)
    while low < high:
        middle = (low + high + 1) // 2
        if _serialized_chars(candidate(middle)) <= app.settings.max_read_response_chars:
            low = middle
        else:
            high = middle - 1
    result = candidate(low)
    if rows and low == 0:
        _require_response_budget(app, candidate(1))
    _require_response_budget(app, result)
    return result


def _fit_text_page(
    app: DatacronApp,
    payload: dict[str, Any],
    text: str,
    *,
    key: str,
    wrapped: bool,
    source: str | None = None,
) -> dict[str, Any]:
    """Fit ``text``, the page at ``payload["offset"]``, into the response budget.

    ``source`` is the whole text the page was cut from. With it, a wrapped page is
    escaped with the text around its boundaries in view, so a phrase split between
    two pages is escaped in both.
    """
    start, total = payload["offset"], payload["total_chars"]

    def wrap(selected: str) -> str:
        if source is None:
            return wrap_vault_content(payload["rel_path"], selected)
        preceding, following = boundary_context(source, start, start + len(selected))
        return wrap_vault_content(
            payload["rel_path"], selected, preceding=preceding, following=following
        )

    def candidate(count: int) -> dict[str, Any]:
        selected = text[:count]
        end = start + count
        return {
            **payload,
            key: wrap(selected) if wrapped else selected,
            "returned_chars": count,
            "returned_estimated_tokens": _estimate_tokens(selected),
            "limit_applied": min(payload["limit_applied"], count)
            if count < len(text)
            else payload["limit_applied"],
            "next_offset": end if end < total else None,
            "truncated": start > 0 or end < total,
        }

    complete = candidate(len(text))
    if _serialized_chars(complete) <= app.settings.max_read_response_chars:
        return complete
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _serialized_chars(candidate(middle)) <= app.settings.max_read_response_chars:
            low = middle
        else:
            high = middle - 1
    if text and low == 0:
        _require_response_budget(app, candidate(1))
    result = candidate(low)
    _require_response_budget(app, result)
    return result


def _build_metadata_payload(
    app: DatacronApp,
    note: Note,
    *,
    offset: int,
    limit: int | None,
    freshness: dict[str, Any] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    text = json.dumps(to_jsonable_python(_retrieval_note_metadata(app, note)), ensure_ascii=False)
    start = min(offset, len(text))
    applied = min(limit or len(text), app.settings.max_read_response_chars)
    payload = {
        "format": "metadata",
        "id": note.id,
        "rel_path": _redact_retrieval_text(app, note.rel_path),
        "content_hash": note.content_hash,
        "note_content_hash": note.content_hash,
        "content_hash_contract": FRESHNESS_CONTRACT_ID,
        "offset": start,
        "total_chars": len(text),
        "limit_applied": applied,
        **_note_provenance(app, note.rel_path),
    }
    if freshness is not None:
        payload["freshness"] = freshness
    if extra:
        payload.update(extra)
    return _fit_text_page(
        app, payload, text[start : start + applied], key="metadata_json", wrapped=False
    )


async def _resolve_note(app: DatacronApp, id_or_path: str) -> Note | None:
    """Return the Note for either a ULID or a vault-relative path."""
    if _CHUNK_ID_SEPARATOR in id_or_path:
        chunk = None
        try:
            chunk = await app.store.get_chunk(id_or_path)
        except RuntimeError:
            chunk = None
        if chunk is not None:
            return await _read_note_by_rel_path(app, chunk.note_rel_path)

        note_id = id_or_path.split(_CHUNK_ID_SEPARATOR, 1)[0]
        if _ULID_PATTERN.match(note_id):
            return await _resolve_note(app, note_id)
        return None

    if _ULID_PATTERN.match(id_or_path):
        return await _resolve_note_by_ulid(app, id_or_path)
    return await _read_note_by_rel_path(app, id_or_path)


async def _resolve_note_by_ulid(app: DatacronApp, note_id: str) -> Note | None:
    """Resolve one ULID through the index, the sidecar, then the live vault.

    A route that leads to a path this scope will not serve does not end the
    resolution, because the row that named it may simply be stale: a note renamed
    on disk keeps its identity, and the later routes exist to find it. It does end
    the *answer* when no route finds the note, and that distinction is the reason
    the refusal is carried rather than dropped. Reporting a plain "no note found"
    for a path the scope refused would turn an admission decision into an absence,
    on the one surface where the difference is the boundary itself.
    """
    refusal: NoteAdmissionError | None = None

    # Fast path: resolve the indexed identity without loading the note catalog.
    try:
        indexed_rel_path = await app.store.get_note_rel_path(note_id)
    except RuntimeError:
        indexed_rel_path = None
    if indexed_rel_path is not None:
        try:
            indexed_note = await _read_note_by_rel_path(app, indexed_rel_path)
        except NoteAdmissionError as exc:
            refusal = exc
        except (FileNotFoundError, PathConfinementError, ValueError):
            pass
        else:
            if indexed_note.id == note_id:
                return indexed_note

    # A sidecar hit is verified against current bytes. Path coverage alone
    # cannot prove absence: a frontmatter ID may have changed since indexing.
    sidecar_note, sidecar_refusal = await _resolve_note_from_sidecar(app, note_id)
    if sidecar_note is not None:
        return sidecar_note
    refusal = refusal or sidecar_refusal

    # Fallback: fresh notes can exist on disk before the next reindex.
    unindexed_note = await _resolve_note_from_unindexed_notes(app, note_id)
    if unindexed_note is None and refusal is not None:
        raise refusal
    return unindexed_note


async def _resolve_note_from_unindexed_notes(app: DatacronApp, note_id: str) -> Note | None:
    """Look for ``note_id`` in the notes the index has not seen in their current state.

    ``get_note`` does not repair the index first, so a note written since the last
    pass can carry an identity the index has never recorded. Finding it used to mean
    reading, decoding, hashing and YAML-parsing every note in the vault, on the event
    loop, and the identity that triggers it is the one that resolves nowhere: a
    plausible but nonexistent ULID, which a caller can repeat, stalls the server for
    every other tool call each time and then answers that there is no such note.

    A note whose stored mtime still matches the file cannot carry an identity the
    index missed, because the index read that exact file. Only the notes that are new
    or have moved since are examined, which on a vault nobody has edited outside
    Datacron is none of them. That is the gate ``reconcile`` already applies, and like
    ``reconcile`` it trusts the mtime only to decide whether to look, never to decide
    what the content is.

    An ID the walk did not find is remembered for the repair interval, so repeating
    it answers at once instead of walking again (2.7 s at 5000 notes each time).
    """
    missing = app.repair_state.missing_note_ids
    interval = app.settings.repair_min_interval_seconds
    now = _repair_clock()
    missed_at = missing.get(note_id)
    if missed_at is not None and interval > 0.0 and now - missed_at < interval:
        return None
    note = await _walk_for_unindexed_note(app, note_id)
    if note is None and interval > 0.0:
        if len(missing) >= MISSING_NOTE_ID_CACHE_SIZE:
            missing.clear()
        missing[note_id] = now
    return note


async def _walk_for_unindexed_note(app: DatacronApp, note_id: str) -> Note | None:
    """Walk the vault for ``note_id`` among the notes the index has not seen as they are."""
    try:
        indexed = await app.store.list_indexed_notes_with_mtime()
    except RuntimeError:
        indexed = {}
    for rel_path, (path, fs_mtime_ns) in (await app.vault_reader.stat_notes()).items():
        entry = indexed.get(rel_path)
        if entry is not None and entry[2] is not None and entry[2] == fs_mtime_ns:
            continue
        try:
            with single_attempt_reads():
                note = await app.vault_reader.read_note(path)
        except (OSError, ValueError, NoteAdmissionError, PathConfinementError):
            continue
        if note.id == note_id:
            return note
    return None


async def _resolve_note_from_sidecar(
    app: DatacronApp,
    note_id: str,
) -> tuple[Note | None, NoteAdmissionError | None]:
    """Return a sidecar hit, and any admission refusal met on the way to it.

    The refusal is returned rather than raised because a sidecar row can be as
    stale as an index row, and the caller has further routes to try. It is
    returned rather than dropped because if no route finds the note, that refusal
    is the true answer.
    """
    sidecar_path = sidecar_dir(app.vault_root, settings=app.settings) / ULID_SIDECAR_FILENAME
    if not sidecar_path.is_file():
        return None, None
    try:
        mappings = await asyncio.to_thread(
            read_ulid_mappings,
            sidecar_path,
            require_string_pairs=True,
        )
    except (OSError, UnicodeError, ValueError):
        return None, None

    matching_paths = [rel_path for rel_path, mapped_id in mappings.items() if mapped_id == note_id]
    if len(matching_paths) != 1:
        return None, None
    try:
        note = await _read_note_by_rel_path(app, matching_paths[0])
    except NoteAdmissionError as exc:
        return None, exc
    except (FileNotFoundError, PathConfinementError, ValueError):
        return None, None
    return (note, None) if note.id == note_id else (None, None)


async def _read_note_by_rel_path(app: DatacronApp, rel_path: str) -> Note:
    resolved = app.scope.authorize_note_rel_path(rel_path)
    return await app.vault_reader.read_note(resolved)


async def _resolve_chunk_payload(app: DatacronApp, id_or_path: str) -> dict[str, Any] | None:
    if _CHUNK_ID_SEPARATOR not in id_or_path:
        return None
    try:
        chunk = await app.store.get_chunk(id_or_path)
        if chunk is None and (opaque_match := OPAQUE_CHUNK_PATTERN.fullmatch(id_or_path)):
            candidates = await app.store.list_chunks_for_note(opaque_match[1])
            chunk = next((item for item in candidates if opaque_chunk_id(item) == id_or_path), None)
    except RuntimeError as exc:
        raise ValueError("chunk_id cannot be resolved while the index is unavailable") from exc
    if chunk is None:
        raise ValueError(
            "chunk_id does not exist in the index; read format=map and use an indexed "
            "chunk_id returned by the server"
        )

    note = await _read_note_by_rel_path(app, chunk.note_rel_path)
    indexed_note = await app.store.indexed_note(chunk.note_rel_path)
    if (
        indexed_note is None
        or indexed_note[0] != chunk.note_id
        or indexed_note[1] != note.content_hash
    ):
        raise StaleChunkError(
            f"chunk_id is stale for {chunk.note_rel_path}; "
            "indexed content_hash does not match current note bytes; reindex and retry"
        )
    chunks = await app.store.list_chunks_for_note(chunk.note_id)
    safe_chunks = protect_chunk_metadata(app, note, chunks)
    safe_chunk = next(
        safe
        for original, safe in zip(chunks, safe_chunks, strict=True)
        if original.chunk_id == chunk.chunk_id
    )
    prev_chunk_id, next_chunk_id = _chunk_neighbor_ids(safe_chunks, safe_chunk.chunk_id)
    return _build_chunk_payload(
        app,
        note,
        safe_chunk,
        prev_chunk_id=prev_chunk_id,
        next_chunk_id=next_chunk_id,
        freshness=_note_freshness(app, note),
    )


def _chunk_neighbor_ids(chunks: list[Chunk], chunk_id: str) -> tuple[str | None, str | None]:
    for index, chunk in enumerate(chunks):
        if chunk.chunk_id != chunk_id:
            continue
        prev_chunk_id = chunks[index - 1].chunk_id if index > 0 else None
        next_chunk_id = chunks[index + 1].chunk_id if index + 1 < len(chunks) else None
        return prev_chunk_id, next_chunk_id
    return None, None


def _build_full_payload(
    app: DatacronApp,
    note: Note,
    *,
    offset: int,
    limit: int | None,
    retrieval_content: str | None = None,
    section: dict[str, Any] | None = None,
    freshness: dict[str, Any] | None = None,
    extra: Mapping[str, Any] | None = None,
    focus: tuple[ExcerptFocus, int, int] | None = None,
) -> dict[str, Any]:
    max_tokens = app.settings.get_note_max_tokens
    max_chars = max_tokens * TOKEN_ESTIMATE_CHARS_PER_TOKEN
    if retrieval_content is None:
        retrieval_content = (
            app.redaction_memo.redact(app.secret_redactor, note.content)
            if app.secret_redactor.retrieval_enabled(app.settings)
            else note.content
        )
    total_chars = len(retrieval_content)
    if focus is not None:
        # Measured on the text that is paged, which redaction may have changed.
        match, first, last = focus
        source_lines = (
            section["line_end"] - section["line_start"] + 1
            if section is not None
            else len(split_markdown_lines(note.content))
        )
        # The chunk's lines were counted before redaction, which folds a multi-line
        # secret into one: the match may sit that many lines higher than counted.
        first -= max(source_lines - len(split_markdown_lines(retrieval_content)), 0)
        offset = _excerpt_offset(retrieval_content, first, last, match, limit or max_chars)
    start = min(offset, total_chars)
    requested_limit = limit if limit is not None else max_chars
    limit_applied = min(requested_limit, max_chars)
    end = min(start + limit_applied, total_chars)
    content = retrieval_content[start:end]
    truncated = start > 0 or end < total_chars
    next_offset = end if end < total_chars else None

    returned_rel_path = _redact_retrieval_text(app, note.rel_path)
    payload = {
        "id": note.id,
        "rel_path": returned_rel_path,
        **_sanitized_note_metadata(app, note),
        "created": note.created.isoformat(),
        "updated": note.updated.isoformat(),
        "content_hash": note.content_hash,
        "note_content_hash": note.content_hash,
        "content_hash_contract": FRESHNESS_CONTRACT_ID,
        "format": "full",
        # Placeholder that keeps the key order; _fit_text_page fills in the wrapped page.
        "content": "",
        "estimated_tokens": _estimate_tokens(retrieval_content),
        "returned_estimated_tokens": _estimate_tokens(content),
        "offset": start,
        "limit_applied": limit_applied,
        "total_chars": total_chars,
        "returned_chars": len(content),
        "next_offset": next_offset,
        "truncated": truncated,
        **_note_provenance(app, note.rel_path),
    }
    if section is not None:
        payload["section"] = section
    if freshness is not None:
        payload["freshness"] = freshness
    if extra:
        payload.update(extra)
    return _fit_text_page(
        app, payload, content, key="content", wrapped=True, source=retrieval_content
    )


def _build_chunk_payload(
    app: DatacronApp,
    note: Note,
    chunk: Chunk,
    *,
    prev_chunk_id: str | None,
    next_chunk_id: str | None,
    freshness: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "format": "chunk",
        "chunk_id": _redact_retrieval_text(app, chunk.chunk_id),
        "note_id": chunk.note_id,
        "rel_path": _redact_retrieval_text(app, chunk.note_rel_path),
        "title": _sanitize_retrieval_metadata(app, protect_note_title(app, note)),
        "header_path": _sanitize_retrieval_metadata(app, chunk.header_path),
        "line_start": chunk.line_start,
        "line_end": chunk.line_end,
        "content": wrap_vault_content(
            _redact_retrieval_text(app, chunk.note_rel_path),
            app.secret_redactor.redact_fragment(
                chunk.content, note.raw_content, chunk.line_start, chunk.line_end
            )
            if app.secret_redactor.retrieval_enabled(app.settings)
            else chunk.content,
        ),
        "content_hash": note.content_hash,
        "note_content_hash": note.content_hash,
        "chunk_content_hash": chunk.content_hash,
        "content_hash_contract": FRESHNESS_CONTRACT_ID,
        "estimated_tokens": chunk.token_count,
        "prev_chunk_id": (
            _redact_retrieval_text(app, prev_chunk_id) if prev_chunk_id is not None else None
        ),
        "next_chunk_id": (
            _redact_retrieval_text(app, next_chunk_id) if next_chunk_id is not None else None
        ),
        **_note_provenance(app, chunk.note_rel_path),
    }
    if freshness is not None:
        payload["freshness"] = freshness
    return payload


def _build_map_payload(
    app: DatacronApp,
    note: Note,
    *,
    offset: int = 0,
    limit: int | None = None,
    freshness: dict[str, Any] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    # One heading parse serves the map, the chunk protection and the title protection.
    selected_headings = markdown_headings(split_markdown_lines(note.content))
    chunks = protect_chunk_metadata(
        app, note, app.chunk_memo.chunks(app.chunker, note), headings=selected_headings
    )
    headings: list[dict[str, Any]] = []
    line_offset = content_line_offset(note)
    for chunk in chunks:
        if chunk.chunk_type is not ChunkType.HEADING:
            continue
        # The chunker and this map share one heading model, so a match always
        # exists; a disagreement must drop one entry, not raise StopIteration.
        selected = next(
            (
                item
                for item in reversed(selected_headings)
                if item.start < chunk.line_start - line_offset
            ),
            None,
        )
        if selected is None:
            continue
        level = selected.level
        headings.append(
            {
                "level": level,
                "text": _sanitize_retrieval_metadata(
                    app,
                    chunk.section_title or chunk.content.lstrip("# ").strip(),
                ),
                "path": _sanitize_retrieval_metadata(app, chunk.header_path),
                "chunk_id": _redact_retrieval_text(app, chunk.chunk_id),
            }
        )
    start = min(offset, len(headings))
    title = _sanitize_retrieval_metadata(
        app, protect_note_title(app, note, headings=selected_headings)
    )
    omitted_title = (
        len(json.dumps(title)) > app.settings.max_read_response_chars // _METADATA_BUDGET_DIVISOR
    )
    payload = {
        "id": note.id,
        "rel_path": _redact_retrieval_text(app, note.rel_path),
        "title": "" if omitted_title else title,
        "content_hash": note.content_hash,
        "note_content_hash": note.content_hash,
        "content_hash_contract": FRESHNESS_CONTRACT_ID,
        "format": "map",
        "headings": headings[start : start + limit] if limit is not None else headings[start:],
        "chunk_count": len(chunks),
        "total": len(headings),
        "offset": start,
        **_note_provenance(app, note.rel_path),
    }
    if omitted_title:
        payload["metadata_truncated"] = True
    if freshness is not None:
        payload["freshness"] = freshness
    if extra:
        payload.update(extra)
    return _fit_list_page(app, payload, "headings")


# Public name for callers outside the MCP package.
get_note_impl = _get_note_impl
