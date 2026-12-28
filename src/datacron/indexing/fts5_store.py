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
"""SQLite FTS5 storage for Datacron chunks."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final, cast, final

import aiosqlite

from datacron.core.config import (
    CHUNK_CONTEXT_SEPARATOR,
    DEFAULT_ARCHIVE_TAGS,
    DEFAULT_MAX_RESULT_COUNT,
    DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    SEARCH_CONTENT_WEIGHT,
    SEARCH_CONTEXT_WEIGHT,
    SIDECAR_DIR_NAME,
    get_settings,
    is_archived_note,
)
from datacron.core.durability import (
    IDENTITY_LOCK_KEY,
    VaultLockBusyError,
    atomic_durable_write,
    hold_advisory_lock,
)
from datacron.core.frontmatter import (
    coerce_string_list,
    extract_tags,
    frontmatter_filter_pairs,
    matches_frontmatter_filter,
    normalize_tag_filter,
)
from datacron.core.logger import get_logger
from datacron.core.models import Chunk, ChunkType, IndexStats, Note, SearchResult, WikilinkSource
from datacron.core.paths import read_ulid_mappings
from datacron.core.query_expansion import (
    CompiledTermExpansion,
    compile_term_map,
    expand_terms,
    normalize_term_map,
)
from datacron.core.sqlite_uri import read_only_uri
from datacron.core.temporal import TemporalMeta
from datacron.core.vault import (
    MIGRATED_ULID_SIDECAR_FILENAME,
    ULID_SIDECAR_FILENAME,
    DuplicateNoteIdentityError,
    IdentitySidecarError,
    has_pending_batch_receipt,
)

__all__ = [
    "SQLiteFTS5Store",
    "fts5_query_terms",
    "is_index_busy",
    "is_index_damaged",
    "is_index_without_tables",
]

_LOGGER = get_logger(__name__)

_CHUNKER_VERSION_KEY: Final[str] = "chunker_version"
_BULK_COMMIT_NOTES: Final[int] = 500
"""Notes written per durable commit while a bulk scope is open.

Large enough that the commit stops dominating a cold index, small enough that the
write lock is released often enough for another datacron process to make progress
and that a crash loses only a bounded amount of work the next pass redoes anyway.
"""
# A batch also commits once it has been open this long, so another process waiting
# for the writer is served well within its busy timeout.
_BULK_COMMIT_SECONDS: Final[float] = 1.0
# Free time left after an intermediate batch or purge step. A process waiting on the writer retries
# at intervals of up to 100 ms, and would miss a shorter gap every time.
_BULK_PEER_PAUSE_SECONDS: Final[float] = 0.11
# Purging the words of deleted rows: pages one merge step works on, how long to wait
# in all for another connection without progress, and the pause between two tries.
_PURGE_MERGE_PAGES: Final[int] = 1000
# FTS5 reports a merge step that had nothing left to do as fewer changes than this.
_PURGE_IDLE_CHANGES: Final[int] = 2
_PURGE_BUSY_SECONDS: Final[float] = 2.0
_PURGE_BUSY_PAUSE_SECONDS: Final[float] = 0.1
_MERGE_FTS_SQL: Final[str] = "INSERT INTO chunks_fts(chunks_fts, rank) VALUES('merge', ?);"
_BUMP_GENERATION_SQL: Final[str] = (
    "INSERT INTO index_meta(key, value) VALUES ('generation', '1') "
    "ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT);"
)
_SELECT_GENERATION_SQL: Final[str] = (
    "SELECT CAST(value AS INTEGER) FROM index_meta WHERE key = 'generation';"
)
_UPSERT_META_SQL: Final[str] = (
    "INSERT INTO index_meta(key, value) VALUES (?, ?) "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value;"
)
# Rows per keyset page of ``iter_all_chunks``; no read cursor outlives one page.
_ITER_CHUNKS_PAGE_ROWS: Final[int] = 256

_INDEX_WRITER_VERSION: Final[int] = 1
"""Which release's derived data a ``notes`` row carries.

Stamped on every row this release writes. A release that predates the column omits
it from its INSERT, so its rows keep the column default and are visible as stale,
which is what lets the derived-data repairs be conditional without a one-shot
marker that an older writer could not clear. Bump this whenever a repair below has
to run again over rows an earlier release wrote.
"""

_PROBE_STALE_WRITER_SQL: Final[str] = "SELECT 1 FROM notes WHERE writer_version < ? LIMIT 1;"
_PROBE_DERIVED_DATA_ABSENT_SQL: Final[str] = """
SELECT 1
WHERE (
    EXISTS (SELECT 1 FROM notes)
    AND NOT EXISTS (SELECT 1 FROM note_frontmatter)
) OR (
    EXISTS (SELECT 1 FROM chunks_fts)
    AND NOT EXISTS (SELECT 1 FROM chunk_lookup)
);
"""
_STAMP_WRITER_VERSION_SQL: Final[str] = "UPDATE notes SET writer_version = ?;"
_CREATE_NOTES_WRITER_VERSION_INDEX_SQL: Final[str] = (
    "CREATE INDEX IF NOT EXISTS notes_writer_version ON notes (writer_version);"
)

_FTS5_TERM_PATTERN: Final[re.Pattern[str]] = re.compile(r"\w+", flags=re.UNICODE)
# Word characters of ``\w`` that the unicode61 tokenizer treats as separators.
_FTS5_SEPARATOR_WORD_CHARS: Final[str] = "_"

_CREATE_NOTES_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS notes (
    note_id TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL,
    title TEXT NOT NULL,
    frontmatter_json TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    indexed_at TEXT NOT NULL,
    fs_mtime INTEGER,
    tags_json TEXT,
    sort_key TEXT,
    writer_version INTEGER NOT NULL DEFAULT 0
);
"""

_CREATE_CHUNKS_FTS_SQL: Final[str] = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    note_id UNINDEXED,
    note_rel_path UNINDEXED,
    header_path UNINDEXED,
    section_title UNINDEXED,
    chunk_type UNINDEXED,
    content,
    ordinal UNINDEXED,
    content_hash UNINDEXED,
    token_count UNINDEXED,
    line_start UNINDEXED,
    line_end UNINDEXED,
    wikilinks_out_json UNINDEXED,
    lang UNINDEXED,
    context,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""

# Column positions inside ``chunks_fts``; bm25() weights are positional.
_FTS_CONTENT_COLUMN: Final[int] = 6
_FTS_CONTEXT_COLUMN: Final[int] = 14
_FTS_COLUMN_COUNT: Final[int] = 15
_LEGACY_CHUNKS_TABLE: Final[str] = "chunks_fts_legacy"
_FTS_CONTEXT_COLUMN_NAME: Final[str] = "context"

_CREATE_ULID_PATHS_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS ulid_paths (
    rel_path TEXT PRIMARY KEY,
    note_id TEXT NOT NULL UNIQUE
);
"""

_CREATE_INDEX_META_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS index_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Casefolded top-level frontmatter pairs, one row per scalar or list element, so a
# frontmatter filter is answered by an index lookup instead of a scan of every note.
_CREATE_NOTE_FRONTMATTER_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS note_frontmatter (
    note_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL
);
"""
_CREATE_NOTE_FRONTMATTER_INDEX_SQL: Final[str] = """
CREATE INDEX IF NOT EXISTS note_frontmatter_lookup
ON note_frontmatter (key, value, note_id);
"""
# Every upsert and delete removes a note's pairs by ``note_id``. Without this index
# that delete scans the whole pair table, so each index write is linear in the number
# of stored pairs and a full reindex is quadratic.
_CREATE_NOTE_FRONTMATTER_NOTE_INDEX_SQL: Final[str] = """
CREATE INDEX IF NOT EXISTS note_frontmatter_note
ON note_frontmatter (note_id);
"""
_INSERT_NOTE_FRONTMATTER_SQL: Final[str] = (
    "INSERT INTO note_frontmatter (note_id, key, value) VALUES (?, ?, ?);"
)
_DELETE_NOTE_FRONTMATTER_SQL: Final[str] = "DELETE FROM note_frontmatter WHERE note_id = ?;"
# A note whose identity changes at a stable path replaces its ``notes`` row; its old pairs
# would otherwise survive with no owner, exactly as the chunk delete already guards against.
_DELETE_SUPERSEDED_FRONTMATTER_SQL: Final[str] = """
DELETE FROM note_frontmatter
WHERE note_id IN (SELECT note_id FROM notes WHERE rel_path = ? AND note_id != ?);
"""
_NOTE_FRONTMATTER_TABLE: Final[str] = "note_frontmatter"

# Indexed companion lookup table for ``chunks_fts`` so point lookups and deletes by
# ``chunk_id``, ``note_id``, ``note_rel_path``, and outgoing wikilinks seek by B-tree
# and ``chunks_fts.rowid`` instead of scanning the FTS shadow content table.
_CHUNK_LOOKUP_TABLE: Final[str] = "chunk_lookup"
_CREATE_CHUNK_LOOKUP_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS chunk_lookup (
    chunk_rowid INTEGER PRIMARY KEY,
    chunk_id TEXT NOT NULL UNIQUE,
    note_id TEXT NOT NULL,
    note_rel_path TEXT NOT NULL,
    wikilinks_out_json TEXT
);
"""
_CREATE_CHUNK_LOOKUP_NOTE_INDEX_SQL: Final[str] = """
CREATE INDEX IF NOT EXISTS chunk_lookup_note_id
ON chunk_lookup (note_id, chunk_rowid);
"""
_CREATE_CHUNK_LOOKUP_PATH_INDEX_SQL: Final[str] = """
CREATE INDEX IF NOT EXISTS chunk_lookup_rel_path
ON chunk_lookup (note_rel_path, chunk_rowid);
"""
_CREATE_CHUNK_LOOKUP_WIKILINKS_INDEX_SQL: Final[str] = """
CREATE INDEX IF NOT EXISTS chunk_lookup_wikilinks
ON chunk_lookup (chunk_rowid)
WHERE wikilinks_out_json IS NOT NULL AND wikilinks_out_json != '[]';
"""
_INSERT_CHUNK_LOOKUP_SQL: Final[str] = """
INSERT INTO chunk_lookup (
    chunk_rowid,
    chunk_id,
    note_id,
    note_rel_path,
    wikilinks_out_json
) VALUES (?, ?, ?, ?, ?);
"""
_DELETE_CHUNKS_FTS_BY_NOTE_OR_PATH_SQL: Final[str] = """
DELETE FROM chunks_fts
WHERE rowid IN (
    SELECT chunk_rowid FROM chunk_lookup WHERE note_id = ?
    UNION
    SELECT chunk_rowid FROM chunk_lookup WHERE note_rel_path = ?
);
"""
_DELETE_CHUNK_LOOKUP_BY_NOTE_OR_PATH_SQL: Final[str] = """
DELETE FROM chunk_lookup WHERE note_id = ? OR note_rel_path = ?;
"""
_DELETE_CHUNKS_FTS_BY_NOTE_SQL: Final[str] = """
DELETE FROM chunks_fts
WHERE rowid IN (SELECT chunk_rowid FROM chunk_lookup WHERE note_id = ?);
"""
_DELETE_CHUNK_LOOKUP_BY_NOTE_SQL: Final[str] = "DELETE FROM chunk_lookup WHERE note_id = ?;"
_REBUILD_CHUNK_LOOKUP_SQL: Final[str] = """
INSERT INTO chunk_lookup (
    chunk_rowid,
    chunk_id,
    note_id,
    note_rel_path,
    wikilinks_out_json
)
SELECT
    rowid,
    chunk_id,
    note_id,
    note_rel_path,
    wikilinks_out_json
