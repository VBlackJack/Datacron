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
"""Parent-aware retrieval protection and rendered result budgets."""

from __future__ import annotations

import json
import re
from bisect import bisect_left
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Final

from datacron.core.config import TOKEN_ESTIMATE_CHARS_PER_TOKEN, ULID_LENGTH
from datacron.core.hashing import hash_text
from datacron.core.logger import get_logger
from datacron.core.markdown_headings import MarkdownHeading, markdown_headings, split_markdown_lines
from datacron.core.markdown_sections import heading_ancestry
from datacron.core.models import Chunk, Note, SearchResult
from datacron.core.paths import PathConfinementError
from datacron.core.scope import NoteAdmissionError
from datacron.core.security import (
    REDACTED,
    REDACTION_TIMEOUT_WITHHELD,
    SecretRedactor,
    SourceFragmentRedactor,
)
from datacron.indexing.chunker import content_line_offset
from datacron.mcp.sandbox import VAULT_CONTENT_CLOSE

if TYPE_CHECKING:
    from collections.abc import Iterator

    from datacron.mcp.server import DatacronApp

_LOGGER = get_logger(__name__)

# '@' cannot occur in a heading slug, keeping aliases disjoint from stored IDs.
OPAQUE_CHUNK_PATTERN = re.compile(
    rf"^([0-9A-HJKMNP-TV-Z]{{{ULID_LENGTH}}})::@redacted-[0-9a-f]{{64}}::0000$"
)
SEARCH_INDEX_STALE_CODE: Final[str] = "search_index_stale"


def opaque_chunk_id(chunk: Chunk) -> str:
    """Return a deterministic, content-free retrieval alias for a stored chunk."""
    return f"{chunk.note_id}::@redacted-{hash_text(chunk.chunk_id)}::0000"


class _ChunkProtector:
    """Per-note state for protecting the heading ancestry of any of its chunks.

    Built once per note by :func:`_chunk_protector`; :meth:`protect` then costs
    one bisection per chunk, so a caller that returns a few chunks of a large
    note does not pay for the others.

    ``markdown_headings`` yields headings in document order, taken from the
    top-level blocks of one parse, so their start lines strictly increase. That
    is what lets the last heading starting before a chunk be found by bisection
    and match the first-heading-at-or-after scan it replaces.
    """

    def __init__(
        self,
        headings: list[MarkdownHeading],
        offset: int,
        unsafe: set[int],
    ) -> None:
        self._starts = [item.start for item in headings]
        self._offset = offset
        trails = heading_ancestry(headings)
        # Whether any heading of the trail ending at each heading is unsafe.
        self._ancestor_unsafe = [any(item.start in unsafe for item in trail) for trail in trails]

    def protect(self, chunk: Chunk) -> Chunk:
        """Return ``chunk``, or a copy with an opaque identity and redacted metadata."""
        # The chunk's ancestry is the trail of the last heading that starts before it.
        last = bisect_left(self._starts, chunk.line_start - self._offset) - 1
        if last < 0 or not self._ancestor_unsafe[last]:
            return chunk
        return chunk.model_copy(
            update={
                "chunk_id": opaque_chunk_id(chunk),
                "header_path": REDACTED,
                "section_title": REDACTED if chunk.section_title is not None else None,
            }
        )


def _chunk_protector(
    app: DatacronApp,
    note: Note,
    headings: list[MarkdownHeading] | None,
    *,
    redactor: SourceFragmentRedactor | None = None,
) -> _ChunkProtector | None:
    """Return the note's protector, or None when no chunk of it needs protection.

    ``redactor`` is an already-bound fragment redactor over ``note.raw_content``;
    a caller that holds one shares it so each pattern scans the note once.
    """
    if not app.secret_redactor.retrieval_enabled(app.settings):
        return None
    if app.redaction_memo.is_clean(app.secret_redactor, note.raw_content):
        return None
    if headings is None:
        headings = markdown_headings(split_markdown_lines(note.content))
    offset = content_line_offset(note)
    if redactor is None:
        redactor = app.secret_redactor.fragment_redactor(note.raw_content)
    unsafe = {
        item.start
        for item in headings
        if redactor.redact(item.text, offset + item.start + 1, offset + item.end) != item.text
    }
    return _ChunkProtector(headings, offset, unsafe)


