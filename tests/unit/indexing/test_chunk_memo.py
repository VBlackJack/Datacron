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
"""Tests for the bounded chunker-output memo."""

from __future__ import annotations

import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

from datacron.core.config import CHUNK_MEMO_PER_CHUNK_OVERHEAD_BYTES
from datacron.core.models import Chunk, Note
from datacron.indexing.chunk_memo import ChunkMemo
from datacron.indexing.chunker import MarkdownChunker
from datacron.mcp.server import build_app

_NOW = datetime(2026, 5, 17, tzinfo=UTC)
_ID = "01HQXR7K9YZ8M2N3PQRSTV4WX5"
_ID_OTHER = "01HQXR7K9YZ8M2N3PQRSTV4WX6"
_RICH = (
    "# Title\n\nIntro with a [[Target Note]] link.\n\n## Code\n\n```python\nprint('x')\n```\n\n"
    "## Table\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n### Deep\n\nTail text [[Other|alias]].\n"
)


class _CountingChunker:
    """MarkdownChunker wrapper that counts chunk() calls."""

    def __init__(self) -> None:
        self._inner = MarkdownChunker()
        self.calls = 0

    def chunk(self, note: Note) -> list[Chunk]:
        self.calls += 1
        return self._inner.chunk(note)


def _note(
    content: str = _RICH,
    *,
    raw_content: str | None = None,
    note_id: str = _ID,
    rel_path: str = "a.md",
) -> Note:
    return Note(
        id=note_id,
        path=Path(rel_path).resolve(),
        rel_path=rel_path,
        title="t",
        frontmatter={},
        content=content,
        raw_content=content if raw_content is None else raw_content,
        created=_NOW,
        updated=_NOW,
        content_hash="0" * 64,
    )


def _cost(chunks: list[Chunk]) -> int:
    return _content_cost(chunks) + _string_extra(chunks)


def _content_cost(chunks: list[Chunk]) -> int:
    content_bytes = sum(sys.getsizeof(c.content) for c in chunks)
    return content_bytes + CHUNK_MEMO_PER_CHUNK_OVERHEAD_BYTES * len(chunks)


def _string_extra(chunks: list[Chunk]) -> int:
    total = 0
    for c in chunks:
        total += sys.getsizeof(c.chunk_id) + sys.getsizeof(c.header_path)
        total += sys.getsizeof(c.content_hash)
        if c.section_title is not None:
            total += sys.getsizeof(c.section_title)
    return total


def test_same_note_is_chunked_once_and_lists_are_distinct() -> None:
    memo = ChunkMemo()
    chunker = _CountingChunker()
    note = _note()
    first = memo.chunks(chunker, note)
    second = memo.chunks(chunker, note)
    assert chunker.calls == 1
    assert first == second
    assert first is not second


def test_changed_inputs_are_recomputed() -> None:
    memo = ChunkMemo()
    chunker = _CountingChunker()
    memo.chunks(chunker, _note())
    memo.chunks(chunker, _note(_RICH + "\nmore\n"))
    assert chunker.calls == 2
    memo.chunks(chunker, _note(raw_content="---\nx: 1\n---\n" + _RICH))
    assert chunker.calls == 3
    memo.chunks(chunker, _note(rel_path="b.md"))
    assert chunker.calls == 4
    memo.chunks(chunker, _note(note_id=_ID_OTHER))
    assert chunker.calls == 5


def test_different_chunker_instance_is_recomputed() -> None:
    memo = ChunkMemo()
    one = _CountingChunker()
    two = _CountingChunker()
    note = _note()
    memo.chunks(one, note)
    memo.chunks(two, note)
    assert (one.calls, two.calls) == (1, 1)


def test_output_equals_direct_chunking() -> None:
    note = _note()
    expected = MarkdownChunker().chunk(note)
    assert expected
    memo = ChunkMemo()
    chunker = MarkdownChunker()
    assert memo.chunks(chunker, note) == expected
    assert memo.chunks(chunker, note) == expected


def test_lru_evicts_least_recently_used() -> None:
    memo = ChunkMemo(max_entries=2)
    chunker = _CountingChunker()
    a, b, c = _note(rel_path="a.md"), _note(rel_path="b.md"), _note(rel_path="c.md")
    memo.chunks(chunker, a)
    memo.chunks(chunker, b)
    memo.chunks(chunker, a)
    assert chunker.calls == 2
    memo.chunks(chunker, c)
    assert chunker.calls == 3
    memo.chunks(chunker, a)
    assert chunker.calls == 3
    memo.chunks(chunker, b)
    assert chunker.calls == 4


def test_entry_over_budget_is_returned_but_not_stored() -> None:
    chunker = _CountingChunker()
    note = _note()
    memo = ChunkMemo(max_bytes=_cost(MarkdownChunker().chunk(note)) - 1)
    assert memo.chunks(chunker, note)
    memo.chunks(chunker, note)
    assert chunker.calls == 2


def test_long_heading_trail_counts_toward_the_budget() -> None:
    chunker = _CountingChunker()
    heading = "H" * 2000
    lines = [f"# {heading}", "", "body text", "", f"## {heading}x", "", "more text", ""]
    note = _note(chr(10).join(lines))
    chunks = MarkdownChunker().chunk(note)
    assert _string_extra(chunks) > 2 * len(heading)
    memo = ChunkMemo(max_bytes=_content_cost(chunks))
    memo.chunks(chunker, note)
    memo.chunks(chunker, note)
    assert chunker.calls == 2


def test_oversized_entry_evicts_nothing() -> None:
    chunker = _CountingChunker()
    small = _note("tiny\n", rel_path="s.md")
    memo = ChunkMemo(max_bytes=_cost(MarkdownChunker().chunk(small)))
    memo.chunks(chunker, small)
    memo.chunks(chunker, _note())
    memo.chunks(chunker, small)
    assert chunker.calls == 2


def test_budget_eviction_keeps_total_under_limit() -> None:
    chunker = _CountingChunker()
    cost = _cost(MarkdownChunker().chunk(_note(rel_path="a.md")))
    limit = cost * 2 + cost // 2
    memo = ChunkMemo(max_bytes=limit)
    for name in ("a.md", "b.md", "c.md"):
        memo.chunks(chunker, _note(rel_path=name))
    assert chunker.calls == 3
    memo.chunks(chunker, _note(rel_path="c.md"))
    memo.chunks(chunker, _note(rel_path="b.md"))
    assert chunker.calls == 3
    memo.chunks(chunker, _note(rel_path="a.md"))
    assert chunker.calls == 4


def test_concurrent_calls_agree() -> None:
    memo = ChunkMemo()
    chunker = MarkdownChunker()
    note = _note()
    expected = MarkdownChunker().chunk(note)
    results: list[list[Chunk]] = []
    errors: list[Exception] = []

    def work() -> None:
        try:
            for _ in range(20):
                results.append(memo.chunks(chunker, note))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(results) == 160
    assert all(r == expected for r in results)


def test_build_app_gives_each_app_its_own_memo(tmp_path: Path) -> None:
    first = build_app(vault_root=tmp_path)
    second = build_app(vault_root=tmp_path)
    assert isinstance(first.chunk_memo, ChunkMemo)
    assert first.chunk_memo is not second.chunk_memo
