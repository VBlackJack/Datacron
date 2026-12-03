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
"""Tests for the Sem-3 search tools: search_text, search_regex, get_backlinks."""

from __future__ import annotations

import dataclasses
import json
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Final

import pytest

from datacron.core.config import DEFAULT_REGEX_FALLBACK_TIMEOUT_SECONDS, Settings
from datacron.core.durability import DurabilityStatus
from datacron.core.frontmatter import serialize
from datacron.core.models import Note, SearchResult
from datacron.core.protocols import FTS5Store
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.ripgrep import (
    RegexFallbackError,
    RipgrepError,
    RipgrepWrapper,
    effective_ripgrep_path,
)
from datacron.mcp.health import build_health
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import (
    _get_backlinks_impl,
    _repair_index_on_read,
    _search_regex_impl,
    _search_text_impl,
)
from datacron.mcp.tools.retrieval import protect_results

_TEMPORAL_CURRENT_ID = "01HQXR7K9YZ8M2N3PQRSTV4WX5"
_TEMPORAL_OLD_ID = "01HQXR7K9YZ8M2N3PQRSTV4WX6"
_TEMPORAL_HIGH_ID = "01HQXR7K9YZ8M2N3PQRSTV4WX7"
_TEMPORAL_UNCERTAIN_ID = "01HQXR7K9YZ8M2N3PQRSTV4WX8"
_STALE_TARGET_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WX9"
_STALE_DELETED_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WXA"
_STALE_EXCLUDED_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WXB"
_STALE_ADMISSION_TERM: Final[str] = "staleadmissionterm"
_STALE_DELETED_PATH: Final[str] = "deleted-source.md"
_STALE_EXCLUDED_PATH: Final[str] = "excluded/excluded-source.md"
_STALE_EXCLUDED_FOLDER: Final[str] = "excluded"
_REPAIR_THROTTLE_SECONDS: Final[float] = 3600.0
_SUPPORTED_DURABILITY: Final[DurabilityStatus] = DurabilityStatus(
    backend="test-supported",
    directory_flush_supported=True,
)


def _write_temporal_note(
    vault_root: Path,
    *,
    rel_path: str,
    note_id: str,
    title: str,
    confidence: str,
    supersedes: list[str],
    body: str,
) -> None:
    target = vault_root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        serialize(
            {
                "id": note_id,
                "title": title,
                "created": "2026-01-01T00:00:00+00:00",
                "updated": "2026-01-01T00:00:00+00:00",
                "origin": "ai",
                "confidence": confidence,
                "last_verified": "2026-01-01",
                "supersedes": supersedes,
                "tags": ["memory"],
            },
            body,
        ),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Fixtures: build an indexed DatacronApp on top of the demo vault.
# ---------------------------------------------------------------------------


@pytest.fixture
async def indexed_app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    settings = Settings(
        read_paths=[tmp_vault],
        vault_root=tmp_vault,
        max_result_count=20,
        max_result_tokens=8000,
    )
    store = SQLiteFTS5Store()
    db_path = tmp_vault / ".datacron" / "index" / "datacron.db"
    await store.open(db_path)

    app = build_app(
        settings=settings,
        vault_root=tmp_vault,
        chunker=MarkdownChunker(),
        store=store,
        ripgrep=RipgrepWrapper(),
    )
    notes = await app.vault_reader.list_notes()
    for note in notes:
        await app.store.upsert_note(note, app.chunker.chunk(note))

    try:
        yield app
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# search_text
# ---------------------------------------------------------------------------