def protect_chunk_metadata(
    app: DatacronApp,
    note: Note,
    chunks: list[Chunk],
    *,
    headings: list[MarkdownHeading] | None = None,
) -> list[Chunk]:
    """Protect heading ancestry before exporting text or its derived slug identifiers.

    Stored chunks and hashes remain unchanged. An opaque alias can be resolved
    against the indexed parent without disclosing the original heading slug.
    ``headings`` lets a caller that already parsed the note share that parse.
    """
    protector = _chunk_protector(app, note, headings)
    if protector is None:
        return chunks
    return [protector.protect(chunk) for chunk in chunks]


def protect_note_title(
    app: DatacronApp, note: Note, *, headings: list[MarkdownHeading] | None = None
) -> str:
    """Protect a title derived from a heading inside a context-sensitive secret.

    ``headings`` lets a caller that already parsed the note share that parse. When given,
    it must be the full heading parse of ``note.content`` (the title memo key does not
    include it).
    """
    secret_redactor = app.secret_redactor
    if not secret_redactor.retrieval_enabled(app.settings):
        return note.title

    def compute() -> tuple[str, bool]:
        verdict = app.redaction_memo.clean_verdict(secret_redactor, note.raw_content)
        if verdict:
            # No heading of a clean note can hide a context-sensitive secret; the title
            # itself may still come from a filename, so it keeps its own redaction.
            return _redact_title(secret_redactor, note.title, complete=True)
        complete = verdict is not None
        parsed = headings
        if parsed is None:
            parsed = markdown_headings(split_markdown_lines(note.content))
        offset = content_line_offset(note)
        redactor = secret_redactor.fragment_redactor(note.raw_content)
        for item in parsed:
            if (
                item.text == note.title
                and redactor.redact(item.text, offset + item.start + 1, offset + item.end)
                != item.text
            ):
                return REDACTED, complete and not redactor.timed_out
        return _redact_title(
            secret_redactor, note.title, complete=complete and not redactor.timed_out
        )

    return app.redaction_memo.protected_title(
        secret_redactor, note.raw_content, note.content, note.title, compute
    )


def _redact_title(redactor: SecretRedactor, title: str, *, complete: bool) -> tuple[str, bool]:
    """Redact ``title``; the pair's flag is False when any timeout shaped the result."""
    redacted = redactor.try_redact_text(title)
    if redacted is None:
        return REDACTION_TIMEOUT_WITHHELD, False
    return redacted, complete


class SearchIndexStaleError(ValueError):
    """Every hit of a read came from notes that changed on disk since indexing."""

    code: Final[str] = SEARCH_INDEX_STALE_CODE


async def _read_parent(
    app: DatacronApp, path: str, *, unusable: set[str], locked: set[str]
) -> Note | None:
    """Read the parent note of a hit, or record in which set it could not be served."""
    try:
        return await app.vault_reader.read_note(app.scope.authorize_note_rel_path(path))
    except (ValueError, FileNotFoundError, NoteAdmissionError) as exc:
        # The note was re-saved in a legacy encoding, removed, or given
        # frontmatter the reader refuses (a ValueError, such as a date out
        # of range), after it was indexed. Its chunks describe bytes the
        # file no longer holds, so they are dropped rather than failing the
        # whole search until the next sweep removes them from the index.
        _LOGGER.warning("Dropping search results of unreadable note %s: %s", path, exc)
        unusable.add(path)
        app.repair_state.stale_note_paths.add(path)
    except PathConfinementError:
        raise
    except OSError as exc:
        _LOGGER.warning("Dropping search results of locked note %s: %s", path, exc)
        locked.add(path)
    return None


_LOCKED_NOTES: ContextVar[set[str] | None] = ContextVar("datacron_locked_notes", default=None)


@contextmanager
def collect_locked_notes() -> Iterator[set[str]]:
    """Collect the paths :func:`protect_results` could not open inside this scope."""
    found: set[str] = set()
    token = _LOCKED_NOTES.set(found)
    try:
        yield found
    finally:
        _LOCKED_NOTES.reset(token)


