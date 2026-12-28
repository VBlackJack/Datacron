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
"""Materialized :class:`typing.Protocol` types for the Datacron contracts.

This module is the executable mirror of the service contracts. It exists so
that consumers can type-annotate their Protocol parameters and so that concrete
implementations can declare conformance via a one-line structural check (see
``core/vault.py`` for the pattern).

Importing a Protocol does not pull in the concrete implementation -- that
is the whole point. ``mcp/tools.py`` can depend on
:class:`ASTChunker` for typing while the runtime wiring lives in
``cli.py`` (the only module allowed to import across all layers).

If the contract evolves, update the canonical contract first, then update this
module to match, then bump the amendment row in the frozen-status table.
Silent drift between this module and the contract breaks consumers.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from datacron.core.config import DEFAULT_MAX_RESULT_COUNT
from datacron.core.models import (
    Chunk,
    EvalPipeline,
    EvalQuestion,
    EvalReport,
    EvalTransport,
    IndexStats,
    Note,
    SearchResult,
    Wikilink,
    WikilinkSource,
)
from datacron.core.operation_log import OperationContext, OperationRecord
from datacron.core.recovery import (
    BlockedOperation,
    RecoveryRepairAction,
    RecoveryRepairResult,
)
from datacron.core.temporal import TemporalMeta

if TYPE_CHECKING:
    from datacron.mcp.server import DatacronApp

__all__ = [
    "ASTChunker",
    "EvalHarness",
    "FTS5Store",
    "RipgrepWrapper",
    "VaultReader",
    "VaultWriter",
    "WikilinksExtractor",
]


@runtime_checkable
class ASTChunker(Protocol):
    """Parses a Markdown :class:`Note` into :class:`Chunk` instances.

    Implementation: ``src/datacron/indexing/chunker.py``
    (``MarkdownChunker``). See contracts section 2.1 for required behavior:
    heading-bounded splits, atomic code/table/list/quote blocks,
    deterministic ordering, ``chunk_id`` format per section 1.3.
    """

    def chunk(self, note: Note) -> list[Chunk]:
        """Return all chunks for the given Note, in document order."""
        ...


@runtime_checkable
class WikilinksExtractor(Protocol):
    """Extracts :class:`Wikilink` references from a :class:`Chunk`.

    Implementation: ``src/datacron/indexing/wikilinks.py``. Recognizes
    ``[[target]]``, ``[[target|display]]``, ``[[target#header]]``,
    ``[[target#^block]]``. Returns one Wikilink per occurrence (duplicates
    allowed within a chunk). Does NOT resolve targets to note IDs --
    callers use :meth:`VaultReader.resolve_alias` for that.
    """

    def extract(self, chunk: Chunk) -> list[Wikilink]:
        """Return all wikilinks found in the chunk's content."""
        ...


@runtime_checkable
class FTS5Store(Protocol):
    """SQLite FTS5 storage for chunks + BM25 search.

    Implementation: ``src/datacron/indexing/fts5_store.py``. The store
    lives at ``{vault_root}/.datacron/index/datacron.db``. See
    contracts section 2.3 for transaction semantics and snippet format.
    """

    async def open(self, db_path: Path, *, read_only: bool = False) -> None:
        """Open the database, optionally without any writable SQLite sidecar."""
        ...

    async def close(self) -> None:
        """Close the database. Idempotent."""
        ...

    def bulk_writes(self, *, commit_every: int = ...) -> AbstractAsyncContextManager[None]:
        """Group the per-note writes of one pass into batched durable commits.

        Outside this scope every write commits on its own, which is the right
        boundary for a single tool call and the wrong one for a pass over the vault.
        """
        ...

    async def commit_bulk_if_due(self) -> None:
        """Commit an open bulk batch that has held the writer long enough."""
        ...

    async def upsert_note(
        self, note: Note, chunks: list[Chunk], fs_mtime_ns: int | None = None
    ) -> None:
        """Insert or update a Note and its Chunks atomically.

        Replaces all chunks for ``note.id``. ``fs_mtime_ns`` is the note file's
        ``st_mtime_ns`` at index time, stored for the read-repair mtime gate.
        """
        ...

    async def delete_note(self, note_id: str, *, rel_path: str | None = None) -> bool:
        """Remove a Note and all its Chunks. No error if absent.

        With ``rel_path`` the Note is removed only while it is still indexed there.
        Returns whether the removal ran.
        """
        ...

    async def record_mtime(self, note_id: str, fs_mtime_ns: int) -> None:
        """Update only the stored filesystem mtime for ``note_id``.

        Lets the read-repair refresh the mtime of a note whose content is
        unchanged but whose mtime moved, so the next repair can skip it.
        """
        ...

    async def search(
        self,
        query: str,
        limit: int = DEFAULT_MAX_RESULT_COUNT,
        *,
        folder: str | None = None,
        tags: Sequence[str] | None = None,
        frontmatter: Mapping[str, str] | None = None,
    ) -> list[SearchResult]:
        """BM25 search over chunk content and heading context.

        ``folder``, ``tags`` and ``frontmatter`` narrow the searched notes with
        the ``list_note_paths`` semantics. Empty results = empty list, never
        ``None``. Snippets must highlight matched terms with ``**term**`` markers.
        """
        ...

    async def count_matches_by_note(
        self,
        query: str,
        note_ids: Sequence[str],
        *,
        folder: str | None = None,
        tags: Sequence[str] | None = None,
        frontmatter: Mapping[str, str] | None = None,
    ) -> dict[str, int]:
        """Return matching chunk counts per note, unbounded by any result limit.

        Notes with no match are absent from the mapping rather than mapped to zero.
        """
        ...

    async def matching_chunks_by_note(
        self, query: str, note_ids: Sequence[str]
    ) -> dict[str, set[str]]:
        """Return, per note, the chunks whose own text matches ``query``.

        A note title or heading trail that matches does not count. Notes with no such
        chunk are absent from the mapping.
        """
        ...

    async def get_chunk(self, chunk_id: str) -> Chunk | None:
        """Lookup a single chunk by id, or ``None`` if absent."""
        ...

    async def list_chunks_for_note(self, note_id: str) -> list[Chunk]:
        """Return all chunks for a note in ordinal order."""
        ...

    def iter_wikilink_sources(self) -> AsyncIterator[WikilinkSource]:
        """Stream the identity and outgoing links of every chunk that has any.

        A backlink scan reads those four fields per candidate and keeps at most a
        page. Whole chunks make it pay for every chunk body in the vault before it
        can reject the first candidate.
        """
        ...

    async def chunks_by_ids(self, chunk_ids: Sequence[str]) -> dict[str, Chunk]:
        """Return the named chunks whole, keyed by id, in one statement."""
        ...

    async def list_chunks_with_wikilinks(self) -> list[Chunk]:
        """Return all chunks whose indexed wikilink list is non-empty."""
        ...

    async def get_note_rel_path(self, note_id: str) -> str | None:
        """Return the indexed vault-relative path for ``note_id``, if present."""
        ...

    async def get_note_id(self, rel_path: str) -> str | None:
        """Return the indexed note ID for ``rel_path``, if present."""
        ...

    async def list_note_paths(
        self,
        *,
        folder: str | None,
        tags: list[str],
        frontmatter: dict[str, str] | None = None,
        limit: int,
        offset: int,
    ) -> tuple[list[str], int]:
        """Return a paginated discovery-order path page and total count."""
        ...

    async def list_tagged_notes(self, tag: str) -> list[tuple[str, list[str], dict[str, object]]]:
        """Return ``(rel_path, tags, frontmatter)`` of every indexed note carrying ``tag``.

        The match is exact on the stored lowercase tag, in discovery order, with the
        frontmatter as its JSON round trip (dates are ISO strings).
        """
        ...

    async def list_indexed_notes(self) -> dict[str, tuple[str, str]]:
        """Return ``rel_path -> (note_id, content_hash)`` for index freshness checks."""
        ...

    async def indexed_note(self, rel_path: str) -> tuple[str, str] | None:
        """Return ``(note_id, content_hash)`` for one indexed note, or None."""
        ...

    async def list_indexed_notes_with_mtime(self) -> dict[str, tuple[str, str, int | None]]:
        """Return ``rel_path -> (note_id, content_hash, fs_mtime_ns)`` for the index.

        ``fs_mtime_ns`` is ``None`` for rows indexed before the column existed;
        callers MUST treat ``None`` as "always re-read" (never skip).
        """
        ...

    async def note_titles(self, rel_paths: Sequence[str]) -> dict[str, str]:
        """Return ``rel_path -> title`` for the given indexed notes; absent paths are omitted."""
        ...

    async def note_freshness_metadata(
        self, note_ids: Sequence[str]
    ) -> dict[str, tuple[list[str], dict[str, object]]]:
        """Return ``note_id -> (tags, frontmatter)`` for the given indexed notes."""
        ...

    async def list_temporal_metadata(self) -> dict[str, TemporalMeta]:
        """Return explicit retrieval lifecycle metadata keyed by note_id."""
        ...

    async def get_generation(self) -> int:
        """Return the completed index generation counter."""
        ...

    async def get_chunker_version(self) -> int | None:
        """Return the chunker version that wrote the index, ``None`` when unrecorded."""
        ...

    async def set_chunker_version(self, version: int) -> None:
        """Record the chunker version every indexed note is now chunked with."""
        ...

    async def set_generation(self, generation: int) -> None:
        """Set generation while preparing an offline replacement index."""
        ...

    async def increment_generation(self) -> int:
        """Commit and return the next completed index generation."""
        ...

    def iter_all_chunks(self) -> AsyncIterator[Chunk]:
        """Stream all indexed chunks in insertion/document order."""
        ...

    async def stats(self) -> IndexStats:
        """Aggregate stats."""
        ...


@runtime_checkable
class RipgrepWrapper(Protocol):
    """Subprocess wrapper around ``ripgrep --json``.

    Implementation: ``src/datacron/indexing/ripgrep.py``. Streams JSON
    output line-by-line, resolves matches to :class:`Chunk` instances
    via the supplied :class:`FTS5Store`. See contracts section 2.4 for the
    score formula and snippet highlighting rules.
    """

    async def search(
        self,
        pattern: str,
        vault_root: Path,
        glob: str | None = None,
        limit: int = DEFAULT_MAX_RESULT_COUNT,
        store: FTS5Store | None = None,
        rg_path: str | None = None,
        fallback_max_pattern_length: int | None = None,
        fallback_timeout_seconds: float | None = None,
        admit: Callable[[str], bool] | None = None,
        max_frame_bytes: int | None = None,
        extra_roots: Mapping[str, Path] | None = None,
    ) -> list[SearchResult]:
        """Run ripgrep against ``vault_root`` and resolve matches."""
        ...


@runtime_checkable
class EvalHarness(Protocol):
    """Runs an evaluation suite against the live retrieval pipeline."""

    async def run(
        self,
        eval_questions: list[EvalQuestion],
        app: DatacronApp,
        k_values: Sequence[int] = (5, 10, 20),
        *,
        pipeline: EvalPipeline = EvalPipeline.TOOL,
        transport: EvalTransport = EvalTransport.IMPL,
        render: bool = True,
    ) -> EvalReport:
        """Execute the eval and return its complete report."""
        ...


@runtime_checkable
class VaultReader(Protocol):
    """Reads notes from the filesystem and resolves aliases.

    Implementation: ``src/datacron/core/vault.py``
    (``FilesystemVaultReader``). The reader is **construction-bound to
    a single ``vault_root``**: implementations MUST accept ``vault_root``
    as a constructor parameter and MUST NOT take it as a method argument.
    The bound vault_root governs every method call.

    See contracts section 2.6 for the full resolution rules -- in particular,
    :meth:`resolve_alias` uses strict global priority
    (title -> filename stem -> aliases) across all notes, not per-note.
    """

    def defer_identity_writes(self) -> AbstractAsyncContextManager[None]:
        """Stage identities resolved in this scope and persist them once at its end.

        A reader that resolves a missing identity persists it. One pass over the vault
        resolves as many as it reads, and persisting each one on its own made the pass
        cost grow with the square of the vault.
        """
        ...

    async def read_note(self, path: Path) -> Note:
        """Parse the markdown file at ``path`` into a populated Note.

        ``path`` must be inside the bound ``vault_root``; otherwise
        :class:`ValueError` is raised.
        """
        ...

    async def list_notes(
        self,
        folder: str | None = None,
        limit: int | None = None,
    ) -> list[Note]:
        """Return notes from the bound vault, optionally scoped/limited."""
        ...

    async def note_paths(self) -> dict[str, Path]:
        """Return ``rel_path -> absolute_path`` for every live note.

        The same enumeration as :meth:`stat_notes` with the same exclusions, and
        without the ``stat()`` per file. A caller that only needs to know which
        notes exist, and will open each one anyway, pays for the walk and not for
        a sweep of metadata it discards.
        """
        ...

    async def stat_notes(self) -> dict[str, tuple[Path, int]]:
        """Return ``rel_path -> (absolute_path, st_mtime_ns)`` for every live note.

        Enumerates the vault with the same folder/file exclusions as
        :meth:`list_notes` but only ``stat()``s each file -- no content read or
        parse. Used by the index read-repair to skip the read+hash of notes
        whose filesystem mtime is unchanged.
        """
        ...

    async def resolve_alias(self, alias: str) -> str | None:
        """Return the matching note's ULID, or ``None``."""
        ...

    async def invalidate_alias_cache(self) -> None:
        """Drop cached alias state after vault/index changes.

        Implementations without an alias cache may use a no-op.
        """
        ...


@runtime_checkable
class VaultWriter(Protocol):
    """Writes notes through confined, reversible filesystem primitives."""

    @property
    def recovery_blocked(self) -> tuple[BlockedOperation, ...]:
        """Return blocked operations observed by the latest complete scan."""
        ...

    @property
    def recovery_unexpected_entries(self) -> tuple[str, ...]:
        """Return recovery-directory entries the latest scan could not classify."""
        ...

    async def write_note_atomic(
        self,
        rel_path: str,
        content: str,
        *,
        overwrite: bool,
        expected_hash: str | None = None,
        note_id: str | None = None,
        operation: OperationContext | None = None,
    ) -> str:
        """Durably write complete Markdown content and return its exact-byte hash."""
        ...

    async def mutate_note_atomic(
        self,
        rel_path: str,
        mutation: Callable[[str], str],
        *,
        expected_hash: str | None = None,
        operation: OperationContext | None = None,
    ) -> str:
        """Run a locked read-CAS-mutate-durable-write transaction."""
        ...

    async def revert_note_atomic(
        self,
        rel_path: str,
        to_hash: str,
        *,
        expected_hash: str | None,
        operation: OperationContext,
    ) -> str:
        """Restore exact content-addressed history under CAS and audit it."""
        ...

    async def recover_operations(self) -> int:
        """Recover durable pending operation manifests."""
        ...

    async def inspect_recovery(self) -> tuple[BlockedOperation, ...]:
        """Inspect blocked operation manifests without mutating vault state."""
        ...

    async def repair_recovery(
        self,
        operation_id: str,
        action: RecoveryRepairAction,
        *,
        expected_disk_hash: str,
        actor: str,
    ) -> RecoveryRepairResult:
        """Apply one explicitly confirmed recovery repair under exact-hash CAS."""
        ...

    async def list_operations(self) -> list[OperationRecord]:
        """Return committed operation records without mutating journal state."""
        ...

    async def latest_record_for_request(self, key_hash: str) -> OperationRecord | None:
        """Return the latest committed record for one write-request key, or None."""
        ...

    async def settle_pending_request(self, key_hash: str) -> bool:
        """Finish an interrupted write carrying this request key.

        Return whether the journal is worth reading again for that key.
        """
        ...

    async def settle_pending_path(self, rel_path: str) -> bool:
        """Finish an interrupted write of this note; return whether one was pending."""
        ...

    async def latest_record_for_path(self, rel_path: str) -> OperationRecord | None:
        """Return the latest committed record for one exact path, or None."""
        ...

    async def present_history_hashes(self, hashes: Iterable[str | None]) -> set[str]:
        """Return which of these restore points still have their bytes on disk."""
        ...

    async def revert_lineage_for(self, rel_path: str) -> frozenset[str]:
        """Return the content hashes a revert of the note now at ``rel_path`` accepts."""
        ...

    async def read_history_bytes(self, content_hash: str) -> bytes | None:
        """Return the verified bytes stored under ``content_hash``, or ``None`` if absent."""
        ...

    async def purge_history(self) -> list[str]:
        """Apply configured exact-content retention and return removed hashes."""
        ...
