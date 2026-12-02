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
"""The indexed regex fallback bounds hostile patterns with a real runtime limit.

The static shape check misses patterns such as ``(?:a+a+)?a+b``; these tests prove the
runtime limit ends them, promptly, without freezing the event loop or leaking a thread.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest

from datacron.core.models import Chunk, ChunkType
from datacron.core.protocols import FTS5Store
from datacron.core.regex_safety import has_catastrophic_regex_shape
from datacron.indexing import ripgrep as ripgrep_module
from datacron.indexing.ripgrep import (
    _RISKY_REPETITION_PATTERN,
    RegexFallbackError,
    _fallback_indexed_regex_search,
)

# Patterns the static check accepts today and that still backtrack catastrophically.
_BYPASS_PATTERNS: list[str] = [
    r"(?:a+a+)?a+b",
    r"(?:a+a+|x)a+b",
    r"a{1,9999}a{1,9999}a{1,9999}b",
]
_LINE_LENGTH = 5000
_TIMEOUT_SECONDS = 0.5
_WALL_CLOCK_SLACK_SECONDS = 2.0
_MIN_TICKS = 5
_NOTE_ID = "01HQXR7K9YZ8M2N3PQRSTV4WX5"


class _StubStore:
    def __init__(self, contents: list[str]) -> None:
        self._contents = contents

    async def iter_all_chunks(self) -> AsyncIterator[Chunk]:
        for ordinal, content in enumerate(self._contents):
            yield Chunk(
                chunk_id=f"{_NOTE_ID}::{ordinal:04d}",
                note_id=_NOTE_ID,
                note_rel_path=f"note-{ordinal}.md",
                header_path="",
                chunk_type=ChunkType.NARRATIVE,
                content=content,
                ordinal=ordinal,
                content_hash="0" * 64,
                token_count=1,
                line_start=1,
                line_end=1,
            )


async def _search(
    pattern: str, contents: list[str], *, budget: float = _TIMEOUT_SECONDS
) -> list[str]:
    results = await _fallback_indexed_regex_search(
        pattern=pattern,
        glob=None,
        limit=10,
        store=cast("FTS5Store", _StubStore(contents)),
        max_pattern_length=512,
        timeout_seconds=budget,
    )
    return [result.snippet for result in results]


@pytest.mark.parametrize("pattern", _BYPASS_PATTERNS)
def test_the_corpus_still_passes_the_static_check(pattern: str) -> None:
    """A pattern the static check now refuses no longer exercises the runtime limit."""
    assert not has_catastrophic_regex_shape(pattern)
    assert _RISKY_REPETITION_PATTERN.search(pattern) is None


@pytest.mark.parametrize("pattern", _BYPASS_PATTERNS)
async def test_bypass_patterns_end_in_a_fallback_error_within_the_bound(pattern: str) -> None:
    started = time.perf_counter()
    with pytest.raises(RegexFallbackError, match="advisory timeout"):
        await _search(pattern, ["a" * _LINE_LENGTH])
    assert time.perf_counter() - started < _TIMEOUT_SECONDS + _WALL_CLOCK_SLACK_SECONDS


async def test_a_bad_search_neither_freezes_the_loop_nor_leaves_a_busy_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker_finished = threading.Event()
    real_scan = ripgrep_module._scan_indexed_chunks

    def _observed_scan(*args: Any, **kwargs: Any) -> Any:
        try:
            return real_scan(*args, **kwargs)
        finally:
            worker_finished.set()

    monkeypatch.setattr(ripgrep_module, "_scan_indexed_chunks", _observed_scan)
    ticks = 0

    async def _ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    ticker = asyncio.create_task(_ticker())
    try:
        with pytest.raises(RegexFallbackError):
            await _search(_BYPASS_PATTERNS[0], ["a" * _LINE_LENGTH], budget=1.0)
    finally:
        ticker.cancel()

    # 1 s of search at one tick per 50 ms is about 20; a frozen loop would tick once.
    assert ticks >= _MIN_TICKS
    # The worker that ran the match has returned: it did not keep running after the error.
    assert worker_finished.wait(_WALL_CLOCK_SLACK_SECONDS)
    # And the pool still serves a small search promptly.
    started = time.perf_counter()
    assert await _search("needle", ["hay needle hay"]) != []
    assert time.perf_counter() - started < _WALL_CLOCK_SLACK_SECONDS


async def test_a_colon_set_is_an_ordinary_fallback_pattern() -> None:
    assert await _search("TODO[:]", ["a TODO: b", "no marker"]) != []


async def test_a_benign_pattern_keeps_its_snippet() -> None:
    snippets = await _search("été", ["rien\nl'été dernier\nfin"])
    assert snippets == ["l'**été** dernier"]


async def test_an_engine_only_pattern_is_reported_as_invalid() -> None:
    with pytest.raises(RegexFallbackError, match="invalid regex"):
        await _search(r"\p{L}+", ["x"])