async def protect_results(app: DatacronApp, results: list[SearchResult]) -> list[SearchResult]:
    """Load each admitted parent once; never redact stale chunks against new bytes.

    Per parent, the chunk list comes from the retrieval memo (keyed by the note's
    bytes, so an edited note is chunked again), the fragment redactor scans the
    note once per pattern for all its hits, and the per-note protection state is
    built once and applied to the returned chunks only, not to every chunk.

    A hit whose chunk no longer matches its note on disk is dropped, not served and
    not allowed to fail the others: one note edited outside Datacron inside the
    repair throttle window used to turn every search that ranked it into an internal
    error. Its path is recorded so the next repair sweeps at once. Only when every
    hit was dropped that way does the read fail, with a typed, retryable refusal.

    A parent the system refuses to open, such as a file another program holds
    locked, is not stale: its hits are dropped and its path is reported to
    :func:`collect_locked_notes`.
    """
    if not results or not app.secret_redactor.retrieval_enabled(app.settings):
        return results
    parents: dict[str, Note] = {}
    live_chunks: dict[str, dict[str, Chunk]] = {}
    protectors: dict[str, _ChunkProtector | None] = {}
    redactors: dict[str, SourceFragmentRedactor] = {}
    unusable: set[str] = set()
    locked: set[str] = set()
    stale_hits = 0
    protected = []
    for result in results:
        chunk = result.chunk
        path = chunk.note_rel_path
        if path in locked:
            continue
        if path in unusable:
            stale_hits += 1
            continue
        if path not in parents:
            note = await _read_parent(app, path, unusable=unusable, locked=locked)
            if note is None:
                stale_hits += path in unusable
                continue
            parents[path] = note
            live_chunks[path] = {
                item.chunk_id: item for item in app.chunk_memo.chunks(app.chunker, parents[path])
            }
            redactors[path] = app.secret_redactor.fragment_redactor(parents[path].raw_content)
            protectors[path] = _chunk_protector(app, parents[path], None, redactor=redactors[path])
        # Compare the actual returned chunk, not a later index metadata snapshot:
        # another request may have reindexed between search and this read. A
        # read-only index may still serve independently unchanged live chunks.
        if live_chunks[path].get(chunk.chunk_id) != chunk:
            app.repair_state.stale_note_paths.add(path)
            stale_hits += 1
            continue
        safe = redactors[path].redact(chunk.content, chunk.line_start, chunk.line_end)
        protector = protectors[path]
        safe_result = result.model_copy(
            update={"chunk": chunk if protector is None else protector.protect(chunk)}
        )
        if safe != chunk.content or safe_result.chunk != chunk:
            safe_result = safe_result.model_copy(
                update={
                    "snippet": safe,
                    "redaction_source": safe,
                    "chunk": safe_result.chunk.model_copy(update={"content": safe}),
                }
            )
        protected.append(safe_result)
    if not protected and stale_hits:
        raise SearchIndexStaleError(
            "every match came from notes changed since they were indexed; retry, "
            "the next read refreshes them"
            if app.write_policy.writes_allowed
            else "every match came from notes changed since they were indexed; "
            "run `datacron index` to refresh a read-only index"
        )
    collector = _LOCKED_NOTES.get()
    if collector is not None:
        collector.update(locked)
    if stale_hits:
        _LOGGER.info("Dropped %d stale search result(s) pending index repair", stale_hits)
    return protected


def bound_results(
    results: list[dict[str, Any]], max_tokens: int
) -> tuple[list[dict[str, Any]], bool]:
    """Bound serialized results, including escaping, metadata and sandbox envelopes.

    The outer tool envelope/query is not charged to the result budget. If even a
    result's metadata cannot fit, return fewer results with explicit truncation.
    """
    maximum = max_tokens * TOKEN_ESTIMATE_CHARS_PER_TOKEN
    kept: list[dict[str, Any]] = []
    truncated = False
    for row in results:
        if _rendered_size([*kept, row]) <= maximum:
            kept.append(row)
            continue
        snippet = row["snippet"]
        # Split only the envelope we constructed, never untrusted delimiters.
        opening, notice, body = snippet.split("\n", 2)
        content = body.rsplit("\n", 1)[0]
        left, right = 0, len(content)
        best: dict[str, Any] | None = None
        while left <= right:
            length = (left + right) // 2
            candidate = dict(row)
            candidate["snippet"] = "\n".join(
                [opening, notice, _excerpt(content, length), VAULT_CONTENT_CLOSE]
            )
            if _rendered_size([*kept, candidate]) <= maximum:
                best = candidate
                left = length + 1
            else:
                right = length - 1
        if best is not None:
            kept.append(best)
        truncated = True
        break
    return kept, truncated


def _rendered_size(results: list[dict[str, Any]]) -> int:
    return len(json.dumps(results, ensure_ascii=True, indent=2))


def _excerpt(content: str, length: int) -> str:
    """Retain the first highlighted match, including a match at a long line's end."""
    match = content.find("**")
    start = max(0, match - length // 2) if match >= 0 else 0
    start = min(start, max(0, len(content) - length))
    return content[start : start + length]
