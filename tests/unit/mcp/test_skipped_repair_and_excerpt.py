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
"""A skipped repair is announced, and an excerpt survives redaction and common words."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from contextlib import closing
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.types import CallToolResult

from datacron.core.config import Settings
from datacron.indexing import fts5_store
from datacron.mcp.server import DatacronApp, build_app, create_server
from datacron.mcp.tools import advisory, search
from datacron.mcp.tools.essential import _match_terms
from datacron.mcp.tools.read import ExcerptFocus, _get_note_impl
from datacron.mcp.tools.search import _get_backlinks_impl, _search_text_impl

_FILLER = "ordinary filler sentence about nothing\n"


@pytest.fixture
async def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[DatacronApp]:
    monkeypatch.setattr(fts5_store, "DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS", 0.2)
    vault = tmp_path.resolve()
    (vault / "target.md").write_text("# Target\n", encoding="utf-8")
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        repair_min_interval_seconds=0.0,
    )
    opened = build_app(settings=settings, vault_root=vault)
    (vault / ".datacron" / "index").mkdir(parents=True)
    await opened.store.open(vault / ".datacron" / "index" / "datacron.db")
    await _search_text_impl(opened, query="Target", limit=5)
    yield opened
    await opened.store.close()


async def test_a_repair_skipped_for_a_peer_is_announced(app: DatacronApp) -> None:
    (app.vault_root / "new.md").write_text("# New\n\nSee [[Target]].\n", encoding="utf-8")
    database = app.vault_root / ".datacron" / "index" / "datacron.db"
    server = create_server(app)

    with closing(sqlite3.connect(database, isolation_level=None)) as peer:
        peer.execute("BEGIN IMMEDIATE")
        found = await _search_text_impl(app, query="Target", limit=5)
        backlinks = await _get_backlinks_impl(app, target="Target", limit=5)
        listed = cast("CallToolResult", await server.call_tool("list_notes", {}))
        peer.execute("COMMIT")
    healed = await _search_text_impl(app, query="Target", limit=5)

    assert found["index_repair_skipped"] is True
    assert backlinks["index_repair_skipped"] is True
    assert (listed.structured_content or {})["index_repair_skipped"] is True
    assert "index_repair_skipped" not in healed


async def test_an_excerpt_finds_the_match_below_a_redacted_key(app: DatacronApp) -> None:
    body = "MIIEsecretkeymaterial0123456789\n" * 100
    head = f"# Keys\n\n-----BEGIN RSA PRIVATE KEY-----\n{body}-----END RSA PRIVATE KEY-----\n"
    text = head + _FILLER * 100 + "the quasar is calibrated\n" + _FILLER * 200
    (app.vault_root / "keys.md").write_text(text, encoding="utf-8")
    line = text.splitlines().index("the quasar is calibrated") + 1

    payload = await _get_note_impl(
        app,
        id_or_path="keys.md",
        fmt="full",
        limit=1000,
        focus=ExcerptFocus(line_start=line, line_end=line, terms=("quasar",)),
    )

    assert "quasar is calibrated" in payload["content"]
    assert "secretkeymaterial" not in payload["content"]


def test_common_question_words_do_not_compete_with_the_highlighted_ones() -> None:
    assert _match_terms("the **quasar** runs", "pour quelle version est le quasar") == ("quasar",)
    assert _match_terms("no highlight", "quelle version") == ("quelle", "version")


def test_an_author_bold_run_does_not_stand_for_the_search_highlight() -> None:
    redacted = "see **Important** before the calibration"

    assert _match_terms(redacted, "quasar calibration") == ("quasar", "calibration")


async def test_a_confirmed_scan_keeps_the_skipped_repair(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def skipped(opened: DatacronApp) -> None:
        collector = search._SKIPPED_REPAIRS.get()
        assert collector is not None
        collector.append("locked")

    async def confirm(*args: object, **kwargs: object) -> dict[str, Any]:
        return {"mode": "confirm"}

    monkeypatch.setattr(advisory, "_repair_index_on_read", skipped)
    monkeypatch.setattr(advisory, "_client_supports_form_elicitation", lambda ctx: True)
    monkeypatch.setattr(advisory, "_elicit_first_candidate", confirm)

    result = await advisory._contradiction_scan_impl(app)

    assert result["index_repair_skipped"] is True
