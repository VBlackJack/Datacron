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
"""Counting guards for the retrieval path: parse once, scan once, protect only hits."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from datacron.core.config import Settings
from datacron.core.frontmatter import parse, serialize
from datacron.core.markdown_headings import (
    MarkdownHeading,
    markdown_headings,
    split_markdown_lines,
)
from datacron.core.markdown_sections import heading_ancestry
from datacron.core.models import Chunk, Note, SearchResult
from datacron.core.security import REDACTED
from datacron.indexing.chunker import MarkdownChunker, content_line_offset
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import _repair_index_on_read, _search_text_impl
from datacron.mcp.tools.retrieval import (
    SearchIndexStaleError,
    opaque_chunk_id,
    protect_chunk_metadata,
    protect_results,
)

_QUERY: Final[str] = "zebrafruit"
_SECTION_COUNT: Final[int] = 12
_MIN_HITS: Final[int] = 8
_SEARCH_LIMIT: Final[int] = 20
_MAX_SCANS_PER_PATTERN: Final[int] = 1
_NOTE_IDS: Final[tuple[str, str]] = ("01HQXR7K9YZ8M2N3PQRSTV4WX5", "01HQXR7K9YZ8M2N3PQRSTV4WX6")
_NOTE_PATHS: Final[tuple[str, str]] = ("alpha.md", "beta.md")
_DETECTED_LINE: Final[str] = "password: hunter2-secret-value"
_DETECTED_HEADING: Final[str] = "token ghp_abcdefghijklmnopqrstuvwxyz0123456789"
_TIMESTAMP: Final[datetime] = datetime(2026, 1, 1, tzinfo=UTC)
_MAX_SECTIONS: Final[int] = 8
_MAX_LEVEL: Final[int] = 4
_MAX_BODY_LINES: Final[int] = 3
_MAX_EXAMPLES: Final[int] = 60


class CountingChunker:
    """ASTChunker wrapper that counts ``chunk`` calls per note path."""

    def __init__(self, inner: MarkdownChunker) -> None:
        self._inner = inner
        self.calls: Counter[str] = Counter()

    def chunk(self, note: Note) -> list[Chunk]:
        self.calls[note.rel_path] += 1
        return self._inner.chunk(note)


def _body(prefix: str, *, secret: bool) -> str:
    sections = []
    for index in range(_SECTION_COUNT):
        lines = [f"## Section {prefix} {index}", "", f"{_QUERY} entry {prefix} {index}"]
        if secret and index == 0:
            lines.append(_DETECTED_LINE)
        sections.append("\n".join(lines) + "\n")
    return f"# {prefix} title\n\n" + "\n".join(sections)


def _write_note(root: Path, index: int, body: str) -> None:
    metadata = {
        "id": _NOTE_IDS[index],
        "title": f"Note {_NOTE_PATHS[index]}",
        "created": "2026-01-01T00:00:00+00:00",
        "updated": "2026-01-01T00:00:00+00:00",
        "origin": "ai",
        "confidence": "high",
        "last_verified": "2026-01-01",
        "tags": ["memory"],
    }
    (root / _NOTE_PATHS[index]).write_text(serialize(metadata, body), encoding="utf-8")


@pytest.fixture
async def counting_app(tmp_path: Path) -> AsyncIterator[tuple[DatacronApp, CountingChunker]]:
    root = tmp_path / "vault"
    root.mkdir()
    _write_note(root, 0, _body("alpha", secret=True))
    _write_note(root, 1, _body("beta", secret=False))
    config = Settings(
        read_paths=[root],
        vault_root=root,
        max_result_count=_SEARCH_LIMIT,
        max_result_tokens=8000,
        repair_min_interval_seconds=0,
    )
    store = SQLiteFTS5Store()
    await store.open(root / ".datacron" / "index" / "datacron.db")
    chunker = CountingChunker(MarkdownChunker())
    app = build_app(settings=config, vault_root=root, chunker=chunker, store=store)
    for note in await app.vault_reader.list_notes():
        await app.store.upsert_note(note, MarkdownChunker().chunk(note))
    # Settle the index first: a repair sweep chunks notes too, and is not under test.
    await _repair_index_on_read(app)
    chunker.calls.clear()
    try:
        yield app, chunker
    finally:
        await store.close()


def _returned_paths(result: dict[str, Any]) -> Counter[str]:
    return Counter(row["note_rel_path"] for row in result["results"])


async def test_search_chunks_each_parent_once_across_calls(
    counting_app: tuple[DatacronApp, CountingChunker],
) -> None:
    app, chunker = counting_app
    first = await _search_text_impl(app, query=_QUERY, limit=_SEARCH_LIMIT)
    second = await _search_text_impl(app, query=_QUERY, limit=_SEARCH_LIMIT)

    assert set(_returned_paths(first)) == set(_NOTE_PATHS)
    assert _returned_paths(first) == _returned_paths(second)
    assert sum(_returned_paths(first).values()) >= _MIN_HITS
    assert chunker.calls == Counter(dict.fromkeys(_NOTE_PATHS, 1))


async def test_edited_parent_is_chunked_again(
    counting_app: tuple[DatacronApp, CountingChunker],
) -> None:
    app, chunker = counting_app
    await _search_text_impl(app, query=_QUERY, limit=_SEARCH_LIMIT)
    assert chunker.calls == Counter(dict.fromkeys(_NOTE_PATHS, 1))

    assert app.settings.vault_root is not None
    _write_note(
        Path(app.settings.vault_root),
        1,
        _body("beta", secret=False) + f"\n## Extra\n\n{_QUERY} extra\n",
    )
    await _repair_index_on_read(app)
    chunker.calls.clear()

    result = await _search_text_impl(app, query=_QUERY, limit=_SEARCH_LIMIT)

    assert set(_returned_paths(result)) == set(_NOTE_PATHS)
    assert chunker.calls == Counter({_NOTE_PATHS[1]: 1})


async def test_memoized_chunks_are_not_mutated_by_searches(
    counting_app: tuple[DatacronApp, CountingChunker],
) -> None:
    app, _ = counting_app
    await _search_text_impl(app, query=_QUERY, limit=_SEARCH_LIMIT)
    await _search_text_impl(app, query=_QUERY, limit=_SEARCH_LIMIT)

    for note in await app.vault_reader.list_notes():
        assert app.chunk_memo.chunks(app.chunker, note) == MarkdownChunker().chunk(note)


async def test_fragment_scan_is_per_parent_not_per_hit(
    counting_app: tuple[DatacronApp, CountingChunker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _ = counting_app
    note = next(item for item in await app.vault_reader.list_notes() if item.rel_path == "alpha.md")
    results = [
        SearchResult(chunk=chunk, score=1.0, snippet=chunk.content)
        for chunk in MarkdownChunker().chunk(note)
    ]
    assert len(results) >= _MIN_HITS

    scans: Counter[int] = Counter()
    original: Callable[..., Any] = app.secret_redactor._finditer

    def counted(pattern: Any, text: str, *args: Any) -> Any:
        if text == note.raw_content:
            scans[id(pattern)] += 1
        return original(pattern, text, *args)

    monkeypatch.setattr(app.secret_redactor, "_finditer", counted)

    protected = await protect_results(app, results)

    assert len(protected) == len(results)
    assert scans
    assert max(scans.values()) <= _MAX_SCANS_PER_PATTERN


# ---------------------------------------------------------------------------
# Oracles: the code as it stood before the performance work.
# ---------------------------------------------------------------------------


def _old_protect_chunk_metadata(
    app: DatacronApp,
    note: Note,
    chunks: list[Chunk],
    *,
    headings: list[MarkdownHeading] | None = None,
) -> list[Chunk]:
    if not app.secret_redactor.retrieval_enabled(app.settings):
        return chunks
    if app.secret_redactor.redact_text(note.raw_content) == note.raw_content:
        return chunks
    if headings is None:
        headings = markdown_headings(split_markdown_lines(note.content))
    offset = content_line_offset(note)
    unsafe = {
        item.start
        for item in headings
        if app.secret_redactor.redact_fragment(
            item.text, note.raw_content, offset + item.start + 1, offset + item.end
        )
        != item.text
    }
    trails = heading_ancestry(headings)
    protected: list[Chunk] = []
    for chunk in chunks:
        safe_chunk = chunk
        ancestors: list[MarkdownHeading] = []
        for index, item in enumerate(headings):
            if item.start >= chunk.line_start - offset:
                break
            ancestors = trails[index]
        if any(item.start in unsafe for item in ancestors):
            safe_chunk = chunk.model_copy(
                update={
                    "chunk_id": opaque_chunk_id(chunk),
                    "header_path": REDACTED,
                    "section_title": REDACTED if chunk.section_title is not None else None,
                }
            )
        protected.append(safe_chunk)
    return protected


async def _old_protect_results(app: DatacronApp, results: list[SearchResult]) -> list[SearchResult]:
    parents: dict[str, Note] = {}
    live_chunks: dict[str, dict[str, Chunk]] = {}
    safe_chunks: dict[str, dict[str, Chunk]] = {}
    protected = []
    for result in results:
        chunk = result.chunk
        path = chunk.note_rel_path
        if path not in parents:
            parents[path] = await app.vault_reader.read_note(
                app.scope.authorize_note_rel_path(path)
            )
            live_chunks[path] = {item.chunk_id: item for item in app.chunker.chunk(parents[path])}
            originals = list(live_chunks[path].values())
            safe_chunks[path] = dict(
                zip(
                    live_chunks[path],
                    _old_protect_chunk_metadata(app, parents[path], originals),
                    strict=True,
                )
            )
        note = parents[path]
        if live_chunks[path].get(chunk.chunk_id) != chunk:
            continue
        safe = app.secret_redactor.redact_fragment(
            chunk.content, note.raw_content, chunk.line_start, chunk.line_end
        )
        safe_result = result.model_copy(update={"chunk": safe_chunks[path][chunk.chunk_id]})
        if safe != chunk.content or safe_result.chunk != chunk:
            safe_result = safe_result.model_copy(
                update={
                    "snippet": safe,
                    "redaction_source": safe,
                    "chunk": safe_result.chunk.model_copy(update={"content": safe}),
                }
            )
        protected.append(safe_result)
    if not protected and results:
        raise SearchIndexStaleError("stale")
    return protected


# ---------------------------------------------------------------------------
# Equivalence on generated notes.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def bare_app(tmp_path_factory: pytest.TempPathFactory) -> DatacronApp:
    root = tmp_path_factory.mktemp("bare-vault")
    return build_app(settings=Settings(read_paths=[root], vault_root=root), vault_root=root)


def _make_note(root: Path, raw: str) -> Note:
    metadata, body = parse(raw)
    return Note(
        id=_NOTE_IDS[0],
        path=root / "generated.md",
        rel_path="generated.md",
        title="Generated",
        frontmatter=metadata,
        content=body,
        raw_content=raw,
        created=_TIMESTAMP,
        updated=_TIMESTAMP,
        content_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    )


_section = st.tuples(
    st.integers(min_value=1, max_value=_MAX_LEVEL),
    st.booleans(),
    st.integers(min_value=0, max_value=_MAX_BODY_LINES),
    st.booleans(),
)


@st.composite
def _documents(draw: st.DrawFn) -> str:
    """Return raw note text with optional frontmatter, preamble and nested headings."""
    parts: list[str] = []
    if draw(st.booleans()):
        parts.append('---\ntitle: "Generated"\n---\n')
    parts.extend(
        f"preamble line {index}\n"
        for index in range(draw(st.integers(min_value=0, max_value=_MAX_BODY_LINES)))
    )
    if draw(st.booleans()):
        parts.append(f"{_DETECTED_LINE}\n")
    for index, (level, secret_heading, body_lines, secret_body) in enumerate(
        draw(st.lists(_section, max_size=_MAX_SECTIONS))
    ):
        text = _DETECTED_HEADING if secret_heading else f"Heading {index}"
        parts.append(f"{'#' * level} {text}\n")
        parts.extend(f"body {index} line {line}\n" for line in range(body_lines))
        if secret_body:
            parts.append(f"{_DETECTED_LINE}\n")
    return "".join(parts)


@settings(max_examples=_MAX_EXAMPLES, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(raw=_documents())
def test_protect_chunk_metadata_matches_the_previous_implementation(
    bare_app: DatacronApp, tmp_path: Path, raw: str
) -> None:
    note = _make_note(tmp_path, raw)
    chunks = MarkdownChunker().chunk(note)
    starts = [item.start for item in markdown_headings(split_markdown_lines(note.content))]
    assert starts == sorted(set(starts))

    assert protect_chunk_metadata(bare_app, note, chunks) == _old_protect_chunk_metadata(
        bare_app, note, chunks
    )


def test_generated_protection_is_not_vacuous(bare_app: DatacronApp, tmp_path: Path) -> None:
    raw = (
        f"preamble\n\n# Top\n\nplain\n\n## {_DETECTED_HEADING}\n\nsecret child\n\n"
        "### Nested\n\ndeep text\n\n## Safe\n\nsafe text\n"
    )
    note = _make_note(tmp_path, raw)
    chunks = MarkdownChunker().chunk(note)

    new = protect_chunk_metadata(bare_app, note, chunks)

    assert new == _old_protect_chunk_metadata(bare_app, note, chunks)
    assert any(item.header_path == REDACTED for item in new)
    assert any(item.header_path != REDACTED for item in new)


@pytest.fixture
def nested_vault(tmp_path: Path) -> Path:
    root = tmp_path / "nested"
    root.mkdir()
    raw = (
        f"preamble {_QUERY}\n\n# Top\n\nplain {_QUERY}\n\n## {_DETECTED_HEADING}\n\n"
        f"secret child {_QUERY}\n{_DETECTED_LINE}\n\n### Nested\n\ndeep {_QUERY}\n\n"
        f"## Safe\n\nsafe {_QUERY}\n"
    )
    metadata = {
        "id": _NOTE_IDS[0],
        "title": "Nested",
        "created": "2026-01-01T00:00:00+00:00",
        "updated": "2026-01-01T00:00:00+00:00",
    }
    (root / "nested.md").write_text(serialize(metadata, raw), encoding="utf-8")
    return root


async def test_protect_results_matches_the_previous_implementation(nested_vault: Path) -> None:
    config = Settings(read_paths=[nested_vault], vault_root=nested_vault)
    app = build_app(settings=config, vault_root=nested_vault)
    note = (await app.vault_reader.list_notes())[0]
    results = [
        SearchResult(chunk=chunk, score=1.0, snippet=chunk.content)
        for chunk in MarkdownChunker().chunk(note)
    ]

    new = await protect_results(app, results)
    old = await _old_protect_results(app, results)

    assert new == old
    assert any(item.chunk.header_path == REDACTED for item in new)
    assert any(REDACTED in item.chunk.content for item in new)