FROM chunks_fts;
"""

_INSERT_NOTE_SQL: Final[str] = """
INSERT INTO notes (
    note_id,
    rel_path,
    title,
    frontmatter_json,
    content_hash,
    created,
    updated,
    indexed_at,
    fs_mtime,
    tags_json,
    sort_key,
    writer_version
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(note_id) DO UPDATE SET
    rel_path = excluded.rel_path,
    title = excluded.title,
    frontmatter_json = excluded.frontmatter_json,
    content_hash = excluded.content_hash,
    created = excluded.created,
    updated = excluded.updated,
    indexed_at = excluded.indexed_at,
    fs_mtime = excluded.fs_mtime,
    tags_json = excluded.tags_json,
    sort_key = excluded.sort_key,
    writer_version = excluded.writer_version;
"""

_INSERT_CHUNK_SQL: Final[str] = """
INSERT INTO chunks_fts (
    rowid,
    chunk_id,
    note_id,
    note_rel_path,
    header_path,
    section_title,
    chunk_type,
    content,
    ordinal,
    content_hash,
    token_count,
    line_start,
    line_end,
    wikilinks_out_json,
    lang,
    context
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
"""

_SEARCH_COLUMNS_SQL: Final[str] = """
    chunks_fts.chunk_id,
    chunks_fts.note_id,
    chunks_fts.note_rel_path,
    chunks_fts.header_path,
    chunks_fts.section_title,
    chunks_fts.chunk_type,
    chunks_fts.content,
    chunks_fts.ordinal,
    chunks_fts.content_hash,
    chunks_fts.token_count,
    chunks_fts.line_start,
    chunks_fts.line_end,
    chunks_fts.wikilinks_out_json,
    chunks_fts.lang,
"""

_SNIPPET_HIGHLIGHT: Final[str] = "**"
_SNIPPET_ELLIPSIS: Final[str] = "..."
_SNIPPET_TOKENS: Final[int] = 32
# FTS5 returns a column's leading tokens when nothing matched in it, so the presence of a
# marker is the only signal that a column actually matched. The public marker ``**`` is
# also ordinary Markdown emphasis, so asking FTS5 for it directly makes every bolded body
# look like a match. These control characters cannot occur in Markdown prose; the public
# marker is restored in Python once the decision has been made.
_SNIPPET_MARK_OPEN: Final[str] = "\x02"
_SNIPPET_MARK_CLOSE: Final[str] = "\x03"


def _snippet_sql(column: int, alias: str) -> str:
    return (
        f"snippet(chunks_fts, {column}, char(2), char(3), "
        f"'{_SNIPPET_ELLIPSIS}', {_SNIPPET_TOKENS}) AS {alias}"
    )


def _render_snippet(text: str) -> str:
    """Replace the private match markers with the public ``**term**`` decoration."""
    return text.replace(_SNIPPET_MARK_OPEN, _SNIPPET_HIGHLIGHT).replace(
        _SNIPPET_MARK_CLOSE, _SNIPPET_HIGHLIGHT
    )


def _undecorated_snippet(text: str) -> str:
    """Strip the private match markers, leaving the excerpt's own bytes."""
    return text.replace(_SNIPPET_MARK_OPEN, "").replace(_SNIPPET_MARK_CLOSE, "")


_SEARCH_SNIPPET_SQL: Final[str] = _snippet_sql(_FTS_CONTENT_COLUMN, "snippet")
# The context snippet is only consulted when the body carries no highlighted match.
_SEARCH_CONTEXT_SNIPPET_SQL: Final[str] = _snippet_sql(_FTS_CONTEXT_COLUMN, "context_snippet")

# Scope filters mirror ``_NOTE_PATH_FILTER_SQL``: same folder prefix rule, same
# required-tags rule, plus an optional explicit note identity allowlist.
_SEARCH_SCOPE_JOIN_SQL: Final[str] = "JOIN notes ON notes.note_id = chunks_fts.note_id"

_SEARCH_SCOPE_PREDICATES_SQL: Final[str] = """
  AND (? IS NULL OR substr(notes.rel_path, 1, length(?) + 1) = ? || '/')
  AND NOT EXISTS (
      SELECT 1
      FROM json_each(?) AS required
      WHERE NOT EXISTS (
          SELECT 1
          FROM json_each(notes.tags_json) AS actual
          WHERE actual.value = required.value
      )
  )
  AND (? IS NULL OR notes.note_id IN (SELECT value FROM json_each(?)))
"""

_SEARCH_SCOPE_SQL: Final[str] = (
    f"{_SEARCH_SCOPE_JOIN_SQL}\nWHERE chunks_fts MATCH ?{_SEARCH_SCOPE_PREDICATES_SQL}"
)

_COUNT_BY_NOTE_HEAD_SQL: Final[str] = (
    "SELECT chunks_fts.note_id AS note_id, COUNT(*) AS matches\nFROM chunks_fts\n"
)
_COUNT_BY_NOTE_TAIL_SQL: Final[str] = (
    "\n  AND chunks_fts.note_id IN (SELECT value FROM json_each(?))\nGROUP BY chunks_fts.note_id;"
)

_CONTENT_MATCH_SQL: Final[str] = (
    "SELECT chunks_fts.note_id AS note_id, chunks_fts.chunk_id AS chunk_id\nFROM chunks_fts\n"
    "WHERE chunks_fts MATCH ?\n  AND chunks_fts.note_id IN (SELECT value FROM json_each(?));"
)

# One clause per requested frontmatter pair; every pair must match (AND semantics).
_SEARCH_FRONTMATTER_PAIR_SQL: Final[str] = """
  AND EXISTS (
      SELECT 1
      FROM note_frontmatter AS pair
      WHERE pair.note_id = notes.note_id AND pair.key = ? AND pair.value = ?
  )
"""

_LEGACY_SCORE_SQL: Final[str] = "bm25(chunks_fts)"
# Equal BM25 scores are ordered by the note path and the chunk's place in it, not by
# rowid: a rowid moves whenever a note is re-indexed, so an unrelated frontmatter edit
# reordered tied results and changed which one a small limit kept.
_SEARCH_ORDER_SQL: Final[str] = "raw_score, note_rel_path COLLATE BINARY, ordinal, chunk_id"


def _weighted_score_sql() -> str:
    weights = ["0"] * _FTS_COLUMN_COUNT
    weights[_FTS_CONTENT_COLUMN] = repr(float(SEARCH_CONTENT_WEIGHT))
    weights[_FTS_CONTEXT_COLUMN] = repr(float(SEARCH_CONTEXT_WEIGHT))
    return f"bm25(chunks_fts, {', '.join(weights)})"


def _count_by_note_sql(*, scoped: bool, pair_count: int) -> str:
    scope = "WHERE chunks_fts MATCH ?"
    if scoped:
        scope = _SEARCH_SCOPE_SQL + _SEARCH_FRONTMATTER_PAIR_SQL * pair_count
    return f"{_COUNT_BY_NOTE_HEAD_SQL}{scope}{_COUNT_BY_NOTE_TAIL_SQL}"


def _search_sql(*, weighted: bool, scoped: bool, pair_count: int = 0) -> str:
    score = _weighted_score_sql() if weighted else _LEGACY_SCORE_SQL
    snippets = _SEARCH_SNIPPET_SQL
    if weighted:
        snippets = f"{_SEARCH_SNIPPET_SQL}, {_SEARCH_CONTEXT_SNIPPET_SQL}"
    scope = "WHERE chunks_fts MATCH ?"
    if scoped:
        scope = _SEARCH_SCOPE_SQL + _SEARCH_FRONTMATTER_PAIR_SQL * pair_count
    return (
        f"SELECT {_SEARCH_COLUMNS_SQL} {score} AS raw_score, {snippets}\n"
        f"FROM chunks_fts\n{scope}\nORDER BY {_SEARCH_ORDER_SQL}\nLIMIT ?;"
    )


def _row_snippet(row: sqlite3.Row) -> tuple[str, str | None]:
    """Return the excerpt and, when it came from the context column, its undecorated source.

    The body excerpt wins whenever the body itself matched. Falling back to the note title
    and heading trail needs its own redaction source, because the caller's secret guard
    compares against the chunk body and would never see a secret carried by a title.
    """
    body = str(row["snippet"])
    columns = row.keys()
    if _SNIPPET_MARK_OPEN in body or "context_snippet" not in columns:
        return _render_snippet(body), None
    context = str(row["context_snippet"])
    if _SNIPPET_MARK_OPEN not in context:
        return _render_snippet(body), None
    return _render_snippet(context), _undecorated_snippet(context)


_MIGRATE_CHUNK_CONTEXT_SQL: Final[str] = """
INSERT INTO chunks_fts (
    chunk_id,
    note_id,
    note_rel_path,
    header_path,
    section_title,
    chunk_type,
    content,
    ordinal,
    content_hash,
    token_count,
    line_start,
    line_end,
    wikilinks_out_json,
    lang,
    context
)
SELECT
    legacy.chunk_id,
    legacy.note_id,
    legacy.note_rel_path,
    legacy.header_path,
    legacy.section_title,
    legacy.chunk_type,
    legacy.content,
    legacy.ordinal,
    legacy.content_hash,
    legacy.token_count,
    legacy.line_start,
    legacy.line_end,
    legacy.wikilinks_out_json,
    legacy.lang,
    CASE
        WHEN legacy.header_path = '' THEN COALESCE(notes.title, '')
        WHEN legacy.header_path = COALESCE(notes.title, '') THEN COALESCE(notes.title, '')
        WHEN substr(legacy.header_path, 1, length(COALESCE(notes.title, '')) + length(:sep))
             = COALESCE(notes.title, '') || :sep
            THEN legacy.header_path
        ELSE COALESCE(notes.title, '') || :sep || legacy.header_path
    END
FROM chunks_fts_legacy AS legacy
LEFT JOIN notes ON notes.note_id = legacy.note_id
ORDER BY legacy.rowid;
"""

# Repairs rows written by a release that predates the column, which a downgrade can leave
# behind on an already-migrated index. The CASE mirrors ``_chunk_context`` exactly.
_REPAIR_CHUNK_CONTEXT_SQL: Final[str] = """
UPDATE chunks_fts
SET context = CASE
        WHEN header_path = '' THEN COALESCE(
            (SELECT title FROM notes WHERE notes.note_id = chunks_fts.note_id), '')
        WHEN header_path = COALESCE(
            (SELECT title FROM notes WHERE notes.note_id = chunks_fts.note_id), '')
            THEN header_path
        WHEN substr(header_path, 1, length(COALESCE(
            (SELECT title FROM notes WHERE notes.note_id = chunks_fts.note_id), '')) + length(:sep))
             = COALESCE(
                 (SELECT title FROM notes WHERE notes.note_id = chunks_fts.note_id), '') || :sep
            THEN header_path
        ELSE COALESCE(
            (SELECT title FROM notes WHERE notes.note_id = chunks_fts.note_id), '')
            || :sep || header_path
    END
WHERE context IS NULL OR context = '';
"""

_PROBE_MISSING_CONTEXT_SQL: Final[str] = (
    "SELECT 1 FROM chunks_fts WHERE context IS NULL OR context = '' LIMIT 1;"
)
"""Report whether any chunk still lacks its context, without counting them all.

``chunks_fts`` is a contentful FTS5 table, so a predicate on ``context`` with no
``MATCH`` scans the shadow content table and deserializes the body of every chunk.
Counting read the whole index on every writable open to learn a number only used in
a log line, and the answer is zero on every open but the one after a downgrade. The
probe stops at the first offending row; the repair reports how many it touched.
"""

_LIST_NOTE_FRONTMATTER_SQL: Final[str] = """
SELECT note_id, frontmatter_json
FROM notes
ORDER BY sort_key COLLATE BINARY;
"""

_QUALIFIED_CHUNK_COLUMNS_SQL: Final[str] = """
    chunks_fts.chunk_id,
    chunks_fts.note_id,
    chunks_fts.note_rel_path,
    chunks_fts.header_path,
    chunks_fts.section_title,
    chunks_fts.chunk_type,
    chunks_fts.content,
    chunks_fts.ordinal,
    chunks_fts.content_hash,
    chunks_fts.token_count,
    chunks_fts.line_start,
    chunks_fts.line_end,
    chunks_fts.wikilinks_out_json,
    chunks_fts.lang
"""

_GET_CHUNK_SQL: Final[str] = """
SELECT
    chunks_fts.chunk_id,
    chunks_fts.note_id,
    chunks_fts.note_rel_path,
    chunks_fts.header_path,
    chunks_fts.section_title,
    chunks_fts.chunk_type,
    chunks_fts.content,
    chunks_fts.ordinal,
    chunks_fts.content_hash,
    chunks_fts.token_count,
    chunks_fts.line_start,
    chunks_fts.line_end,
    chunks_fts.wikilinks_out_json,
    chunks_fts.lang
FROM chunk_lookup
JOIN chunks_fts ON chunks_fts.rowid = chunk_lookup.chunk_rowid
WHERE chunk_lookup.chunk_id = ?
LIMIT 1;
"""

_GET_CHUNK_LEGACY_SQL: Final[str] = """
SELECT
    chunk_id,
    note_id,
    note_rel_path,
    header_path,
    section_title,
    chunk_type,
    content,
    ordinal,
    content_hash,
    token_count,
    line_start,
    line_end,
    wikilinks_out_json,
    lang
FROM chunks_fts
WHERE chunk_id = ?
LIMIT 1;
"""

_LIST_CHUNKS_FOR_NOTE_SQL: Final[str] = """
SELECT
    chunks_fts.chunk_id,
    chunks_fts.note_id,
    chunks_fts.note_rel_path,
    chunks_fts.header_path,
    chunks_fts.section_title,
    chunks_fts.chunk_type,
    chunks_fts.content,
    chunks_fts.ordinal,
    chunks_fts.content_hash,
    chunks_fts.token_count,
    chunks_fts.line_start,
    chunks_fts.line_end,
    chunks_fts.wikilinks_out_json,
    chunks_fts.lang
FROM chunk_lookup
JOIN chunks_fts ON chunks_fts.rowid = chunk_lookup.chunk_rowid
WHERE chunk_lookup.note_id = ?
ORDER BY chunk_lookup.chunk_rowid;
"""

_LIST_CHUNKS_FOR_NOTE_LEGACY_SQL: Final[str] = """
SELECT
    chunk_id,
    note_id,
    note_rel_path,
    header_path,
    section_title,
    chunk_type,
    content,
    ordinal,
    content_hash,
    token_count,
    line_start,
    line_end,
    wikilinks_out_json,
    lang
FROM chunks_fts
WHERE note_id = ?
ORDER BY rowid;
"""

_CHUNK_COLUMNS_SQL: Final[str] = """
    chunk_id,
    note_id,
    note_rel_path,
    header_path,
    section_title,
    chunk_type,
    content,
    ordinal,
    content_hash,
    token_count,
    line_start,
    line_end,
    wikilinks_out_json,
    lang
"""

_WIKILINK_SOURCE_FILTER_SQL: Final[str] = """
FROM chunks_fts
WHERE wikilinks_out_json IS NOT NULL
  AND wikilinks_out_json != '[]'
"""

_LIST_CHUNKS_WITH_WIKILINKS_SQL: Final[str] = """
SELECT
    chunks_fts.chunk_id,
    chunks_fts.note_id,
    chunks_fts.note_rel_path,
    chunks_fts.header_path,
    chunks_fts.section_title,
    chunks_fts.chunk_type,
    chunks_fts.content,
    chunks_fts.ordinal,
    chunks_fts.content_hash,
    chunks_fts.token_count,
    chunks_fts.line_start,
    chunks_fts.line_end,
    chunks_fts.wikilinks_out_json,
    chunks_fts.lang
FROM chunk_lookup
JOIN chunks_fts ON chunks_fts.rowid = chunk_lookup.chunk_rowid
WHERE chunk_lookup.wikilinks_out_json IS NOT NULL
  AND chunk_lookup.wikilinks_out_json != '[]'
ORDER BY chunk_lookup.chunk_rowid;
"""

_LIST_CHUNKS_WITH_WIKILINKS_LEGACY_SQL: Final[str] = """
SELECT
    chunk_id,
    note_id,
    note_rel_path,
    header_path,
    section_title,
    chunk_type,
    content,
    ordinal,
    content_hash,
    token_count,
    line_start,
    line_end,
    wikilinks_out_json,
    lang
FROM chunks_fts
WHERE wikilinks_out_json IS NOT NULL
  AND wikilinks_out_json != '[]'
ORDER BY rowid;
"""

_ITER_WIKILINK_SOURCES_SQL: Final[str] = """
SELECT chunk_id, note_id, note_rel_path, wikilinks_out_json
FROM chunk_lookup
WHERE wikilinks_out_json IS NOT NULL
  AND wikilinks_out_json != '[]'
ORDER BY chunk_rowid;
"""

_ITER_WIKILINK_SOURCES_LEGACY_SQL: Final[str] = f"""
SELECT chunk_id, note_id, note_rel_path, wikilinks_out_json
{_WIKILINK_SOURCE_FILTER_SQL}
ORDER BY rowid;
"""
"""The four fields a backlink scan reads, and none of the ten it does not.

The scan looks at a chunk's identity, its note and its outgoing links. Selecting
the whole row instead carried every chunk body through Python and turned each one
into a validated model, for rows the scan goes on to discard.
"""


def _chunks_by_ids_sql(count: int, *, indexed: bool = True) -> str:
    """Fetch, in one statement, the handful of chunks a backlink scan returns.

    Only the number of placeholders varies. The ids themselves are bound, never
    interpolated, so nothing a caller supplies reaches the statement text.
    """
    placeholders = ", ".join(["?"] * count)
    if indexed:
        return f"""
SELECT
{_QUALIFIED_CHUNK_COLUMNS_SQL}
FROM chunk_lookup
JOIN chunks_fts ON chunks_fts.rowid = chunk_lookup.chunk_rowid
WHERE chunk_lookup.chunk_id IN ({placeholders})
ORDER BY chunk_lookup.chunk_rowid;
"""  # noqa: S608
    return f"""
SELECT
{_CHUNK_COLUMNS_SQL}
FROM chunks_fts
WHERE chunk_id IN ({placeholders})
ORDER BY rowid;
"""  # noqa: S608


_LIST_INDEXED_NOTES_SQL: Final[str] = """
SELECT rel_path, note_id, content_hash
FROM notes
ORDER BY indexed_at ASC;
"""

_INDEXED_NOTE_SQL: Final[str] = """
SELECT note_id, content_hash
FROM notes
WHERE rel_path = ?;
"""

_GET_NOTE_REL_PATH_SQL: Final[str] = """
SELECT rel_path
FROM ulid_paths
WHERE note_id = ?
LIMIT 1;
"""

_GET_NOTE_ID_SQL: Final[str] = """
SELECT note_id
FROM ulid_paths
WHERE rel_path = ?
LIMIT 1;
"""

_NOTE_PATH_FILTER_SQL: Final[str] = """
FROM notes
WHERE tags_json IS NOT NULL
  AND sort_key IS NOT NULL
  AND (? IS NULL OR substr(rel_path, 1, length(?) + 1) = ? || '/')
  AND NOT EXISTS (
      SELECT 1
      FROM json_each(?) AS required
      WHERE NOT EXISTS (
          SELECT 1
          FROM json_each(notes.tags_json) AS actual
          WHERE actual.value = required.value
      )
  )
"""

_COUNT_NOTE_PATHS_SQL: Final[str] = f"SELECT COUNT(*) {_NOTE_PATH_FILTER_SQL};"


def _count_note_paths_sql(pair_count: int) -> str:
    """Count the filtered notes, narrowing by the frontmatter pair index."""
    return f"SELECT COUNT(*) {_NOTE_PATH_FILTER_SQL}{_SEARCH_FRONTMATTER_PAIR_SQL * pair_count};"


def _list_note_paths_sql(pair_count: int) -> str:
    """Page the filtered notes in SQL, narrowing by the frontmatter pair index.

    The schema comment on ``note_frontmatter`` says the table exists so a frontmatter
    filter is an index lookup instead of a scan of every note. ``search`` honoured
    that and ``list_notes`` did not: it read every matching row with no LIMIT, decoded
    each note's frontmatter JSON in Python, and only then sliced the page, so the same
    filter cost wildly different amounts through the two tools.
    """
    return f"""
SELECT rel_path
{_NOTE_PATH_FILTER_SQL}{_SEARCH_FRONTMATTER_PAIR_SQL * pair_count}
ORDER BY sort_key COLLATE BINARY
LIMIT ? OFFSET ?;
"""


_LIST_NOTE_PATHS_SQL: Final[str] = f"""
SELECT rel_path
{_NOTE_PATH_FILTER_SQL}
ORDER BY sort_key COLLATE BINARY
LIMIT ? OFFSET ?;
"""

_LIST_FILTERABLE_NOTE_PATHS_SQL: Final[str] = f"""
SELECT rel_path, frontmatter_json
{_NOTE_PATH_FILTER_SQL}
ORDER BY sort_key COLLATE BINARY;
"""

_LIST_TAGGED_NOTES_SQL: Final[str] = """
SELECT rel_path, tags_json, frontmatter_json
FROM notes
WHERE tags_json IS NOT NULL
  AND sort_key IS NOT NULL
  AND EXISTS (
      SELECT 1
      FROM json_each(notes.tags_json) AS actual
      WHERE actual.value = ?
  )
ORDER BY sort_key COLLATE BINARY;
"""

_LIST_INDEXED_NOTES_WITH_MTIME_SQL: Final[str] = """
SELECT rel_path, note_id, content_hash, fs_mtime
FROM notes
ORDER BY indexed_at ASC;
"""

# Paths per ``IN (...)`` clause, well under SQLite's default bound-parameter limit.
_TITLE_LOOKUP_BATCH: Final[int] = 500

_LIST_TEMPORAL_METADATA_SQL: Final[str] = """
SELECT note_id, frontmatter_json, tags_json
FROM notes
ORDER BY indexed_at ASC;
"""

_RECORD_MTIME_SQL: Final[str] = "UPDATE notes SET fs_mtime = ? WHERE note_id = ?;"

_ITER_ALL_CHUNKS_SQL: Final[str] = """
SELECT
    chunk_id,
    note_id,
    note_rel_path,
    header_path,
    section_title,
    chunk_type,
    content,
    ordinal,
    content_hash,
    token_count,
    line_start,
    line_end,
    wikilinks_out_json,
    lang,
    rowid
FROM chunks_fts
WHERE rowid > ?
ORDER BY rowid
LIMIT ?;
"""


_EMPTY_JSON_LIST: Final[str] = "[]"
_FTS5_MODULE_MISSING: Final[str] = "no such module: fts5"
_FTS5_UNAVAILABLE_MESSAGE: Final[str] = (
    "This Python's SQLite was built without the FTS5 extension, which Datacron's "
    "index requires. Nothing in the package metadata can express a SQLite compile "
    "flag, so it is checked here. Use a Python whose sqlite3 reports ENABLE_FTS5 "
    "in pragma_compile_options: the python.org and Windows Store builds do, and so "
    "do the official Docker images; a self-compiled interpreter needs "
    "-DSQLITE_ENABLE_FTS5."
)


def _bulk_clock() -> float:
    """Return a monotonic timestamp, split out for deterministic tests."""
    return time.monotonic()


def is_index_damaged(exc: BaseException) -> bool:
    """Say whether SQLite reported the file itself as corrupt or as not a database.

    A lock or a refused access is not damage, and a rebuild cannot cure either. The
    code is an extended one (``SQLITE_CORRUPT_VTAB``), and some errors carry none.
    """
    code = getattr(exc, "sqlite_errorcode", None) or 0
    return isinstance(exc, sqlite3.DatabaseError) and (code & 0xFF) in {
        sqlite3.SQLITE_CORRUPT,
        sqlite3.SQLITE_NOTADB,
    }


def is_index_busy(exc: BaseException) -> bool:
    """Say whether another connection holds the file, which no rebuild would cure."""
    code = getattr(exc, "sqlite_errorcode", None) or 0
    return isinstance(exc, sqlite3.OperationalError) and (code & 0xFF) in {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    }


_REFUSED_ACCESS_CODES: Final[frozenset[int]] = frozenset(
    {
        sqlite3.SQLITE_PERM,
        sqlite3.SQLITE_NOMEM,
        sqlite3.SQLITE_READONLY,
        sqlite3.SQLITE_INTERRUPT,
        sqlite3.SQLITE_IOERR,
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_CANTOPEN,
    }
)
# Raised without a code by some paths, or by a SQLite that lacks the module.
_NOT_THE_FILE_MARKERS: Final[tuple[str, ...]] = ("is locked", "is busy", "no such module")


def is_index_unreadable(exc: BaseException) -> bool:
    """Say whether reading the index failed because of what the file holds.

    Wider than :func:`is_index_damaged`: some damage reaches Python with a generic
    code or none (a text that is not UTF-8, an unknown full-text format). Only for a
    read of the index, where nothing but the file can be at fault once a lock, a
    refused access and an empty file are set aside.
    """
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    if is_index_busy(exc) or is_index_without_tables(exc):
        return False
    if any(marker in str(exc) for marker in _NOT_THE_FILE_MARKERS):
        return False
    code = getattr(exc, "sqlite_errorcode", None) or 0
    return (code & 0xFF) not in _REFUSED_ACCESS_CODES


class IndexMetaError(ValueError):
    """Raised when a value the index keeps about itself no longer reads."""


def _meta_int(key: str, value: object) -> int:
    try:
        return int(str(value))
    except ValueError as exc:
        raise IndexMetaError(f"index_meta value {key!r} does not read: {value!r}") from exc


def is_index_without_tables(exc: BaseException) -> bool:
    """Say whether the file holds no index at all, as an empty one does."""
    return isinstance(exc, sqlite3.OperationalError) and "no such table" in str(exc)


class Fts5UnavailableError(RuntimeError):
    """Raised when the interpreter's SQLite cannot create an FTS5 table.

    FTS5 is a compile-time SQLite option, so it is a real requirement of this
    distribution that no Python metadata can declare. Without this, the install
    succeeded, the server started, and the first search failed with a bare
    ``no such module: fts5`` through an MCP tool response, which nothing
    connects to a missing build flag.
    """


@dataclass(frozen=True)
class _SearchScope:
    """Bound parameters narrowing one search to a subset of indexed notes.

    ``frontmatter_pairs`` is answered by the ``note_frontmatter`` index; ``note_ids_json``
    is the explicit allowlist computed in Python when that index is unavailable
    (a read-only legacy database).
    """

    folder: str | None
    tags_json: str
    frontmatter_pairs: tuple[tuple[str, str], ...] = ()
    note_ids_json: str | None = None


async def _commit_or_rollback(connection: aiosqlite.Connection) -> None:
    """Commit, or discard the transaction so the connection stays usable."""
    try:
        await connection.commit()
    except BaseException:
        await connection.rollback()
        raise


async def _merge_step(connection: aiosqlite.Connection, pages: int) -> int:
    """Run one FTS5 merge step in its own transaction; return the rows it changed.

    No busy timeout meanwhile: a step that waited for a reader would hold the writer.
    """
    async with connection.execute("PRAGMA busy_timeout;") as cursor:
        row = await cursor.fetchone()
    timeout_ms = 0 if row is None else int(row[0])
    before = connection.total_changes
    try:
        await connection.execute("PRAGMA busy_timeout = 0;")
        await connection.execute("BEGIN IMMEDIATE")
        await connection.execute(_MERGE_FTS_SQL, (pages,))
        await connection.commit()
    except BaseException:
        await connection.rollback()
        raise
    finally:
        await connection.execute(f"PRAGMA busy_timeout = {timeout_ms};")
    return connection.total_changes - before


async def _has_table(connection: aiosqlite.Connection, name: str) -> bool:
    async with connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?;", (name,)
    ) as cursor:
        return await cursor.fetchone() is not None


async def _has_context_column(connection: aiosqlite.Connection) -> bool:
    async with connection.execute("PRAGMA table_info(chunks_fts);") as cursor:
        rows = await cursor.fetchall()
    return any(str(row[1]) == _FTS_CONTEXT_COLUMN_NAME for row in rows)


@final
class SQLiteFTS5Store:
    """Persistent SQLite-backed implementation of the FTS5Store contract."""

    def __init__(
        self,
        term_map: Mapping[str, Sequence[str]] | None = None,
        *,
        archive_tags: Iterable[str] = DEFAULT_ARCHIVE_TAGS,
        lock_timeout_seconds: float | None = None,
    ) -> None:
        # ``None`` defers to the configured ``vault_lock_timeout_seconds`` when the
        # identity lock is first needed.
        self._lock_timeout_seconds = lock_timeout_seconds
        self._conn: aiosqlite.Connection | None = None
        self._db_path: Path | None = None
        self._read_only = False
        self._term_map = normalize_term_map(term_map or {})
        self._compiled_term_map: CompiledTermExpansion | None = (
            compile_term_map(self._term_map) if self._term_map else None
        )
        # The vault's archive tags decide TemporalMeta.archived; the caller passes the
        # ones its tag policy declares, so the index never carries a taxonomy of its own.
        self._archive_tags = frozenset(tag.casefold() for tag in archive_tags)
        self._temporal_metadata_cache: tuple[int, dict[str, TemporalMeta]] | None = None
        # ``None`` until the open index has been inspected for the ``context`` column
        # and the frontmatter pair table.
        self._context_indexed: bool | None = None
        self._frontmatter_indexed: bool | None = None
        self._chunk_lookup_indexed: bool | None = None
        self._write_lock = asyncio.Lock()
        # ``None`` outside a bulk scope, where each write commits on its own.
        self._bulk_commit_every: int | None = None
        self._bulk_transaction_open = False
        self._bulk_units = 0
        self._bulk_started = 0.0
        self._bulk_changed = False

    async def open(
        self,
        db_path: Path,
        *,
        read_only: bool = False,
        sidecar_writeback: bool = True,
    ) -> None:
        """Open SQLite normally or in certified read-only mode."""
        if self._conn is not None:
            return

        resolved_path = db_path.expanduser().resolve()
        if read_only:
            if not resolved_path.is_file():
                raise FileNotFoundError(
                    f"certified read-only mode requires a prebuilt index: {resolved_path}"
                )
            uri = read_only_uri(resolved_path)
            connection = await aiosqlite.connect(
                uri,
                uri=True,
                timeout=DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
            )
        else:
            resolved_path.parent.mkdir(parents=True, exist_ok=True)
            connection = await aiosqlite.connect(
                resolved_path,
                timeout=DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
            )

        connection.row_factory = sqlite3.Row
        self._conn = connection
        self._db_path = resolved_path
        self._read_only = read_only

        try:
            busy_timeout_ms = int(DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS * 1000)
            await connection.execute(f"PRAGMA busy_timeout = {busy_timeout_ms};")
            if read_only:
                await connection.execute("PRAGMA query_only = ON;")
            else:
                # Deleted rows are overwritten, not only unlinked: text removed from a
                # note must not stay readable in the file.
                await connection.execute("PRAGMA secure_delete = ON;")
                await self._ensure_schema(connection)
                await self._migrate_ulid_sidecar(
                    connection,
                    resolved_path,
                    writeback=sidecar_writeback,
                )
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """Close the database connection if one is open."""
        connection = self._conn
        self._conn = None
        self._read_only = False
        self._temporal_metadata_cache = None
        self._context_indexed = None
        self._frontmatter_indexed = None
        self._chunk_lookup_indexed = None
        if connection is not None:
            await connection.close()

    async def upsert_note(
        self, note: Note, chunks: list[Chunk], fs_mtime_ns: int | None = None
    ) -> None:
        """Insert or replace a note and all of its chunks in one transaction.

        ``fs_mtime_ns`` is the note file's ``st_mtime_ns`` at index time. It is
        stored so the read-repair can skip the read+hash of unchanged notes by
        comparing the filesystem mtime first (the ``content_hash`` stays the
        authority on any mtime change).
        """
        connection = self._require_connection()
        self._require_writable()
        _validate_chunks_belong_to_note(note, chunks)

        indexed_at = datetime.now(tz=UTC).isoformat()
        # The writer is reserved before identity ownership is read. Deferred
        # transactions can deadlock when independent clients both promote a shared lock.
        async with self._write_unit():
            async with connection.execute(
                "SELECT rel_path FROM notes WHERE note_id = ?", (note.id,)
            ) as cursor:
                owner = await cursor.fetchone()
            if owner is not None and owner[0] != note.rel_path:
                raise DuplicateNoteIdentityError(note.id, str(owner[0]), note.rel_path)
            await connection.execute(
                _DELETE_CHUNKS_FTS_BY_NOTE_OR_PATH_SQL,
                (note.id, note.rel_path),
            )
            await connection.execute(
                _DELETE_CHUNK_LOOKUP_BY_NOTE_OR_PATH_SQL,
                (note.id, note.rel_path),
            )
            # Order matters: the superseded identity is read from ``notes`` and must be
            # resolved before that row is deleted, or its pairs survive with no owner.
            await connection.execute(_DELETE_SUPERSEDED_FRONTMATTER_SQL, (note.rel_path, note.id))
            await connection.execute(
                "DELETE FROM notes WHERE rel_path = ? AND note_id != ?",
                (note.rel_path, note.id),
            )
            await connection.execute(_INSERT_NOTE_SQL, _note_row(note, indexed_at, fs_mtime_ns))
            await connection.execute(_DELETE_NOTE_FRONTMATTER_SQL, (note.id,))
            await connection.executemany(
                _INSERT_NOTE_FRONTMATTER_SQL,
                _frontmatter_pair_rows(note.id, _frontmatter_json(note.frontmatter)),
            )
            await connection.execute(
                "DELETE FROM ulid_paths WHERE rel_path = ? OR note_id = ?",
                (note.rel_path, note.id),
            )
            await connection.execute(
                "INSERT INTO ulid_paths(rel_path, note_id) VALUES (?, ?)",
                (note.rel_path, note.id),
            )
            if chunks:
                base_rowid = await _fetch_int(
                    connection,
                    "SELECT COALESCE(MAX(chunk_rowid), 0) FROM chunk_lookup;",
                )
                fts_rows = [
                    _chunk_row(
                        base_rowid + offset,
                        chunk,
                        _chunk_context(note.title, chunk.header_path),
                    )
                    for offset, chunk in enumerate(chunks, start=1)
                ]
                lookup_rows = [
                    _chunk_lookup_row(base_rowid + offset, chunk)
                    for offset, chunk in enumerate(chunks, start=1)
                ]
                await connection.executemany(_INSERT_CHUNK_SQL, fts_rows)
                await connection.executemany(_INSERT_CHUNK_LOOKUP_SQL, lookup_rows)
            self._bulk_changed = True

    @asynccontextmanager
    async def bulk_writes(self, *, commit_every: int = _BULK_COMMIT_NOTES) -> AsyncIterator[None]:
        """Group the per-note writes of one indexing pass into batched commits.

        ``upsert_note`` and ``delete_note`` each opened and committed their own
        transaction, so a pass over the vault paid one durable commit per note. A
        cold index of a vault is exactly that pass, and the commits dominated it.

        Inside this scope the writes share a transaction that commits every
        ``commit_every`` notes, after ``_BULK_COMMIT_SECONDS``, and once more on exit.
        A pass that visits notes without writing them calls
        :meth:`commit_bulk_if_due`, or the time bound would only hold while writing.
        Nothing weaker is promised: the
        index is derived from the vault, and a crash mid-pass leaves it missing the
        notes of the uncommitted batch, which the next pass indexes because their
        stored mtime is absent. Every batch that changes notes advances the index
        generation in its own transaction. What the scope does hold is the SQLite write lock,
        for a batch rather than for a note, so a concurrent datacron process waits
        longer; that is why the batch is bounded rather than the whole pass.
        """
        if self._bulk_commit_every is not None:
            raise RuntimeError("a bulk write scope is already open")
        if commit_every <= 0:
            raise ValueError("commit_every must be positive")
        connection = self._require_connection()
        self._require_writable()
        self._bulk_commit_every = commit_every
        self._bulk_transaction_open = False
        self._bulk_units = 0
        self._bulk_changed = False
        try:
            yield
        except BaseException:
            if self._bulk_transaction_open:
                await connection.rollback()
            raise
        else:
            if self._bulk_transaction_open:
                await self._commit_batch(connection)
        finally:
            self._bulk_commit_every = None
            self._bulk_transaction_open = False
            self._bulk_units = 0

    @asynccontextmanager
    async def _write_unit(self) -> AsyncIterator[None]:
        """Run one write so that no failure or cancellation leaves it open.

        A cancelled call still has its queued statement, ``BEGIN`` included, run by
        the connection thread, so the guard starts before ``BEGIN`` is awaited.
        """
        connection = self._require_connection()
        async with self._write_lock:
            try:
                await self._begin_write_unit(connection)
                yield
                await self._end_write_unit(connection)
            except BaseException:
                await self._abandon_write_unit(connection)
                raise

    async def _begin_write_unit(self, connection: aiosqlite.Connection) -> None:
        """Open the transaction one write needs, or join the batch already open."""
        if self._bulk_commit_every is None:
            # ``IMMEDIATE`` reserves the writer up front: a deferred transaction that
            # promotes a shared read lock deadlocks against another client doing the same.
            await connection.execute("BEGIN IMMEDIATE")
            return
        if not self._bulk_transaction_open:
            await connection.execute("BEGIN IMMEDIATE")
            self._bulk_transaction_open = True
            self._bulk_started = _bulk_clock()

    async def _end_write_unit(self, connection: aiosqlite.Connection) -> None:
        """Commit one write, or count it against the open batch."""
        if self._bulk_commit_every is None:
            await _commit_or_rollback(connection)
            return
        self._bulk_units += 1
        if self._bulk_units >= self._bulk_commit_every or self._bulk_due():
            await self._commit_batch_and_yield(connection)

    def _bulk_due(self) -> bool:
        return _bulk_clock() - self._bulk_started >= _BULK_COMMIT_SECONDS

    async def _commit_batch(self, connection: aiosqlite.Connection) -> None:
        try:
            if self._bulk_changed:
                # In the batch's own transaction: a crash after the commit must not
                # leave other processes trusting what they cached before it.
                await connection.execute(_BUMP_GENERATION_SQL)
            await connection.commit()
        except BaseException:
            await connection.rollback()
            raise
        finally:
            self._bulk_transaction_open = False
            self._bulk_units = 0
            self._bulk_changed = False

    async def _commit_batch_and_yield(self, connection: aiosqlite.Connection) -> None:
        await self._commit_batch(connection)
        await asyncio.sleep(_BULK_PEER_PAUSE_SECONDS)

    async def commit_bulk_if_due(self) -> None:
        """Commit the open batch when it has held the writer long enough."""
        if not self._bulk_transaction_open or not self._bulk_due():
            return
        connection = self._require_connection()
        async with self._write_lock:
            if self._bulk_transaction_open:
                await self._commit_batch_and_yield(connection)

    async def _abandon_write_unit(self, connection: aiosqlite.Connection) -> None:
        """Roll back after a failed write, discarding the rest of the batch with it.

        A batch is one transaction, so the writes already in it cannot be kept. They
        are redone by the next pass, which is why the scope promises no more than that.
        """
        self._bulk_transaction_open = False
        self._bulk_units = 0
        self._bulk_changed = False
        # Queued behind whatever is still running before the first suspension, so it
        # takes effect even if this call is cancelled again while waiting for it.
        await connection.rollback()

    async def record_mtime(self, note_id: str, fs_mtime_ns: int) -> None:
        """Update the stored filesystem mtime for ``note_id`` without re-chunking.

        Used by the read-repair when a note's mtime moved but its
        ``content_hash`` is unchanged: refreshing the stored mtime lets the next
        repair skip the read+hash. Without it, a touched-but-unchanged note
        would be re-read on every search forever.

        It goes through the same write unit as ``upsert_note``: inside a bulk scope it
        joins the open batch instead of committing on its own, which after a mass touch
        turned one batched commit into one durable commit per note, and left the scope
        believing a transaction was open when the commit had already closed it.
        """
        connection = self._require_connection()
        self._require_writable()
        async with self._write_unit():
            await connection.execute(_RECORD_MTIME_SQL, (fs_mtime_ns, note_id))

    async def delete_note(self, note_id: str, *, rel_path: str | None = None) -> bool:
        """Remove a note, its chunks, and its path mapping if present.

        With ``rel_path`` the note is removed only while it is still indexed there:
        another process may have indexed it at a new path since the caller looked.
        Returns whether the removal ran.
        """
        connection = self._require_connection()
        self._require_writable()

        async with self._write_unit():
            if rel_path is not None:
                async with connection.execute(
                    "SELECT 1 FROM notes WHERE note_id = ? AND rel_path = ?",
                    (note_id, rel_path),
                ) as cursor:
                    held = await cursor.fetchone() is not None
            else:
                held = True
            if held:
                await connection.execute(_DELETE_CHUNKS_FTS_BY_NOTE_SQL, (note_id,))
                await connection.execute(_DELETE_CHUNK_LOOKUP_BY_NOTE_SQL, (note_id,))
                await connection.execute("DELETE FROM notes WHERE note_id = ?", (note_id,))
                await connection.execute(_DELETE_NOTE_FRONTMATTER_SQL, (note_id,))
                await connection.execute("DELETE FROM ulid_paths WHERE note_id = ?", (note_id,))
            if held:
                self._bulk_changed = True
        return held

    async def purge_deleted_words(self) -> bool:
        """Make the full-text index forget the words of deleted rows.

        FTS5 keeps the terms of a deleted row until its segments are merged, so this
        merges them all, one short transaction per step, and leaves the generation
        alone. Returns ``False`` when another connection kept it from finishing. A
        full text that does not read ends it too, without failing the update that
        called: a search or a diagnosis is what reports that damage.
        """
        # Not the FTS5 'secure-delete' option: it makes writes 4 to 30 times slower
        # and changes the file format, which older SQLite versions cannot read.
        connection = self._require_connection()
        self._require_writable()
        if self._bulk_commit_every is not None:
            raise RuntimeError("cannot purge inside a bulk write scope")
        # A negative first step marks every segment for merging; the next ones do it.
        pages = -_PURGE_MERGE_PAGES
        stalled_since: float | None = None
        while True:
            try:
                async with self._write_lock:
                    changed = await _merge_step(connection, pages)
            except sqlite3.DatabaseError as exc:
                if is_index_unreadable(exc):
                    _LOGGER.warning("Full-text index not purged, it does not read: %s", exc)
                    return True
                if not is_index_busy(exc):
                    raise
                now = time.monotonic()
                stalled_since = now if stalled_since is None else stalled_since
                if now - stalled_since >= _PURGE_BUSY_SECONDS:
                    return False
                await asyncio.sleep(_PURGE_BUSY_PAUSE_SECONDS)
                continue
            if changed < _PURGE_IDLE_CHANGES:
                return True
            stalled_since = None
            pages = _PURGE_MERGE_PAGES
            # Outside the lock: a program waiting for the writer gets it here.
            await asyncio.sleep(_BULK_PEER_PAUSE_SECONDS)

    async def search(
        self,
        query: str,
        limit: int = DEFAULT_MAX_RESULT_COUNT,
        *,
        folder: str | None = None,
        tags: Sequence[str] | None = None,
        frontmatter: Mapping[str, str] | None = None,
    ) -> list[SearchResult]:
        """Run BM25 search over chunk content and heading context.

        ``folder``, ``tags`` and ``frontmatter`` narrow the searched notes with
        the same semantics as :meth:`list_note_paths`: folder prefix, every
        required tag present, and case-insensitive top-level frontmatter
        matches. Chunk text receives the content weight and the note title plus
        heading trail receive the context weight; a legacy index that predates
        the context column falls back to unweighted scoring until it is rebuilt.
        """
        if limit <= 0 or not query.strip():
            return []

        connection = self._require_connection()
        terms = _fts5_terms(query)
        if not terms:
            return []
        scope = await self._search_scope(
            connection, folder=folder, tags=tags, frontmatter=frontmatter
        )
        if scope is not None and scope.note_ids_json == _EMPTY_JSON_LIST:
            return []
        weighted = await self._is_context_indexed(connection)
        if self._compiled_term_map is not None:
            groups = expand_terms(terms, self._compiled_term_map)
            and_query = _join_fts5_groups(groups)
            fallback_terms = _flatten_fts5_groups(groups)
            allow_or_fallback = len(groups) > 1
        else:
            and_query = _join_fts5_terms(terms, operator=" ")
            fallback_terms = terms
            allow_or_fallback = len(terms) > 1
        and_rows = await _fetch_search_rows(
            connection, and_query, limit, weighted=weighted, scope=scope
        )
        ranked_rows = [(row, 0) for row in and_rows]
        if len(ranked_rows) < limit and allow_or_fallback:
            or_query = _join_fts5_terms(fallback_terms, operator=" OR ")
            seen_chunk_ids = {str(row["chunk_id"]) for row in and_rows}
            for row in await _fetch_search_rows(
                connection, or_query, limit, weighted=weighted, scope=scope
            ):
                chunk_id = str(row["chunk_id"])
                if chunk_id in seen_chunk_ids:
                    continue
                ranked_rows.append((row, 1))
                seen_chunk_ids.add(chunk_id)
                if len(ranked_rows) >= limit:
                    break

        results = []
        for row, tier in ranked_rows:
            snippet, context_source = _row_snippet(row)
            results.append(
                SearchResult(
                    chunk=_chunk_from_row(row),
                    score=-float(row["raw_score"]),
                    snippet=snippet,
                    redaction_source=context_source,
                    tier=tier,
                )
            )
        return results

    async def count_matches_by_note(
        self,
        query: str,
        note_ids: Sequence[str],
        *,
        folder: str | None = None,
        tags: Sequence[str] | None = None,
        frontmatter: Mapping[str, str] | None = None,
    ) -> dict[str, int]:
        """Return how many chunks of each named note match ``query``, ignoring any limit.

        :meth:`search` truncates to a bounded window, so counting the rows it returned
        under-reports a note with more matching sections than the window holds. This
        answers that question directly, under the same scope and the same AND/OR tiers.
        """
        wanted = [str(note_id) for note_id in dict.fromkeys(note_ids) if note_id]
        terms = _fts5_terms(query)
        if not wanted or not terms:
            return {}

        connection = self._require_connection()
        scope = await self._search_scope(
            connection, folder=folder, tags=tags, frontmatter=frontmatter
        )
        if scope is not None and scope.note_ids_json == _EMPTY_JSON_LIST:
            return {}
        if self._compiled_term_map is not None:
            groups = expand_terms(terms, self._compiled_term_map)
            and_query = _join_fts5_groups(groups)
            fallback_terms = _flatten_fts5_groups(groups)
            allow_or_fallback = len(groups) > 1
        else:
            and_query = _join_fts5_terms(terms, operator=" ")
            fallback_terms = terms
            allow_or_fallback = len(terms) > 1

        counts = await _fetch_note_match_counts(connection, and_query, wanted, scope)
        missing = [note_id for note_id in wanted if note_id not in counts]
        if missing and allow_or_fallback:
            or_query = _join_fts5_terms(fallback_terms, operator=" OR ")
            counts.update(await _fetch_note_match_counts(connection, or_query, missing, scope))
        return counts

    async def matching_chunks_by_note(
        self, query: str, note_ids: Sequence[str]
    ) -> dict[str, set[str]]:
        """Return, per named note, the chunks whose own text matches ``query``.

        :meth:`count_matches_by_note` also counts a chunk whose note title or heading
        trail matches. This one reads the body alone, under the same AND/OR tiers.
        """
        wanted = [str(note_id) for note_id in dict.fromkeys(note_ids) if note_id]
        terms = _fts5_terms(query)
        if not wanted or not terms:
            return {}
        if self._compiled_term_map is not None:
            groups = expand_terms(terms, self._compiled_term_map)
            and_query = _join_fts5_groups(groups)
            fallback_terms = _flatten_fts5_groups(groups)
            allow_or_fallback = len(groups) > 1
        else:
            and_query = _join_fts5_terms(terms, operator=" ")
            fallback_terms = terms
            allow_or_fallback = len(terms) > 1

        connection = self._require_connection()
        found: dict[str, set[str]] = {}
        tiers = [and_query]
        if allow_or_fallback:
            tiers.append(_join_fts5_terms(fallback_terms, operator=" OR "))
        for tier in tiers:
            missing = [note_id for note_id in wanted if note_id not in found]
            if not missing:
                break
            async with connection.execute(
                _CONTENT_MATCH_SQL, (f"content : ({tier})", json.dumps(missing))
            ) as cursor:
                rows = cast("list[sqlite3.Row]", await cursor.fetchall())
            for row in rows:
                found.setdefault(str(row["note_id"]), set()).add(str(row["chunk_id"]))
        return found

    async def get_chunk(self, chunk_id: str) -> Chunk | None:
        """Return one chunk by ID, or ``None`` if absent."""
        connection = self._require_connection()
        sql = (
            _GET_CHUNK_SQL
            if await self._is_chunk_lookup_indexed(connection)
            else _GET_CHUNK_LEGACY_SQL
        )
        async with connection.execute(sql, (chunk_id,)) as cursor:
            row = await cursor.fetchone()
        return _chunk_from_row(row) if row is not None else None

    async def list_chunks_for_note(self, note_id: str) -> list[Chunk]:
        """Return chunks for ``note_id`` in insertion/document order."""
        connection = self._require_connection()
        sql = (
            _LIST_CHUNKS_FOR_NOTE_SQL
            if await self._is_chunk_lookup_indexed(connection)
            else _LIST_CHUNKS_FOR_NOTE_LEGACY_SQL
        )
        async with connection.execute(sql, (note_id,)) as cursor:
            rows = cast("list[sqlite3.Row]", await cursor.fetchall())
        return [_chunk_from_row(row) for row in rows]

    async def list_chunks_with_wikilinks(self) -> list[Chunk]:
        """Return all chunks whose indexed wikilink list is non-empty."""
        connection = self._require_connection()
        sql = (
            _LIST_CHUNKS_WITH_WIKILINKS_SQL
            if await self._is_chunk_lookup_indexed(connection)
            else _LIST_CHUNKS_WITH_WIKILINKS_LEGACY_SQL
        )
        async with connection.execute(sql) as cursor:
            rows = cast("list[sqlite3.Row]", await cursor.fetchall())
        return [_chunk_from_row(row) for row in rows]

    async def iter_wikilink_sources(self) -> AsyncIterator[WikilinkSource]:
        """Stream the identity and outgoing links of every chunk that has any.

        A backlink scan reads these four fields, decides, and keeps at most a page of
        chunks. Handing it whole chunks meant every chunk body in the vault crossed
        into Python and became a validated model before the scan could reject it, and
        the list was complete before the first one was examined, so stopping early
        saved nothing. Streaming lets the scan stop, and the rows it never reaches
        cost nothing at all.
        """
        connection = self._require_connection()
        sql = (
            _ITER_WIKILINK_SOURCES_SQL
            if await self._is_chunk_lookup_indexed(connection)
            else _ITER_WIKILINK_SOURCES_LEGACY_SQL
        )
        async with connection.execute(sql) as cursor:
            async for row in cursor:
                yield WikilinkSource(
                    chunk_id=str(row["chunk_id"]),
                    note_id=str(row["note_id"]),
                    note_rel_path=str(row["note_rel_path"]),
                    wikilinks_out=tuple(_wikilinks_from_json(row["wikilinks_out_json"])),
                )

    async def chunks_by_ids(self, chunk_ids: Sequence[str]) -> dict[str, Chunk]:
        """Return the named chunks whole, keyed by id, in one statement.

        The backlink scan needs complete chunks for the page it returns, because the
        protection pass compares each one against the note as it is on disk right now.
        It needs them for that page only, which is why they are fetched here rather
        than built for every candidate the scan looked at.
        """
        if not chunk_ids:
            return {}
        connection = self._require_connection()
        indexed = await self._is_chunk_lookup_indexed(connection)
        async with connection.execute(
            _chunks_by_ids_sql(len(chunk_ids), indexed=indexed), tuple(chunk_ids)
        ) as cursor:
            rows = cast("list[sqlite3.Row]", await cursor.fetchall())
        chunks = (_chunk_from_row(row) for row in rows)
        return {chunk.chunk_id: chunk for chunk in chunks}

    async def get_note_rel_path(self, note_id: str) -> str | None:
        """Return the indexed vault-relative path for ``note_id``, if present."""
        connection = self._require_connection()
        async with connection.execute(_GET_NOTE_REL_PATH_SQL, (note_id,)) as cursor:
            row = await cursor.fetchone()
        return None if row is None else str(row[0])

    async def get_note_id(self, rel_path: str) -> str | None:
        """Return the indexed note ID for ``rel_path``, if present."""
        connection = self._require_connection()
        async with connection.execute(_GET_NOTE_ID_SQL, (rel_path,)) as cursor:
            row = await cursor.fetchone()
        return None if row is None else str(row[0])

    async def list_note_paths(
        self,
        *,
        folder: str | None,
        tags: list[str],
        frontmatter: dict[str, str] | None = None,
        limit: int,
        offset: int,
    ) -> tuple[list[str], int]:
        """Return one filtered path page in filesystem discovery order."""
        if limit <= 0:
            raise ValueError("limit must be positive")
        if offset < 0:
            raise ValueError("offset must be non-negative")

        connection = self._require_connection()
        async with connection.execute("PRAGMA table_info(notes);") as cursor:
            columns = {str(row[1]) for row in await cursor.fetchall()}
        if not {"tags_json", "sort_key"} <= columns:
            raise RuntimeError("Indexed note discovery columns are unavailable.")
        normalized_folder = folder.rstrip("/") if folder else None
        required_tags = normalize_tag_filter(tags)
        parameters = (
            normalized_folder,
            normalized_folder,
            normalized_folder,
            json.dumps(required_tags, ensure_ascii=False),
        )
        if frontmatter and await self._is_frontmatter_indexed(connection):
            pairs = tuple(
                item
                for key, value in frontmatter.items()
                for item in (key.casefold(), value.casefold())
            )
            pair_count = len(frontmatter)
            async with connection.execute(
                _count_note_paths_sql(pair_count), (*parameters, *pairs)
            ) as cursor:
                count_row = await cursor.fetchone()
            total = 0 if count_row is None else int(count_row[0])
            async with connection.execute(
                _list_note_paths_sql(pair_count), (*parameters, *pairs, limit, offset)
            ) as cursor:
                page = [str(row["rel_path"]) for row in await cursor.fetchall()]
            return page, total

        if frontmatter:
            # Legacy fallback: an index that predates the pair table has to be filtered
            # in Python, which is what the whole branch above exists to avoid.
            async with connection.execute(
                _LIST_FILTERABLE_NOTE_PATHS_SQL,
                parameters,
            ) as cursor:
                rows = await cursor.fetchall()
            matching_paths: list[str] = []
            for row in rows:
                metadata_raw = json.loads(str(row["frontmatter_json"]))
                metadata = (
                    cast("dict[str, object]", metadata_raw)
                    if isinstance(metadata_raw, dict)
                    else {}
                )
                if matches_frontmatter_filter(metadata, frontmatter):
                    matching_paths.append(str(row["rel_path"]))
            total = len(matching_paths)
            start = min(offset, total)
            return matching_paths[start : start + limit], total

        async with connection.execute(_COUNT_NOTE_PATHS_SQL, parameters) as cursor:
            count_row = await cursor.fetchone()
        total = 0 if count_row is None else int(count_row[0])
        start = min(offset, total)
        async with connection.execute(
            _LIST_NOTE_PATHS_SQL,
            (*parameters, limit, start),
        ) as cursor:
            rows = await cursor.fetchall()
        return [str(row[0]) for row in rows], total

    async def list_tagged_notes(self, tag: str) -> list[tuple[str, list[str], dict[str, object]]]:
        """Return ``(rel_path, tags, frontmatter)`` of every indexed note carrying ``tag``.

        One query, no note read: the tags and the frontmatter come from the columns
        the index already keeps, so a subject of several hundred notes costs one scan
        of the notes table instead of one file read per note.
        """
        normalized = normalize_tag_filter([tag])
        if not normalized:
            return []
        connection = self._require_connection()
        async with connection.execute(_LIST_TAGGED_NOTES_SQL, (normalized[0],)) as cursor:
            rows = cast("list[sqlite3.Row]", await cursor.fetchall())
        tagged: list[tuple[str, list[str], dict[str, object]]] = []
        for row in rows:
            tags_raw = json.loads(str(row["tags_json"]))
            metadata_raw = json.loads(str(row["frontmatter_json"]))
            tags = [str(item) for item in tags_raw] if isinstance(tags_raw, list) else []
            metadata = (
                cast("dict[str, object]", metadata_raw) if isinstance(metadata_raw, dict) else {}
            )
            tagged.append((str(row["rel_path"]), tags, metadata))
        return tagged

    async def list_indexed_notes(self) -> dict[str, tuple[str, str]]:
        """Return ``rel_path -> (note_id, content_hash)`` for the current index."""
        connection = self._require_connection()
        async with connection.execute(_LIST_INDEXED_NOTES_SQL) as cursor:
            rows = cast("list[sqlite3.Row]", await cursor.fetchall())
        return {
            str(row["rel_path"]): (str(row["note_id"]), str(row["content_hash"])) for row in rows
        }

    async def indexed_note(self, rel_path: str) -> tuple[str, str] | None:
        """Return ``(note_id, content_hash)`` for one indexed note, or None.

        Following a search hit into its section is the documented way an agent
        reads a chunk, and it needed one row: the whole notes table was read
        and turned into a dictionary of the entire vault so that exactly one
        key could be taken out of it.
        """
        connection = self._require_connection()
        async with connection.execute(_INDEXED_NOTE_SQL, (rel_path,)) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return str(row["note_id"]), str(row["content_hash"])

    async def list_indexed_notes_with_mtime(self) -> dict[str, tuple[str, str, int | None]]:
        """Return ``rel_path -> (note_id, content_hash, fs_mtime_ns)`` for the index.

        ``fs_mtime_ns`` is ``None`` for rows indexed before the mtime column
        existed; callers must treat ``None`` as "always re-read" (never skip).
        """
        connection = self._require_connection()
        async with connection.execute(_LIST_INDEXED_NOTES_WITH_MTIME_SQL) as cursor:
            rows = cast("list[sqlite3.Row]", await cursor.fetchall())
        return {
            str(row["rel_path"]): (
                str(row["note_id"]),
                str(row["content_hash"]),
                None if row["fs_mtime"] is None else int(row["fs_mtime"]),
            )
            for row in rows
        }

    async def note_titles(self, rel_paths: Sequence[str]) -> dict[str, str]:
        """Return ``rel_path -> title`` for the given indexed notes.

        One bounded query per batch of paths and no note read, so a response that
        names a few notes can label them without opening each file. A path the
        index does not hold is simply absent from the result.
        """
        connection = self._require_connection()
        titles: dict[str, str] = {}
        unique = list(dict.fromkeys(rel_paths))
        for start in range(0, len(unique), _TITLE_LOOKUP_BATCH):
            batch = unique[start : start + _TITLE_LOOKUP_BATCH]
            placeholders = ",".join("?" for _ in batch)
            query = f"SELECT rel_path, title FROM notes WHERE rel_path IN ({placeholders});"  # noqa: S608
            async with connection.execute(query, batch) as cursor:
                rows = cast("list[sqlite3.Row]", await cursor.fetchall())
            titles.update({str(row["rel_path"]): str(row["title"]) for row in rows})
        return titles

    async def note_freshness_metadata(
        self, note_ids: Sequence[str]
    ) -> dict[str, tuple[list[str], dict[str, object]]]:
        """Return ``note_id -> (tags, frontmatter)`` for the given indexed notes."""
        connection = self._require_connection()
        metadata: dict[str, tuple[list[str], dict[str, object]]] = {}
        unique = list(dict.fromkeys(note_ids))
        for start in range(0, len(unique), _TITLE_LOOKUP_BATCH):
            batch = unique[start : start + _TITLE_LOOKUP_BATCH]
            placeholders = ",".join("?" for _ in batch)
            query = (
                "SELECT note_id, tags_json, frontmatter_json "
                "FROM notes WHERE note_id IN (" + placeholders + ");"
            )
            async with connection.execute(query, batch) as cursor:
                rows = cast("list[sqlite3.Row]", await cursor.fetchall())
            for row in rows:
                fm_raw = (
                    json.loads(str(row["frontmatter_json"]))
                    if row["frontmatter_json"] is not None
                    else {}
                )
                fm = cast("dict[str, object]", fm_raw) if isinstance(fm_raw, dict) else {}
                if row["tags_json"] is not None:
                    tags_raw = json.loads(str(row["tags_json"]))
                    tags = [str(item) for item in tags_raw] if isinstance(tags_raw, list) else []
                else:
                    tags = extract_tags(fm, "")
                metadata[str(row["note_id"])] = (tags, fm)
        return metadata

    async def list_temporal_metadata(self) -> dict[str, TemporalMeta]:
        """Return explicit retrieval lifecycle metadata keyed by note_id."""
        generation = await self.get_generation()
        cached = self._temporal_metadata_cache
        if generation != 0 and cached is not None and cached[0] == generation:
            return cached[1]

        connection = self._require_connection()
        async with connection.execute(_LIST_TEMPORAL_METADATA_SQL) as cursor:
            rows = cast("list[sqlite3.Row]", await cursor.fetchall())
        metadata = {
            str(row["note_id"]): _temporal_meta_from_frontmatter(
                row["frontmatter_json"], self._archive_tags, tags_json=row["tags_json"]
            )
            for row in rows
        }
        if generation != 0:
            self._temporal_metadata_cache = (generation, metadata)
        return metadata

    async def get_generation(self) -> int:
        """Return zero for legacy indexes, otherwise the completed generation."""
        connection = self._require_connection()
        try:
            async with connection.execute(
                "SELECT value FROM index_meta WHERE key = 'generation';"
            ) as cursor:
                row = await cursor.fetchone()
        except sqlite3.OperationalError:
            return 0
        return _meta_int("generation", row[0]) if row is not None else 0

    async def set_generation(self, generation: int) -> None:
        """Set the generation seed on a writable offline index."""
        if generation < 0:
            raise ValueError("generation must be non-negative")
        self._require_connection()
        self._require_writable()
        await self._write_meta("generation", str(generation))

    async def get_chunker_version(self) -> int | None:
        """Return the chunker version that wrote the index, ``None`` when unrecorded."""
        connection = self._require_connection()
        try:
            async with connection.execute(
                "SELECT value FROM index_meta WHERE key = ?;", (_CHUNKER_VERSION_KEY,)
            ) as cursor:
                row = await cursor.fetchone()
        except sqlite3.OperationalError:
            return None
        return _meta_int(_CHUNKER_VERSION_KEY, row[0]) if row is not None else None

    async def set_chunker_version(self, version: int) -> None:
        """Record the chunker version every indexed note is now chunked with."""
        self._require_connection()
        self._require_writable()
        await self._write_meta(_CHUNKER_VERSION_KEY, str(version))

    async def _write_meta(self, key: str, value: str) -> None:
        """Write one ``index_meta`` row, inside the open batch when there is one."""
        connection = self._require_connection()
        async with self._write_unit():
            await connection.execute(_UPSERT_META_SQL, (key, value))

    async def increment_generation(self) -> int:
        """Advance the generation in one statement, so no number is ever reused."""
        connection = self._require_connection()
        self._require_writable()
        async with self._write_unit():
            await connection.execute(_BUMP_GENERATION_SQL)
            return await _fetch_int(connection, _SELECT_GENERATION_SQL)

    async def iter_all_chunks(self) -> AsyncIterator[Chunk]:
        """Stream all indexed chunks in insertion/document order.

        The rows are fetched in bounded keyset pages and each page's cursor is closed
        before any chunk is yielded. A consumer that awaits between chunks, such as the
        regex fallback handing batches to a worker thread, used to keep one read cursor
        open for its whole scan, and with it the shared lock that made a writer in
        another Datacron process fail with "database is locked" after its busy timeout.
        Between pages no lock is held, so the scan is not a snapshot: a note re-indexed
        mid-scan gets new, higher rowids and its chunks would come round again. A chunk
        id already yielded is skipped, so the same chunk never appears twice; a chunk
        the re-index renamed (its section moved or was retitled) can still appear in
        both its old and its new form.
        """
        connection = self._require_connection()
        after_rowid = 0
        seen: set[str] = set()
        while True:
            async with connection.execute(
                _ITER_ALL_CHUNKS_SQL, (after_rowid, _ITER_CHUNKS_PAGE_ROWS)
            ) as cursor:
                rows = list(await cursor.fetchall())
            if not rows:
                return
            after_rowid = int(rows[-1]["rowid"])
            for row in rows:
                chunk_id = str(row["chunk_id"])
                if chunk_id in seen:
                    continue
                seen.add(chunk_id)
                yield _chunk_from_row(row)
            if len(rows) < _ITER_CHUNKS_PAGE_ROWS:
                return

    async def stats(self) -> IndexStats:
        """Return aggregate index statistics."""
        connection = self._require_connection()
        db_path = self._require_db_path()

        note_count = await _fetch_int(connection, "SELECT COUNT(*) FROM notes;")
        chunk_count = await _fetch_int(connection, "SELECT COUNT(*) FROM chunks_fts;")
        last_indexed_raw = await _fetch_optional_str(
            connection,
            "SELECT MAX(indexed_at) FROM notes;",
        )
        last_indexed_at = (
            datetime.fromisoformat(last_indexed_raw) if last_indexed_raw is not None else None
        )
        db_size_bytes = db_path.stat().st_size if db_path.exists() else 0
        generation = await self.get_generation()

        return IndexStats(
            note_count=note_count,
            chunk_count=chunk_count,
            generation=generation,
            last_indexed_at=last_indexed_at,
            db_size_bytes=db_size_bytes,
            db_path=db_path,
        )

    async def _ensure_schema(self, connection: aiosqlite.Connection) -> None:
        await connection.execute(_CREATE_NOTES_SQL)
        try:
            await connection.execute(_CREATE_CHUNKS_FTS_SQL)
        except sqlite3.OperationalError as error:
            if _FTS5_MODULE_MISSING not in str(error).casefold():
                raise
            raise Fts5UnavailableError(_FTS5_UNAVAILABLE_MESSAGE) from error
        await connection.execute(_CREATE_ULID_PATHS_SQL)
        await connection.execute(_CREATE_INDEX_META_SQL)
        await connection.execute(_CREATE_NOTE_FRONTMATTER_SQL)
        await connection.execute(_CREATE_NOTE_FRONTMATTER_INDEX_SQL)
        await connection.execute(_CREATE_NOTE_FRONTMATTER_NOTE_INDEX_SQL)
        await connection.execute(_CREATE_CHUNK_LOOKUP_SQL)
        await connection.execute(_CREATE_CHUNK_LOOKUP_NOTE_INDEX_SQL)
        await connection.execute(_CREATE_CHUNK_LOOKUP_PATH_INDEX_SQL)
        await connection.execute(_CREATE_CHUNK_LOOKUP_WIKILINKS_INDEX_SQL)
        await connection.execute(
            "INSERT OR IGNORE INTO index_meta(key, value) VALUES ('generation', '0');"
        )
        await self._migrate_notes_columns(connection)
        await self._migrate_chunk_context(connection)
        # The repairs below exist for rows an earlier release wrote, and cost a
        # pass over the whole index. One probe decides for all, and the stamp is
        # written once afterwards so each repair sees what the previous saw.
        if await self._has_rows_from_an_earlier_release(connection):
            await self._rebuild_frontmatter_pairs(connection)
            await self._repair_missing_context(connection)
            await self._rebuild_chunk_lookup(connection)
            await connection.execute(_STAMP_WRITER_VERSION_SQL, (_INDEX_WRITER_VERSION,))
        await connection.commit()
        self._context_indexed = True
        self._frontmatter_indexed = True
        self._chunk_lookup_indexed = True

    async def _migrate_chunk_context(self, connection: aiosqlite.Connection) -> None:
        """Add the indexed ``context`` column to a legacy ``chunks_fts`` table.

        FTS5 virtual tables cannot be altered in place, so the legacy table is
        renamed, recreated with the new column, and refilled from its own rows
        joined with the indexed note titles. Chunk identities, hashes and
        ordinals are copied verbatim; only the searchable context is new. The
        copy runs inside the caller's transaction and is idempotent.
        """
        if await _has_context_column(connection):
            return
        started = time.perf_counter()
        _LOGGER.info("Migrating chunks_fts to the context-indexed schema")
        await connection.execute(f"ALTER TABLE chunks_fts RENAME TO {_LEGACY_CHUNKS_TABLE};")
        await connection.execute(_CREATE_CHUNKS_FTS_SQL)
        cursor = await connection.execute(
            _MIGRATE_CHUNK_CONTEXT_SQL, {"sep": CHUNK_CONTEXT_SEPARATOR}
        )
        migrated_rows = cursor.rowcount
        await connection.execute(f"DROP TABLE {_LEGACY_CHUNKS_TABLE};")
        await connection.execute("DELETE FROM chunk_lookup;")
        await connection.execute(_REBUILD_CHUNK_LOOKUP_SQL)
        _LOGGER.info(
            "Migrated %d chunks to the context-indexed schema in %.0f ms",
            migrated_rows,
            (time.perf_counter() - started) * 1000.0,
        )

    async def _is_context_indexed(self, connection: aiosqlite.Connection) -> bool:
        if self._context_indexed is None:
            self._context_indexed = await _has_context_column(connection)
            if not self._context_indexed:
                _LOGGER.warning(
                    "Index predates the context column; scoring stays unweighted until rebuilt"
                )
        return self._context_indexed

    async def _is_chunk_lookup_indexed(self, connection: aiosqlite.Connection) -> bool:
        if self._chunk_lookup_indexed is None:
            self._chunk_lookup_indexed = await _has_table(connection, _CHUNK_LOOKUP_TABLE)
        return self._chunk_lookup_indexed

    async def _rebuild_chunk_lookup(self, connection: aiosqlite.Connection) -> None:
        await connection.execute("DELETE FROM chunk_lookup;")
        await connection.execute(_REBUILD_CHUNK_LOOKUP_SQL)

    async def _search_scope(
        self,
        connection: aiosqlite.Connection,
        *,
        folder: str | None,
        tags: Sequence[str] | None,
        frontmatter: Mapping[str, str] | None,
    ) -> _SearchScope | None:
        """Translate list-style filters into bound search parameters, or ``None``."""
        normalized_folder = folder.rstrip("/") if folder else None
        required_tags = normalize_tag_filter(tags)
        if not normalized_folder and not required_tags and not frontmatter:
            return None
        frontmatter_pairs: tuple[tuple[str, str], ...] = ()
        note_ids_json: str | None = None
        if frontmatter and await self._is_frontmatter_indexed(connection):
            frontmatter_pairs = tuple(
                (key.casefold(), value.casefold()) for key, value in frontmatter.items()
            )
        elif frontmatter:
            async with connection.execute(_LIST_NOTE_FRONTMATTER_SQL) as cursor:
                rows = await cursor.fetchall()
            allowed: list[str] = []
            for row in rows:
                metadata_raw = json.loads(str(row["frontmatter_json"]))
                metadata = (
                    cast("dict[str, object]", metadata_raw)
                    if isinstance(metadata_raw, dict)
                    else {}
                )
                if matches_frontmatter_filter(metadata, frontmatter):
                    allowed.append(str(row["note_id"]))
            note_ids_json = json.dumps(allowed)
        return _SearchScope(
            folder=normalized_folder or None,
            tags_json=json.dumps(required_tags, ensure_ascii=False),
            frontmatter_pairs=frontmatter_pairs,
            note_ids_json=note_ids_json,
        )

    async def _is_frontmatter_indexed(self, connection: aiosqlite.Connection) -> bool:
        if self._frontmatter_indexed is None:
            self._frontmatter_indexed = await _has_table(connection, _NOTE_FRONTMATTER_TABLE)
            if not self._frontmatter_indexed:
                _LOGGER.warning(
                    "Index predates the frontmatter pair table; filters scan note metadata"
                )
        return self._frontmatter_indexed

    async def _has_rows_from_an_earlier_release(self, connection: aiosqlite.Connection) -> bool:
        """Report whether any indexed note was written before the current release.

        The two repairs this gates are derived-data rebuilds over the whole index, and
        they exist only for rows an earlier release wrote. They deliberately carried no
        one-shot marker, because a release predating the derived data cannot clear one,
        and the next upgrade would then skip the repair forever and leave the same
        documented filter answered differently by ``search_text`` and ``list_notes``.

        The stamp on each row is not that kind of marker. An earlier release does not
        name ``writer_version`` in its INSERT, so the rows it writes take the column
        default and this probe sees them, which is the evidence the repairs needed and
        never had. The index on the column turns the probe into a seek.

        A pair table that is empty while notes exist also counts, and is checked
        separately: the table can be gone while every row is current, because
        ``_ensure_schema`` recreates it empty before this runs. A vault whose notes all
        carry frontmatter that yields no pair is then rebuilt on every open, which
        costs a scan of ``notes`` and no insert, rather than being answered wrongly.
        """
        async with connection.execute(_PROBE_STALE_WRITER_SQL, (_INDEX_WRITER_VERSION,)) as cursor:
            if await cursor.fetchone() is not None:
                return True
        async with connection.execute(_PROBE_DERIVED_DATA_ABSENT_SQL) as cursor:
            return await cursor.fetchone() is not None

    async def _rebuild_frontmatter_pairs(self, connection: aiosqlite.Connection) -> None:
        """Rebuild ``note_frontmatter`` from the indexed metadata of every note.

        Runs only behind :meth:`_has_rows_from_an_earlier_release`. ``upsert_note``
        maintains the pairs of every note it writes, so the only rows this can repair
        are those an earlier release left without them.
        """
        started = time.perf_counter()
        await connection.execute("DELETE FROM note_frontmatter;")
        async with connection.execute("SELECT note_id, frontmatter_json FROM notes;") as cursor:
            rows = list(await cursor.fetchall())
        pair_rows = [
            pair
            for row in rows
            for pair in _frontmatter_pair_rows(str(row["note_id"]), str(row["frontmatter_json"]))
        ]
        await connection.executemany(_INSERT_NOTE_FRONTMATTER_SQL, pair_rows)
        _LOGGER.info(
            "Rebuilt %d frontmatter pairs for %d notes in %.0f ms",
            len(pair_rows),
            len(rows),
            (time.perf_counter() - started) * 1000.0,
        )

    async def _repair_missing_context(self, connection: aiosqlite.Connection) -> None:
        """Refill the context column of chunks written by a release that predates it.

        ``_migrate_chunk_context`` returns early once the column exists, so a downgrade
        that writes notes through the older release would otherwise leave those chunks
        permanently unweighted with no signal anywhere.
        """
        async with connection.execute(_PROBE_MISSING_CONTEXT_SQL) as cursor:
            if await cursor.fetchone() is None:
                return
        started = time.perf_counter()
        cursor = await connection.execute(
            _REPAIR_CHUNK_CONTEXT_SQL, {"sep": CHUNK_CONTEXT_SEPARATOR}
        )
        _LOGGER.info(
            "Repaired the context of %d chunks in %.0f ms",
            cursor.rowcount,
            (time.perf_counter() - started) * 1000.0,
        )

    def _require_writable(self) -> None:
        if self._read_only:
            raise PermissionError("read-only index refuses mutation")

    async def _migrate_notes_columns(self, connection: aiosqlite.Connection) -> None:
        """Add columns introduced after the initial ``notes`` schema (idempotent).

        Databases created before ``fs_mtime`` existed keep working: the column
        is added with NULL values, which callers treat as "always re-read".
        Discovery metadata is reconstructed from the indexed frontmatter and
        chunks, so upgrading does not require a filesystem-wide note read.
        Nested keys using the legacy slash separator are recalculated once;
        their existing tag JSON is preserved.
        """
        async with connection.execute("PRAGMA table_info(notes);") as cursor:
            rows = await cursor.fetchall()
        columns = {str(row[1]) for row in rows}
        if "fs_mtime" not in columns:
            await connection.execute("ALTER TABLE notes ADD COLUMN fs_mtime INTEGER;")
        if "tags_json" not in columns:
            await connection.execute("ALTER TABLE notes ADD COLUMN tags_json TEXT;")
        if "sort_key" not in columns:
            await connection.execute("ALTER TABLE notes ADD COLUMN sort_key TEXT;")
        if "writer_version" not in columns:
            await connection.execute(
                "ALTER TABLE notes ADD COLUMN writer_version INTEGER NOT NULL DEFAULT 0;"
            )
        await connection.execute(_CREATE_NOTES_WRITER_VERSION_INDEX_SQL)

        async with connection.execute(
            "SELECT note_id, rel_path, frontmatter_json, tags_json FROM notes "
            "WHERE tags_json IS NULL OR sort_key IS NULL "
            "OR (instr(rel_path, '/') > 0 AND instr(sort_key, char(0)) = 0);"
        ) as cursor:
            unprepared = await cursor.fetchall()
        for row in unprepared:
            tags_json = row["tags_json"]
            if tags_json is None:
                metadata_raw = json.loads(str(row["frontmatter_json"]))
                metadata = metadata_raw if isinstance(metadata_raw, dict) else {}
                async with connection.execute(
                    "SELECT content FROM chunks_fts WHERE note_id = ? ORDER BY rowid;",
                    (str(row["note_id"]),),
                ) as cursor:
                    chunk_rows = await cursor.fetchall()
                indexed_body = "\n".join(str(chunk[0]) for chunk in chunk_rows)
                tags_json = json.dumps(extract_tags(metadata, indexed_body), ensure_ascii=False)
            await connection.execute(
                "UPDATE notes SET tags_json = ?, sort_key = ? WHERE note_id = ?;",
                (
                    str(tags_json),
                    _vault_order_key(str(row["rel_path"])),
                    str(row["note_id"]),
                ),
            )

    async def _migrate_ulid_sidecar(
        self,
        connection: aiosqlite.Connection,
        db_path: Path,
        *,
        writeback: bool,
    ) -> None:
        sidecar_dir = db_path.parent.parent
        ulids_path = sidecar_dir / ULID_SIDECAR_FILENAME
        migrated_path = sidecar_dir / MIGRATED_ULID_SIDECAR_FILENAME

        source_path = ulids_path if ulids_path.exists() else migrated_path
        if not source_path.exists():
            return

        try:
            mappings = await asyncio.to_thread(read_ulid_mappings, source_path)
        except ValueError as exc:
            # The identity file, not the index: a rebuild would fail on it too.
            raise IdentitySidecarError(f"ULID sidecar {source_path} is damaged: {exc}") from exc
        rows = list(mappings.items())
        await connection.executemany(
            "INSERT OR IGNORE INTO ulid_paths(rel_path, note_id) VALUES (?, ?)",
            rows,
        )
        await connection.commit()
        if writeback and (not ulids_path.exists() or not migrated_path.exists()):
            lock_timeout = (
                self._lock_timeout_seconds
                if self._lock_timeout_seconds is not None
                else get_settings().vault_lock_timeout_seconds
            )

            def _persist_migrated_sidecars() -> None:
                lock = (
                    hold_advisory_lock(
                        sidecar_dir,
                        key=IDENTITY_LOCK_KEY,
                        timeout_seconds=lock_timeout,
                    )
                    if sidecar_dir.name.casefold() == SIDECAR_DIR_NAME.casefold()
                    else nullcontext()
                )
                with lock:
                    if has_pending_batch_receipt(sidecar_dir):
                        return
                    if not ulids_path.exists():
                        _write_ulid_mappings(ulids_path, mappings)
                    if not migrated_path.exists():
                        _write_ulid_mappings(migrated_path, mappings)

            try:
                await asyncio.to_thread(_persist_migrated_sidecars)
            except VaultLockBusyError:
                # The sidecars are a bootstrap cache of what the index now holds:
                # a later open writes them, and the import above already succeeded.
                _LOGGER.info(
                    "ULID sidecar write-back skipped: identity lock is busy (%s)", sidecar_dir
                )
        _LOGGER.info("Imported %s ULID mappings from JsonIdStore", len(rows))

    def _require_connection(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("SQLiteFTS5Store is not open.")
        return self._conn

    def _require_db_path(self) -> Path:
        if self._db_path is None:
            raise RuntimeError("SQLiteFTS5Store is not open.")
        return self._db_path


async def _fetch_search_rows(
    connection: aiosqlite.Connection,
    fts_query: str,
    limit: int,
    *,
    weighted: bool,
    scope: _SearchScope | None,
) -> list[sqlite3.Row]:
    pair_count = 0 if scope is None else len(scope.frontmatter_pairs)
    sql = _search_sql(weighted=weighted, scoped=scope is not None, pair_count=pair_count)
    parameters: tuple[object, ...] = (
        (fts_query, limit) if scope is None else (fts_query, *_scope_parameters(scope), limit)
    )
    async with connection.execute(sql, parameters) as cursor:
        return cast("list[sqlite3.Row]", await cursor.fetchall())


def _scope_parameters(scope: _SearchScope) -> tuple[object, ...]:
    return (
        scope.folder,
        scope.folder,
        scope.folder,
        scope.tags_json,
        scope.note_ids_json,
        scope.note_ids_json,
        *(item for pair in scope.frontmatter_pairs for item in pair),
    )


async def _fetch_note_match_counts(
    connection: aiosqlite.Connection,
    fts_query: str,
    note_ids: list[str],
    scope: _SearchScope | None,
) -> dict[str, int]:
    pair_count = 0 if scope is None else len(scope.frontmatter_pairs)
    sql = _count_by_note_sql(scoped=scope is not None, pair_count=pair_count)
    wanted = json.dumps(note_ids)
    parameters: tuple[object, ...] = (
        (fts_query, wanted) if scope is None else (fts_query, *_scope_parameters(scope), wanted)
    )
    async with connection.execute(sql, parameters) as cursor:
        rows = cast("list[sqlite3.Row]", await cursor.fetchall())
    return {str(row["note_id"]): int(row["matches"]) for row in rows}


def _frontmatter_json(frontmatter: Mapping[str, object]) -> str:
    return json.dumps(frontmatter, sort_keys=True, ensure_ascii=False, default=_json_default)


def _frontmatter_pair_rows(note_id: str, frontmatter_json: str) -> list[tuple[str, str, str]]:
    """Derive the filter pairs of one note from its SERIALIZED frontmatter.

    Every other consumer of the filter rule reads the JSON round trip: ``list_notes`` and
    the read-only fallback both match against the decoded metadata, where a YAML timestamp
    has already become its ISO string. Deriving the pairs from the live Python objects
    instead would index ``str(datetime)``, whose separator is a space, and the two tools
    would disagree on the same vault.
    """
    decoded = json.loads(frontmatter_json)
    metadata = cast("dict[str, object]", decoded) if isinstance(decoded, dict) else {}
    return [(note_id, key, value) for key, value in frontmatter_filter_pairs(metadata)]


def _chunk_context(note_title: str, header_path: str) -> str:
    """Return the searchable context of one chunk: note title plus heading trail.

    The heading trail starts at the note's H1, and a note's title is usually resolved from
    that same H1, so joining them naively writes the title twice into a column weighted
    above the body. That inflates term frequency for exactly the notes whose H1 restates
    their frontmatter title, which is a ranking advantage bought by an artifact.
    """
    if not header_path or header_path == note_title:
        return note_title
    if header_path.startswith(f"{note_title}{CHUNK_CONTEXT_SEPARATOR}"):
        return header_path
    return f"{note_title}{CHUNK_CONTEXT_SEPARATOR}{header_path}"


def _fts5_terms(query: str) -> list[str]:
    """Return the query's terms, without those the unicode61 tokenizer reads as nothing.

    ``\\w`` admits the underscore, which unicode61 treats as a separator: a term made
    of underscores only became an empty phrase that no row matches, so every query
    holding one lost its AND tier and returned only tier 1 results.
    """
    return [
        term for term in _FTS5_TERM_PATTERN.findall(query) if term.strip(_FTS5_SEPARATOR_WORD_CHARS)
    ]


def fts5_query_terms(query: str) -> list[str]:
    """Return the terms :meth:`SQLiteFTS5Store.search` would match for ``query``."""
    return _fts5_terms(query)


def _join_fts5_terms(terms: list[str], *, operator: str) -> str:
    return operator.join(_quote_fts5_term(term) for term in terms)


def _join_fts5_groups(groups: list[list[str]]) -> str:
    query_parts: list[str] = []
    for group in groups:
        if len(group) == 1:
            query_parts.append(_quote_fts5_term(group[0]))
            continue
        query_parts.append(f"({_join_fts5_terms(group, operator=' OR ')})")
    return " AND ".join(query_parts)


def _flatten_fts5_groups(groups: list[list[str]]) -> list[str]:
    flattened: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for term in group:
            key = term.lower()
            if key in seen:
                continue
            flattened.append(term)
            seen.add(key)
    return flattened


def _quote_fts5_term(term: str) -> str:
    return f'"{term.replace(chr(34), chr(34) * 2)}"'


def _validate_chunks_belong_to_note(note: Note, chunks: list[Chunk]) -> None:
    for chunk in chunks:
        if chunk.note_id != note.id:
            raise ValueError(
                f"Chunk {chunk.chunk_id!r} belongs to note {chunk.note_id!r}, not {note.id!r}."
            )


def _note_row(
    note: Note, indexed_at: str, fs_mtime_ns: int | None
) -> tuple[str, str, str, str, str, str, str, str, int | None, str, str, int]:
    return (
        note.id,
        note.rel_path,
        note.title,
        _frontmatter_json(note.frontmatter),
        note.content_hash,
        note.created.isoformat(),
        note.updated.isoformat(),
        indexed_at,
        fs_mtime_ns,
        json.dumps(note.tags, ensure_ascii=False),
        _vault_order_key(note.rel_path),
        _INDEX_WRITER_VERSION,
    )


def _vault_order_key(rel_path: str) -> str:
    """Encode the reader's files-before-subdirectories traversal order.

    NUL separates path components so an exact directory name sorts before
    prefix siblings such as ``proj-x`` and ``proj.old``.
    """
    parts = rel_path.split("/")
    return "\x00".join(
        f"{'0' if index == len(parts) - 1 else '1'}{part}" for index, part in enumerate(parts)
    )


def _chunk_row(
    rowid: int,
    chunk: Chunk,
    context: str,
) -> tuple[
    int,
    str,
    str,
    str,
    str,
    str | None,
    str,
    str,
    int,
    str,
    int,
    int,
    int,
    str,
    str | None,
    str,
]:
    return (
        rowid,
        chunk.chunk_id,
        chunk.note_id,
        chunk.note_rel_path,
        chunk.header_path,
        chunk.section_title,
        chunk.chunk_type.value,
        chunk.content,
        chunk.ordinal,
        chunk.content_hash,
        chunk.token_count,
        chunk.line_start,
        chunk.line_end,
        json.dumps(chunk.wikilinks_out, ensure_ascii=False),
        chunk.lang,
        context,
    )


def _chunk_lookup_row(
    rowid: int,
    chunk: Chunk,
) -> tuple[int, str, str, str, str]:
    return (
        rowid,
        chunk.chunk_id,
        chunk.note_id,
        chunk.note_rel_path,
        json.dumps(chunk.wikilinks_out, ensure_ascii=False),
    )


def _chunk_from_row(row: sqlite3.Row) -> Chunk:
    return Chunk(
        chunk_id=str(row["chunk_id"]),
        note_id=str(row["note_id"]),
        note_rel_path=str(row["note_rel_path"]),
        header_path=str(row["header_path"]),
        section_title=_optional_str(row["section_title"]),
        chunk_type=ChunkType(str(row["chunk_type"])),
        content=str(row["content"]),
        ordinal=int(row["ordinal"]),
        content_hash=str(row["content_hash"]),
        token_count=int(row["token_count"]),
        line_start=int(row["line_start"]),
        line_end=int(row["line_end"]),
        wikilinks_out=_wikilinks_from_json(row["wikilinks_out_json"]),
        lang=_optional_str(row["lang"]),
    )


def _wikilinks_from_json(value: Any) -> list[str]:
    if value is None:
        return []
    parsed = json.loads(str(value))
    if not isinstance(parsed, list):
        raise ValueError("Stored wikilinks_out_json is not a JSON array.")
    return [str(item) for item in parsed]


def _temporal_meta_from_frontmatter(
    value: Any, archive_tags: frozenset[str], *, tags_json: Any = None
) -> TemporalMeta:
    """Read a note's retrieval lifecycle from its stored frontmatter and tags.

    The archive tags are matched against the note's normalised tags, the ``tags_json``
    column written from ``Note.tags``: that is the set ``extract_tags`` produces, with
    the ``#`` prefix dropped, the case folded and the inline body tags included, and
    the one the library and the planner read. Re-reading the raw frontmatter list
    missed ``#meta/archive``, a body tag and a delimited string. A legacy row with no
    stored tags falls back to extracting them from the frontmatter.
    """
    if value is None:
        return TemporalMeta(confidence=None, supersedes=[])
    parsed = json.loads(str(value))
    if not isinstance(parsed, dict):
        raise ValueError("Stored frontmatter_json is not a JSON object.")
    stored_tags = json.loads(str(tags_json)) if tags_json is not None else None
    note_tags = (
        coerce_string_list(stored_tags)
        if isinstance(stored_tags, list)
        else extract_tags(parsed, "")
    )
    status = str(parsed.get("status", "")).casefold()
    return TemporalMeta(
        confidence=_optional_str(parsed.get("confidence")),
        supersedes=coerce_string_list(parsed.get("supersedes"), split_delimited=False),
        valid_from=_optional_str(parsed.get("valid_from")),
        invalid_at=_optional_str(parsed.get("invalid_at")),
        invalidated_by=_optional_str(parsed.get("invalidated_by")),
        archived=is_archived_note(parsed, note_tags, archive_tags),
        status=status or None,
    )


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    result = str(value)
    return result if result else None


def _json_default(value: object) -> str:
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _write_ulid_mappings(path: Path, mappings: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(mappings, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    atomic_durable_write(path, serialized.encode("utf-8"))


async def _fetch_int(connection: aiosqlite.Connection, sql: str) -> int:
    async with connection.execute(sql) as cursor:
        row = await cursor.fetchone()
    if row is None:
        return 0
    return int(row[0])


async def _fetch_optional_str(connection: aiosqlite.Connection, sql: str) -> str | None:
    async with connection.execute(sql) as cursor:
        row = await cursor.fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


# Structural conformance check for mypy.
from datacron.core.protocols import FTS5Store as _FTS5StoreProtocol  # noqa: E402


def _conformance_check(_: _FTS5StoreProtocol) -> None:
    """Mypy structural conformance: SQLiteFTS5Store must satisfy FTS5Store Protocol."""


_conformance_check(SQLiteFTS5Store())
