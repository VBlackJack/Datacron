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
"""Bounded, thread-safe LRU memo of chunker output for the retrieval path."""

from __future__ import annotations

import sys
import threading
from collections import OrderedDict
from typing import final

from datacron.core.config import (
    CHUNK_MEMO_PER_CHUNK_OVERHEAD_BYTES,
    RETRIEVAL_CHUNK_MEMO_MAX_BYTES,
    RETRIEVAL_CHUNK_MEMO_MAX_ENTRIES,
)
from datacron.core.hashing import hash_text
from datacron.core.models import Chunk, Note
from datacron.core.protocols import ASTChunker

_Key = tuple[ASTChunker, str, str, str, str]


def _chunk_string_bytes(chunk: Chunk) -> int:
    """Return the size of the strings the chunker builds per chunk.

    ``note_id`` and ``note_rel_path`` are shared with the note, so they are not
    counted. ``chunk_id`` and ``header_path`` repeat the heading trail, whose
    length is driven by untrusted note content.
    """
    per_chunk = (chunk.content, chunk.chunk_id, chunk.header_path, chunk.content_hash)
    total = sum(sys.getsizeof(value) for value in per_chunk)
    if chunk.section_title is not None:
        total += sys.getsizeof(chunk.section_title)
    return total


@final
class ChunkMemo:
    """Memoize ``chunker.chunk(note)`` so hot large notes are parsed once.

    Retrieval re-chunks the parent note of every hit on every call to check that
    each returned chunk is still live; a full Markdown parse of a large note
    dominates that cost. This memo keeps the chunker output keyed by
    ``(chunker, note.id, note.rel_path, hash(raw_content), hash(content))``.

    It lives on the retrieval path only. Reconcile and rebuild must not use it:
    their memory must not grow with a cache.

    Assumption: chunker output is a pure function of those four note fields and
    the chunker object, given the module code. A test that monkeypatches chunker
    module internals must not rely on the memo.

    Returned ``Chunk`` objects are shared between calls. ``Chunk`` is a frozen
    pydantic model, but ``wikilinks_out`` is a list: callers must not mutate it.
    Each call returns a fresh outer list.

    Entries keep plaintext chunk content (secrets included) in process memory
    until evicted, even after the note changes.

    The budget is an estimate in bytes (the strings built per chunk plus a fixed
    per-chunk overhead). Least recently used entries are evicted until both limits hold;
    an entry larger than ``max_bytes`` alone is returned but never stored.
    """

    def __init__(
        self,
        max_bytes: int = RETRIEVAL_CHUNK_MEMO_MAX_BYTES,
        max_entries: int = RETRIEVAL_CHUNK_MEMO_MAX_ENTRIES,
    ) -> None:
        self._max_bytes = max_bytes
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[_Key, tuple[list[Chunk], int]] = OrderedDict()
        self._total_bytes = 0

    def chunks(self, chunker: ASTChunker, note: Note) -> list[Chunk]:
        """Return the chunks of ``note``, computing them at most once while cached."""
        key: _Key = (
            chunker,
            note.id,
            note.rel_path,
            hash_text(note.raw_content),
            hash_text(note.content),
        )
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                self._entries.move_to_end(key)
                return list(hit[0])
        computed = chunker.chunk(note)
        cost = sum(_chunk_string_bytes(c) for c in computed) + (
            CHUNK_MEMO_PER_CHUNK_OVERHEAD_BYTES * len(computed)
        )
        if cost > self._max_bytes or self._max_entries < 1:
            return list(computed)
        with self._lock:
            previous = self._entries.pop(key, None)
            if previous is not None:
                self._total_bytes -= previous[1]
            self._entries[key] = (computed, cost)
            self._total_bytes += cost
            while self._entries and (
                len(self._entries) > self._max_entries or self._total_bytes > self._max_bytes
            ):
                _, (_, evicted_cost) = self._entries.popitem(last=False)
                self._total_bytes -= evicted_cost
        return list(computed)