class TestSearchText:
    @pytest.mark.asyncio
    async def test_returns_hits_with_sandbox_wrapped_snippet(
        self, indexed_app: DatacronApp
    ) -> None:
        result = await _search_text_impl(indexed_app, query="Welcome", limit=5)
        assert "error" not in result
        assert result["returned"] >= 1
        assert result["query"] == "Welcome"
        sample = result["results"][0]
        assert sample["snippet"].startswith('<vault_content path="')
        assert sample["snippet"].endswith("</vault_content>")
        assert "**" in sample["snippet"]  # FTS5 snippet keeps **term** highlighting
        assert sample["chunk_id"]
        assert sample["note_rel_path"]
        assert sample["score"] > 0
        assert sample["line_start"] >= 1
        assert sample["line_end"] >= sample["line_start"]
        assert "timings_ms" not in result

    @pytest.mark.asyncio
    async def test_eval_timings_cover_every_search_stage(self, indexed_app: DatacronApp) -> None:
        result = await _search_text_impl(
            indexed_app,
            query="Welcome",
            limit=5,
            include_timings=True,
        )

        assert set(result["timings_ms"]) == {
            "repair",
            "fts",
            "temporal_metadata",
            "rerank",
            "budget",
            "serialization",
        }
        assert all(value >= 0 for value in result["timings_ms"].values())

    @pytest.mark.asyncio
    async def test_empty_query_returns_error(self, indexed_app: DatacronApp) -> None:
        result = await _search_text_impl(indexed_app, query="   ", limit=5)
        assert "error" in result
        assert result["error"]["type"] == "ValueError"

    @pytest.mark.asyncio
    async def test_no_match_returns_empty_results(self, indexed_app: DatacronApp) -> None:
        # Plain FTS5 token (no `-` which is the NOT operator): no demo note
        # contains it, so the search must complete cleanly with zero results.
        result = await _search_text_impl(indexed_app, query="xyzzy", limit=5)
        assert "error" not in result
        assert result["returned"] == 0
        assert result["results"] == []

    @pytest.mark.asyncio
    async def test_malformed_fts5_syntax_is_treated_as_literal_text(
        self, indexed_app: DatacronApp
    ) -> None:
        """FTS5 special syntax must be tokenized as user text, not operators."""
        result = await _search_text_impl(indexed_app, query='"unterminated', limit=5)
        assert "error" not in result
        assert result["returned"] == 0

    @pytest.mark.asyncio
    async def test_limit_bounded_by_max_result_count(self, tmp_vault: Path) -> None:
        settings = Settings(
            read_paths=[tmp_vault],
            vault_root=tmp_vault,
            max_result_count=2,
            max_result_tokens=8000,
        )
        store = SQLiteFTS5Store()
        await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
        app = build_app(
            settings=settings,
            vault_root=tmp_vault,
            chunker=MarkdownChunker(),
            store=store,
        )
        chunker = app.chunker
        for note in await app.vault_reader.list_notes():
            await app.store.upsert_note(note, chunker.chunk(note))

        try:
            result = await _search_text_impl(app, query="welcome", limit=999)
        finally:
            await store.close()

        assert result["limit_applied"] == 2
        assert result["returned"] <= 2

    @pytest.mark.asyncio
    async def test_search_text_repairs_empty_index_on_read(self, tmp_vault: Path) -> None:
        settings = Settings(
            read_paths=[tmp_vault],
            vault_root=tmp_vault,
            max_result_count=20,
            max_result_tokens=8000,
        )
        store = SQLiteFTS5Store()
        await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
        app = build_app(
            settings=settings,
            vault_root=tmp_vault,
            chunker=MarkdownChunker(),
            store=store,
        )

        try:
            result = await _search_text_impl(app, query="Welcome", limit=5)
        finally:
            await store.close()

        assert "error" not in result
        assert result["returned"] >= 1
        assert result["index_repair"]["reindexed_notes"] == 6

    @pytest.mark.asyncio
    async def test_search_text_repair_respects_configured_exclusions(self, tmp_vault: Path) -> None:
        sidecar = tmp_vault / ".datacron"
        sidecar.mkdir(exist_ok=True)
        (sidecar / "VAULT.yaml").write_text(
            """
excluded_folders:
  - _attachments
excluded_files:
  - 00_INDEX.md
""".lstrip(),
            encoding="utf-8",
        )
        attachments = tmp_vault / "_attachments"
        attachments.mkdir()
        (attachments / "ignored.md").write_text("# Welcome ignored", encoding="utf-8")
        (tmp_vault / "00_INDEX.md").write_text("# Welcome ignored", encoding="utf-8")
        (tmp_vault / "subfolder" / "00_INDEX.md").write_text(
            "# Welcome ignored",
            encoding="utf-8",
        )
        settings = Settings(
            read_paths=[tmp_vault],
            vault_root=tmp_vault,
            max_result_count=20,
            max_result_tokens=8000,
        )
        store = SQLiteFTS5Store()
        await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
        app = build_app(
            settings=settings,
            vault_root=tmp_vault,
            chunker=MarkdownChunker(),
            store=store,
        )

        try:
            result = await _search_text_impl(app, query="Welcome", limit=5)
            indexed = await store.list_indexed_notes()
        finally:
            await store.close()

        assert "error" not in result
        assert result["index_repair"]["checked_notes"] == 6
        assert result["index_repair"]["reindexed_notes"] == 6
        assert "_attachments/ignored.md" not in indexed
        assert all("/_attachments/" not in rel_path for rel_path in indexed)
        assert "00_INDEX.md" not in indexed
        assert "subfolder/00_INDEX.md" not in indexed

    @pytest.mark.asyncio
    async def test_repair_throttle_bounds_external_edit_detection_and_not_health(
        self,
        tmp_vault: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        settings = Settings(
            read_paths=[tmp_vault],
            write_paths=[tmp_vault],
            vault_root=tmp_vault,
            max_result_count=20,
            max_result_tokens=8000,
            repair_min_interval_seconds=30,
        )
        store = SQLiteFTS5Store()
        await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
        app = build_app(
            settings=settings,
            vault_root=tmp_vault,
            chunker=MarkdownChunker(),
            store=store,
        )
        clock = {"now": 100.0}
        monkeypatch.setattr(
            "datacron.mcp.tools.search._repair_clock",
            lambda: clock["now"],
        )
        original_stat_notes = app.vault_reader.stat_notes
        stat_calls = 0

        async def counting_stat_notes() -> dict[str, tuple[Path, int]]:
            nonlocal stat_calls
            stat_calls += 1
            return await original_stat_notes()

        monkeypatch.setattr(app.vault_reader, "stat_notes", counting_stat_notes)

        try:
            initial = await _search_text_impl(app, query="Welcome", limit=5)
            assert initial["returned"] >= 1
            assert stat_calls == 1

            _write_temporal_note(
                tmp_vault,
                rel_path="_memory/temporal/external.md",
                note_id="01HQXR7K9YZ8M2N3PQRSTV4WX9",
                title="External freshness window",
                confidence="high",
                supersedes=[],
                body="# External freshness window\n\nexternalfreshnesswindowtoken\n",
            )

            before_due = await _search_text_impl(
                app,
                query="externalfreshnesswindowtoken",
                limit=5,
            )
            assert before_due["returned"] == 0
            assert stat_calls == 1

            await build_health(app)
            assert stat_calls == 2

            clock["now"] = 130.0
            after_due = await _search_text_impl(
                app,
                query="externalfreshnesswindowtoken",
                limit=5,
            )
            assert after_due["returned"] == 1
            assert stat_calls == 3
        finally:
            await store.close()

    @pytest.mark.asyncio
    async def test_zero_repair_interval_preserves_sweep_per_read(
        self,
        tmp_vault: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        settings = Settings(
            read_paths=[tmp_vault],
            vault_root=tmp_vault,
            repair_min_interval_seconds=0,
        )
        store = SQLiteFTS5Store()
        await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
        app = build_app(
            settings=settings,
            vault_root=tmp_vault,
            chunker=MarkdownChunker(),
            store=store,
        )
        original_stat_notes = app.vault_reader.stat_notes
        stat_calls = 0

        async def counting_stat_notes() -> dict[str, tuple[Path, int]]:
            nonlocal stat_calls
            stat_calls += 1
            return await original_stat_notes()

        monkeypatch.setattr(app.vault_reader, "stat_notes", counting_stat_notes)

        try:
            await _repair_index_on_read(app)
            await _repair_index_on_read(app)
        finally:
            await store.close()

        assert stat_calls == 2

    @pytest.mark.asyncio
    async def test_temporal_rerank_demotes_superseded_note(
        self, indexed_app: DatacronApp, tmp_vault: Path
    ) -> None:
        _write_temporal_note(
            tmp_vault,
            rel_path="_memory/temporal/current.md",
            note_id=_TEMPORAL_CURRENT_ID,
            title="Current temporal note",
            confidence="high",
            supersedes=[_TEMPORAL_OLD_ID],
            body="# Current temporal note\n\ntemporalrank current answer.\n",
        )
        _write_temporal_note(
            tmp_vault,
            rel_path="_memory/temporal/old.md",
            note_id=_TEMPORAL_OLD_ID,
            title="Old temporal note",
            confidence="high",
            supersedes=[],
            body=(
                "# Old temporal note\n\ntemporalrank temporalrank temporalrank superseded answer.\n"
            ),
        )

        default_result = await _search_text_impl(indexed_app, query="temporalrank", limit=1)
        include_result = await _search_text_impl(
            indexed_app,
            query="temporalrank",
            limit=1,
            include_superseded=True,
        )

        assert "error" not in default_result
        assert default_result["results"][0]["note_rel_path"] == "_memory/temporal/current.md"
        assert "error" not in include_result
        assert include_result["results"][0]["note_rel_path"] == "_memory/temporal/old.md"

    @pytest.mark.asyncio
    async def test_temporal_rerank_demotes_needs_verification_note(
        self, indexed_app: DatacronApp, tmp_vault: Path
    ) -> None:
        _write_temporal_note(
            tmp_vault,
            rel_path="_memory/temporal/high.md",
            note_id=_TEMPORAL_HIGH_ID,
            title="High confidence temporal note",
            confidence="high",
            supersedes=[],
            body="# High confidence temporal note\n\nconfidencerank current answer.\n",
        )
        _write_temporal_note(
            tmp_vault,
            rel_path="_memory/temporal/uncertain.md",
            note_id=_TEMPORAL_UNCERTAIN_ID,
            title="Uncertain temporal note",
            confidence="needs_verification",
            supersedes=[],
            body=(
                "# Uncertain temporal note\n\n"
                "confidencerank confidencerank confidencerank uncertain answer.\n"
            ),
        )

        result = await _search_text_impl(indexed_app, query="confidencerank", limit=1)

        assert "error" not in result
        assert result["results"][0]["note_rel_path"] == "_memory/temporal/high.md"


# ---------------------------------------------------------------------------
# search_regex
# ---------------------------------------------------------------------------


class _StubRipgrep:
    """Async stub that mimics RipgrepWrapper.search without spawning rg."""

    def __init__(self, results: list[SearchResult]) -> None:
        self._results = results
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        pattern: str,
        vault_root: Path,
        glob: str | None = None,
        limit: int = 20,
        store: Any = None,
        rg_path: str | None = None,
        fallback_max_pattern_length: int | None = None,
        fallback_timeout_seconds: float | None = None,
        admit: Callable[[str], bool] | None = None,
        max_frame_bytes: int | None = None,
        extra_roots: Any = None,
    ) -> list[SearchResult]:
        self.calls.append(
            {
                "pattern": pattern,
                "glob": glob,
                "limit": limit,
                "rg_path": rg_path,
                "fallback_max_pattern_length": fallback_max_pattern_length,
                "fallback_timeout_seconds": fallback_timeout_seconds,
            }
        )
        return self._results[:limit]


@pytest.fixture
async def stale_admission_app(
    tmp_path: Path,
) -> AsyncIterator[tuple[DatacronApp, str, frozenset[str]]]:
    """Keep deleted and newly excluded notes stale in every search backend."""
    vault = tmp_path / "vault"
    vault.mkdir()
    _write_temporal_note(
        vault,
        rel_path="target.md",
        note_id=_STALE_TARGET_ID,
        title="Stale admission target",
        confidence="high",
        supersedes=[],
        body="# Stale admission target\n\nLive backlink target.\n",
    )
    backlink = f"[[{_STALE_TARGET_ID}]]"
    _write_temporal_note(
        vault,
        rel_path=_STALE_DELETED_PATH,
        note_id=_STALE_DELETED_ID,
        title="Deleted source",
        confidence="high",
        supersedes=[],
        body=f"# Deleted source\n\n{backlink} {_STALE_ADMISSION_TERM}.\n",
    )
    _write_temporal_note(
        vault,
        rel_path=_STALE_EXCLUDED_PATH,
        note_id=_STALE_EXCLUDED_ID,
        title="Excluded source",
        confidence="high",
        supersedes=[],
        body=f"# Excluded source\n\n{backlink} {_STALE_ADMISSION_TERM}.\n",
    )
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        max_result_count=20,
        max_result_tokens=8000,
        repair_min_interval_seconds=_REPAIR_THROTTLE_SECONDS,
    )
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db")
    try:
        initial_app = build_app(
            settings=settings,
            vault_root=vault,
            chunker=MarkdownChunker(),
            store=store,
            durability_status=_SUPPORTED_DURABILITY,
        )
        notes = await initial_app.vault_reader.list_notes()
        notes_by_path = {note.rel_path: note for note in notes}
        for note in notes:
            await store.upsert_note(note, initial_app.chunker.chunk(note))

        stale_results: list[SearchResult] = []
        stale_paths = frozenset({_STALE_DELETED_PATH, _STALE_EXCLUDED_PATH})
        for rel_path in sorted(stale_paths):
            note = notes_by_path[rel_path]
            chunks = await store.list_chunks_for_note(note.id)
            chunk = next(item for item in chunks if _STALE_ADMISSION_TERM in item.content)
            stale_results.append(
                SearchResult(
                    chunk=chunk,
                    score=1.0,
                    snippet=f"hit **{_STALE_ADMISSION_TERM}**",
                )
            )

        (vault / _STALE_DELETED_PATH).unlink()
        sidecar = vault / ".datacron"
        sidecar.mkdir(parents=True, exist_ok=True)
        (sidecar / "VAULT.yaml").write_text(
            f"excluded_folders:\n  - {_STALE_EXCLUDED_FOLDER}\n",
            encoding="utf-8",
            newline="\n",
        )
        filtered_app = build_app(
            settings=settings,
            vault_root=vault,
            chunker=MarkdownChunker(),
            store=store,
            ripgrep=_StubRipgrep(stale_results),
            durability_status=_SUPPORTED_DURABILITY,
        )
        filtered_app.repair_state.last_sweep_completed_at = time.monotonic()
        yield filtered_app, _STALE_TARGET_ID, stale_paths
    finally:
        await store.close()


@pytest.fixture
async def stubbed_app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    settings = Settings(
        read_paths=[tmp_vault],
        vault_root=tmp_vault,
        max_result_count=20,
        max_result_tokens=8000,
    )
    store = SQLiteFTS5Store()
    await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
    app = build_app(
        settings=settings,
        vault_root=tmp_vault,
        chunker=MarkdownChunker(),
        store=store,
        ripgrep=_StubRipgrep([]),
    )
    notes = await app.vault_reader.list_notes()
    for note in notes:
        await app.store.upsert_note(note, app.chunker.chunk(note))
    try:
        yield app
    finally:
        await store.close()


class TestSearchRegex:
    @pytest.mark.asyncio
    async def test_invalid_regex_returns_structured_error(
        self, stubbed_app: DatacronApp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Python judges a pattern only on the path that runs it with Python: the
        # indexed fallback, reached here because the configured binary is missing.
        fallback_app = dataclasses.replace(
            stubbed_app,
            ripgrep=RipgrepWrapper(),
            settings=stubbed_app.settings.model_copy(
                update={"ripgrep_path": str(tmp_path / "missing-rg")}
            ),
        )
        result = await _search_regex_impl(fallback_app, pattern="(", glob=None, limit=5)
        assert "error" in result
        assert result["error"]["type"] == "ValueError"
        assert "invalid regex" in result["error"]["message"].lower()

    @pytest.mark.asyncio
    async def test_empty_pattern_returns_structured_error(self, stubbed_app: DatacronApp) -> None:
        result = await _search_regex_impl(stubbed_app, pattern="", glob=None, limit=5)
        assert "error" in result

    @pytest.mark.asyncio
    async def test_passes_glob_and_bounded_limit_to_ripgrep(self, stubbed_app: DatacronApp) -> None:
        stub = stubbed_app.ripgrep
        assert isinstance(stub, _StubRipgrep)
        await _search_regex_impl(stubbed_app, pattern="kafka", glob="*.md", limit=999)
        assert stub.calls == [
            {
                "pattern": "kafka",
                "glob": "*.md",
                "limit": 20,
                "rg_path": effective_ripgrep_path(stubbed_app.settings).path,
                "fallback_max_pattern_length": 512,
                "fallback_timeout_seconds": DEFAULT_REGEX_FALLBACK_TIMEOUT_SECONDS,
            }
        ]  # limit bounded by max_result_count

    @pytest.mark.asyncio
    async def test_missing_rg_binary_returns_error(self, stubbed_app: DatacronApp) -> None:
        class _MissingRg:
            async def search(self, **_kwargs: Any) -> list[SearchResult]:
                raise FileNotFoundError("ripgrep binary not found: rg")

        replaced = build_app(
            settings=stubbed_app.settings,
            vault_root=stubbed_app.vault_root,
            chunker=stubbed_app.chunker,
            store=stubbed_app.store,
            ripgrep=_MissingRg(),  # type: ignore[arg-type]
        )
        result = await _search_regex_impl(replaced, pattern="ok", glob=None, limit=5)
        assert "error" in result
        assert result["error"]["type"] == "FileNotFoundError"

    @pytest.mark.asyncio
    async def test_ripgrep_error_returns_pattern_rejected_error(
        self,
        stubbed_app: DatacronApp,
    ) -> None:
        class _RejectingRg:
            async def search(self, **_kwargs: Any) -> list[SearchResult]:
                raise RipgrepError(2, "regex parse error")

        replaced = build_app(
            settings=stubbed_app.settings,
            vault_root=stubbed_app.vault_root,
            chunker=stubbed_app.chunker,
            store=stubbed_app.store,
            ripgrep=_RejectingRg(),  # type: ignore[arg-type]
        )

        result = await _search_regex_impl(replaced, pattern="(?<=foo)bar", glob=None, limit=5)

        assert "error" in result
        assert "results" not in result
        assert result["error"]["type"] == "ValueError"
        assert "ripgrep returned no results and exited with an error" in result["error"]["message"]
        assert "regex parse error" in result["error"]["message"]
        assert "internal error" not in result["error"]["message"].lower()

    @pytest.mark.asyncio
    async def test_regex_fallback_timeout_returns_clear_error(
        self,
        stubbed_app: DatacronApp,
    ) -> None:
        class _TimedOutFallback:
            async def search(
                self,
                pattern: str,
                vault_root: Path,
                glob: str | None = None,
                limit: int = 20,
                store: FTS5Store | None = None,
                rg_path: str | None = None,
                fallback_max_pattern_length: int | None = None,
                fallback_timeout_seconds: float | None = None,
                admit: Callable[[str], bool] | None = None,
                max_frame_bytes: int | None = None,
                extra_roots: Any = None,
            ) -> list[SearchResult]:
                raise RegexFallbackError("regex fallback timed out -- install ripgrep")

        replaced = build_app(
            settings=stubbed_app.settings,
            vault_root=stubbed_app.vault_root,
            chunker=stubbed_app.chunker,
            store=stubbed_app.store,
            ripgrep=_TimedOutFallback(),
        )

        result = await _search_regex_impl(replaced, pattern="(a+)+$", glob=None, limit=5)

        assert result == {
            "error": {
                "type": "ValueError",
                "message": "regex fallback timed out -- install ripgrep",
            }
        }

    @pytest.mark.asyncio
    async def test_results_are_sandbox_wrapped(
        self, indexed_app: DatacronApp, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Build a fake SearchResult against a real indexed chunk
        chunks = await indexed_app.store.list_chunks_for_note(
            (await indexed_app.vault_reader.list_notes())[0].id
        )
        chunk = chunks[0]
        stub = _StubRipgrep([SearchResult(chunk=chunk, score=1.0, snippet="hit **term** line")])
        replaced = build_app(
            settings=indexed_app.settings,
            vault_root=indexed_app.vault_root,
            chunker=indexed_app.chunker,
            store=indexed_app.store,
            ripgrep=stub,
        )
        result = await _search_regex_impl(replaced, pattern="x", glob=None, limit=5)
        assert "error" not in result
        assert result["returned"] == 1
        assert result["results"][0]["snippet"].startswith('<vault_content path="')
        assert "**term**" in result["results"][0]["snippet"]


# ---------------------------------------------------------------------------
# get_backlinks
# ---------------------------------------------------------------------------


class TestGetBacklinks:
    @pytest.mark.asyncio
    async def test_unresolved_target_returns_empty_list(self, indexed_app: DatacronApp) -> None:
        result = await _get_backlinks_impl(indexed_app, target="Phantom Note", limit=10)
        assert "error" not in result
        assert result["resolved_note_id"] is None
        assert result["results"] == []
        assert result["returned"] == 0

    @pytest.mark.asyncio
    async def test_empty_target_returns_error(self, indexed_app: DatacronApp) -> None:
        result = await _get_backlinks_impl(indexed_app, target="   ", limit=10)
        assert "error" in result

    @pytest.mark.asyncio
    async def test_resolves_target_and_finds_known_backlinks(
        self, indexed_app: DatacronApp
    ) -> None:
        # The demo vault: welcome.md links to [[Important Note]],
        # nested-thoughts.md links to [[Welcome]],
        # important-note.md links to [[Welcome]].
        result = await _get_backlinks_impl(
            indexed_app, target="Welcome to the Demo Vault", limit=20
        )
        assert "error" not in result
        assert result["resolved_note_id"] is not None
        source_paths = {row["source_note_rel_path"] for row in result["results"]}
        assert {"important-note.md", "subfolder/nested-thoughts.md"} <= source_paths

    @pytest.mark.asyncio
    async def test_backlinks_resolve_through_aliases(self, indexed_app: DatacronApp) -> None:
        # welcome.md has alias "Welcome" - passing the alias must resolve and
        # surface incoming wikilinks (including those written as [[Welcome]]).
        result = await _get_backlinks_impl(indexed_app, target="Welcome", limit=20)
        assert "error" not in result
        assert result["resolved_note_id"] is not None
        source_paths = {row["source_note_rel_path"] for row in result["results"]}
        assert "important-note.md" in source_paths

    @pytest.mark.asyncio
    async def test_excludes_target_self(self, indexed_app: DatacronApp) -> None:
        """A note must never appear as its own backlink even if it references itself."""
        welcome = indexed_app.vault_root / "welcome.md"
        welcome.write_text(
            welcome.read_text(encoding="utf-8") + "\nSee also [[Welcome]] itself.\n",
            encoding="utf-8",
        )
        note = await indexed_app.vault_reader.read_note(welcome)
        chunks = indexed_app.chunker.chunk(note)
        assert any("Welcome" in chunk.wikilinks_out for chunk in chunks), "no self-link"
        await indexed_app.store.upsert_note(note, chunks)

        result = await _get_backlinks_impl(
            indexed_app, target="Welcome to the Demo Vault", limit=20
        )

        assert "error" not in result
        assert result["resolved_note_id"] is not None
        source_paths = {row["source_note_rel_path"] for row in result["results"]}
        assert "important-note.md" in source_paths
        assert "welcome.md" not in source_paths
        for row in result["results"]:
            assert row["source_note_id"] != result["resolved_note_id"]


class TestStaleNoteAdmission:
    @pytest.mark.asyncio
    async def test_search_text_does_not_publish_deleted_or_excluded_notes(
        self,
        stale_admission_app: tuple[DatacronApp, str, frozenset[str]],
    ) -> None:
        app, _target_id, stale_paths = stale_admission_app
        indexed = await app.store.search(_STALE_ADMISSION_TERM, limit=20)
        assert {result.chunk.note_rel_path for result in indexed} == stale_paths

        result = await _search_text_impl(app, query=_STALE_ADMISSION_TERM, limit=20)

        assert "error" not in result
        assert result["returned"] == 0
        assert result["results"] == []

    @pytest.mark.asyncio
    async def test_search_regex_does_not_publish_deleted_or_excluded_notes(
        self,
        stale_admission_app: tuple[DatacronApp, str, frozenset[str]],
    ) -> None:
        app, _target_id, stale_paths = stale_admission_app
        stub = app.ripgrep
        assert isinstance(stub, _StubRipgrep)
        assert {result.chunk.note_rel_path for result in stub._results} == stale_paths

        result = await _search_regex_impl(
            app,
            pattern=_STALE_ADMISSION_TERM,
            glob=None,
            limit=20,
        )

        assert "error" not in result
        assert result["returned"] == 0
        assert result["results"] == []

    @pytest.mark.asyncio
    async def test_backlinks_do_not_publish_deleted_or_excluded_sources(
        self,
        stale_admission_app: tuple[DatacronApp, str, frozenset[str]],
    ) -> None:
        app, target_id, stale_paths = stale_admission_app
        indexed = await app.store.list_chunks_with_wikilinks()
        assert stale_paths <= {chunk.note_rel_path for chunk in indexed}

        result = await _get_backlinks_impl(app, target=target_id, limit=20)

        assert "error" not in result
        assert result["resolved_note_id"] == target_id
        assert result["returned"] == 0
        assert result["results"] == []


_SCOPE_PROJECT_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WXC"
_SCOPE_PERSON_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WXD"
_SCOPE_ANCHOR: Final[str] = "scopetoolanchor"


@pytest.mark.asyncio
async def test_search_text_scopes_by_folder_tags_and_frontmatter(tmp_vault: Path) -> None:
    _write_temporal_note(
        tmp_vault,
        rel_path="projects/alpha.md",
        note_id=_SCOPE_PROJECT_ID,
        title="Alpha project",
        confidence="high",
        supersedes=[],
        body=f"{_SCOPE_ANCHOR} project body",
    )
    _write_temporal_note(
        tmp_vault,
        rel_path="people/bob.md",
        note_id=_SCOPE_PERSON_ID,
        title="Bob",
        confidence="low",
        supersedes=[],
        body=f"{_SCOPE_ANCHOR} person body",
    )
    settings = Settings(
        read_paths=[tmp_vault],
        vault_root=tmp_vault,
        max_result_count=20,
        max_result_tokens=8000,
    )
    store = SQLiteFTS5Store()
    await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
    app = build_app(settings=settings, vault_root=tmp_vault, chunker=MarkdownChunker(), store=store)
    try:
        unscoped = await _search_text_impl(app, query=_SCOPE_ANCHOR, limit=10)
        assert "filters" not in unscoped
        assert sorted(result["note_rel_path"] for result in unscoped["results"]) == [
            "people/bob.md",
            "projects/alpha.md",
        ]

        scoped = await _search_text_impl(
            app,
            query=_SCOPE_ANCHOR,
            limit=10,
            folder="projects/",
            tags=["Memory"],
            frontmatter={"confidence": "high"},
        )
        assert scoped["filters"] == {
            "folder": "projects",
            "tags": ["memory"],
            "frontmatter": {"confidence": "high"},
        }
        assert [result["note_rel_path"] for result in scoped["results"]] == ["projects/alpha.md"]

        empty = await _search_text_impl(
            app,
            query=_SCOPE_ANCHOR,
            limit=10,
            folder="projects",
            frontmatter={"confidence": "low"},
        )
        assert empty["returned"] == 0
        assert empty["filters"] == {"folder": "projects", "frontmatter": {"confidence": "low"}}

        root_scope = await _search_text_impl(app, query=_SCOPE_ANCHOR, limit=10, folder="")
        assert "filters" not in root_scope
        assert root_scope["returned"] == 2

        escape = await _search_text_impl(app, query=_SCOPE_ANCHOR, limit=10, folder="..")
        assert escape["error"]["type"] == "PathConfinementError"

        invalid = await _search_text_impl(
            app, query=_SCOPE_ANCHOR, limit=10, frontmatter={"   ": "value"}
        )
        assert invalid["error"]["message"] == "frontmatter keys must be non-empty"
    finally:
        await store.close()


_GROUP_MULTI_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WXE"
_GROUP_SINGLE_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WXF"
_GROUP_ANCHOR: Final[str] = "grouptoolanchor"


@pytest.mark.asyncio
async def test_search_text_groups_results_by_note_on_request(tmp_vault: Path) -> None:
    _write_temporal_note(
        tmp_vault,
        rel_path="projects/multi.md",
        note_id=_GROUP_MULTI_ID,
        title="Multi section",
        confidence="high",
        supersedes=[],
        body=(
            f"## One\n\n{_GROUP_ANCHOR} first section.\n\n"
            f"## Two\n\n{_GROUP_ANCHOR} second section.\n\n"
            f"## Three\n\n{_GROUP_ANCHOR} third section.\n"
        ),
    )
    _write_temporal_note(
        tmp_vault,
        rel_path="projects/single.md",
        note_id=_GROUP_SINGLE_ID,
        title="Single section",
        confidence="high",
        supersedes=[],
        body=f"{_GROUP_ANCHOR} only once.\n",
    )
    settings = Settings(
        read_paths=[tmp_vault],
        vault_root=tmp_vault,
        max_result_count=20,
        max_result_tokens=8000,
    )
    store = SQLiteFTS5Store()
    await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
    app = build_app(settings=settings, vault_root=tmp_vault, chunker=MarkdownChunker(), store=store)
    try:
        flat = await _search_text_impl(app, query=_GROUP_ANCHOR, limit=10)
        assert "grouped_by_note" not in flat
        assert flat["returned"] == 4
        assert all("note_matches" not in result for result in flat["results"])

        grouped = await _search_text_impl(app, query=_GROUP_ANCHOR, limit=10, group_by_note=True)
        assert grouped["grouped_by_note"] is True
        assert grouped["returned"] == 2
        by_path = {result["note_rel_path"]: result for result in grouped["results"]}
        assert by_path["projects/multi.md"]["note_matches"] == 3
        assert by_path["projects/single.md"]["note_matches"] == 1
        # The surviving chunk of each note is its best-ranked one, in flat order.
        first_flat: dict[str, str] = {}
        for result in flat["results"]:
            first_flat.setdefault(result["note_rel_path"], result["chunk_id"])
        assert [result["chunk_id"] for result in grouped["results"]] == list(first_flat.values())

        bounded = await _search_text_impl(app, query=_GROUP_ANCHOR, limit=1, group_by_note=True)
        assert bounded["returned"] == 1
        assert bounded["limit_applied"] == 1
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_grouping_is_not_starved_by_one_note_with_many_matching_sections(
    tmp_vault: Path,
) -> None:
    """A hub note filling the chunk window must not hide the other matching notes.

    The window is counted in chunks and grouping collapses them into notes, so a
    note with more matching sections than the window returned one note where
    three matched, with no truncation flag.
    """
    hub_body = "".join(
        f"## Section {index}\n\n{_GROUP_ANCHOR} {_GROUP_ANCHOR} {_GROUP_ANCHOR}\n\n"
        for index in range(20)
    )
    _write_temporal_note(
        tmp_vault,
        rel_path="projects/hub.md",
        note_id=_GROUP_MULTI_ID,
        title=f"Hub {_GROUP_ANCHOR}",
        confidence="high",
        supersedes=[],
        body=hub_body,
    )
    _write_temporal_note(
        tmp_vault,
        rel_path="projects/single.md",
        note_id=_GROUP_SINGLE_ID,
        title="Single section",
        confidence="high",
        supersedes=[],
        body=f"A long paragraph of unrelated words that mentions {_GROUP_ANCHOR} once.\n",
    )
    settings = Settings(
        read_paths=[tmp_vault],
        vault_root=tmp_vault,
        max_result_count=20,
        max_result_tokens=8000,
    )
    store = SQLiteFTS5Store()
    await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
    app = build_app(settings=settings, vault_root=tmp_vault, chunker=MarkdownChunker(), store=store)
    try:
        grouped = await _search_text_impl(app, query=_GROUP_ANCHOR, limit=2, group_by_note=True)

        assert {result["note_rel_path"] for result in grouped["results"]} == {
            "projects/hub.md",
            "projects/single.md",
        }
    finally:
        await store.close()


_LEAK_TITLE_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WXG"
_LEAK_HEADING_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WXH"
_LEAK_MARKER: Final[str] = "Sup3rSecretValue"


async def _open_search_app(tmp_vault: Path) -> tuple[DatacronApp, SQLiteFTS5Store]:
    settings = Settings(
        read_paths=[tmp_vault],
        vault_root=tmp_vault,
        max_result_count=20,
        max_result_tokens=8000,
    )
    store = SQLiteFTS5Store()
    await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
    app = build_app(settings=settings, vault_root=tmp_vault, chunker=MarkdownChunker(), store=store)
    return app, store


@pytest.mark.asyncio
async def test_search_text_redacts_a_secret_carried_by_a_title_or_heading(
    tmp_vault: Path,
) -> None:
    """A context excerpt has no chunk body to compare against, so it needs its own guard."""
    _write_temporal_note(
        tmp_vault,
        rel_path="runbook.md",
        note_id=_LEAK_TITLE_ID,
        title=f"Gateway runbook password: {_LEAK_MARKER}",
        confidence="high",
        supersedes=[],
        body="Restart the service and check the expiry date.\n",
    )
    _write_temporal_note(
        tmp_vault,
        rel_path="recovery.md",
        note_id=_LEAK_HEADING_ID,
        title="Recovery guide",
        confidence="high",
        supersedes=[],
        body=(
            f"## Recovery password: {_LEAK_MARKER}\n\nSteps follow.\n\n"
            "## Rollout\n\nUnrelated prose here.\n"
        ),
    )
    app, store = await _open_search_app(tmp_vault)
    try:
        result = await _search_text_impl(app, query="password", limit=10)
        assert result["returned"] > 0
        assert _LEAK_MARKER not in json.dumps(result)
        assert "[REDACTED]" in json.dumps(result["results"])
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_note_matches_is_not_capped_by_the_overfetch_window(tmp_vault: Path) -> None:
    sections = "\n\n".join(
        f"## Section {index}\n\nwindowanchor body {index}." for index in range(12)
    )
    _write_temporal_note(
        tmp_vault,
        rel_path="projects/many.md",
        note_id=_SCOPE_PROJECT_ID,
        title="Many sections",
        confidence="high",
        supersedes=[],
        body=f"{sections}\n",
    )
    app, store = await _open_search_app(tmp_vault)
    try:
        counts = {}
        for limit in (1, 2, 5, 20):
            payload = await _search_text_impl(
                app, query="windowanchor", limit=limit, group_by_note=True
            )
            assert payload["returned"] == 1
            counts[limit] = payload["results"][0]["note_matches"]
        # The count describes the note, so it cannot move with the caller's limit.
        assert set(counts.values()) == {12}, counts
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_backlink_sources_read_each_parent_note_once(
    indexed_app: DatacronApp, tmp_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three chunks of one source note linking to the hub cost one parent read, not three."""
    hub = tmp_vault / "hub.md"
    hub.write_text("---\nid: 01J5H0B0000000000000000001\n---\n# Hub\n\nTarget.\n", encoding="utf-8")
    source = tmp_vault / "source.md"
    source.write_text(
        "---\nid: 01J5S0C0000000000000000001\n---\n"
        "# Source\n\n## One\n\nSee [[Hub]] first.\n\n## Two\n\nSee [[Hub]] again.\n\n"
        "## Three\n\nSee [[Hub]] once more.\n",
        encoding="utf-8",
    )
    for path in (hub, source):
        note = await indexed_app.vault_reader.read_note(path)
        await indexed_app.store.upsert_note(note, indexed_app.chunker.chunk(note))
    # Resolving the target rebuilds the alias index from every note, so only the reads
    # made while the sources are protected are counted.
    protected_reads: list[str] = []
    inside_protection = False
    original_read = indexed_app.vault_reader.read_note

    async def counting_read(path: Path) -> Note:
        if inside_protection:
            protected_reads.append(path.name)
        return await original_read(path)

    async def marking_protect(app: DatacronApp, results: list[SearchResult]) -> list[SearchResult]:
        nonlocal inside_protection
        inside_protection = True
        try:
            return await protect_results(app, results)
        finally:
            inside_protection = False

    monkeypatch.setattr(indexed_app.vault_reader, "read_note", counting_read)
    monkeypatch.setattr("datacron.mcp.tools.search.protect_results", marking_protect)

    result = await _get_backlinks_impl(indexed_app, target="Hub", limit=10)

    assert "error" not in result
    assert result["returned"] == 3
    assert {row["source_note_rel_path"] for row in result["results"]} == {"source.md"}
    assert protected_reads == ["source.md"]


@pytest.mark.asyncio
async def test_backlinks_resolve_path_style_and_suffixed_wikilinks(
    indexed_app: DatacronApp, tmp_vault: Path
) -> None:
    """``[[folder/note]]`` and ``[[note.md]]`` name the same note as ``[[note]]``.

    Only titles, stems and aliases were indexed, so a note linked by path, as
    Obsidian writes when two notes share a stem and the documentation recommends,
    vanished from its own backlinks with truncated=False.
    """
    target = tmp_vault / "projects" / "project-state.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "---\nid: 01J5H0B0000000000000000002\n---\n# State\n\nBody.\n", encoding="utf-8"
    )
    sources = {
        "by-stem.md": "See [[project-state]].",
        "by-path.md": "See [[projects/project-state|the state]].",
        "by-suffix.md": "See [[project-state.md]].",
    }
    paths = [target]
    for index, (name, line) in enumerate(sources.items()):
        path = tmp_vault / name
        path.write_text(
            f"---\nid: 01J5S0C000000000000000001{index}\n---\n# {name}\n\n{line}\n",
            encoding="utf-8",
        )
        paths.append(path)
    for path in paths:
        note = await indexed_app.vault_reader.read_note(path)
        await indexed_app.store.upsert_note(note, indexed_app.chunker.chunk(note))

    result = await _get_backlinks_impl(indexed_app, target="projects/project-state", limit=10)

    assert "error" not in result, result
    assert {row["source_note_rel_path"] for row in result["results"]} == set(sources)


@pytest.mark.asyncio
async def test_search_text_surfaces_freshness_only_when_review_windows_declared(
    tmp_path: Path,
) -> None:
    note_rel = "_memory/facts/2026-01-01-stale.md"
    note_id = "01J5S0C0000000000000000099"
    note_text = (
        f"---\nid: {note_id}\ntitle: Windowed fact\ntags:\n- memory/fact\n"
        "last_verified: 2020-01-01\n---\n# Windowed fact\n\nSearchableWindowToken.\n"
    )

    windowed_vault = tmp_path / "windowed"
    windowed_vault.mkdir()
    (windowed_vault / ".datacron").mkdir()
    (windowed_vault / ".datacron" / "VAULT.yaml").write_text(
        "organization:\n  scope: _memory\n  rules:\n"
        "    - tag: memory/fact\n      folder: _memory/facts\n      review_after_days: 30\n",
        encoding="utf-8",
    )
    (windowed_vault / "_memory" / "facts").mkdir(parents=True)
    (windowed_vault / note_rel).write_text(note_text, encoding="utf-8")

    plain_vault = tmp_path / "plain"
    plain_vault.mkdir()
    (plain_vault / "_memory" / "facts").mkdir(parents=True)
    (plain_vault / note_rel).write_text(note_text, encoding="utf-8")

    for vault, expect_freshness in ((windowed_vault, True), (plain_vault, False)):
        settings = Settings(read_paths=[vault], write_paths=[vault], vault_root=vault)
        store = SQLiteFTS5Store()
        await store.open(vault / ".datacron" / "index" / "datacron.db")
        try:
            app = build_app(
                settings=settings, vault_root=vault, chunker=MarkdownChunker(), store=store
            )
            note = await app.vault_reader.read_note(vault / note_rel)
            await store.upsert_note(note, app.chunker.chunk(note))
            payload = await _search_text_impl(app, query="SearchableWindowToken", limit=10)
            assert payload["returned"] == 1
            row = payload["results"][0]
            if expect_freshness:
                assert row["freshness"]["status"] == "stale"
            else:
                assert "freshness" not in row
        finally:
            await store.close()
