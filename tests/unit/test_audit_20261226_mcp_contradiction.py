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
"""The contradiction scan survives what follows an accepted elicitation form."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Final

import pytest
from mcp.client import Client
from mcp.types import ElicitRequestParams, ElicitResult

from datacron import contradictions
from datacron.core.config import Settings
from datacron.core.frontmatter import serialize
from datacron.core.models import Note
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app, create_server
from datacron.mcp.tools.advisory import _contradiction_scan_impl

_OLD: Final[str] = "_memory/facts/employer-old.md"
_NEW: Final[str] = "_memory/facts/employer-current.md"
_MAX_SECTIONS: Final[int] = 4096


def _write(vault: Path, rel_path: str, note_id: str, body: str) -> Path:
    target = vault / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    meta = {"id": note_id, "title": target.stem, "tags": ["memory"]}
    target.write_text(serialize(meta, body), encoding="utf-8", newline="")
    return target


def _write_pair(vault: Path, *, filler: str = "") -> None:
    _write(
        vault,
        _OLD,
        "01HQXR7K9YZ8M2N3PQRSTV4WX5",
        "# Employer history\n\n## Employer 2026-07-10\n\n"
        f"The Windows engineering employer is Tailspin for the platform team.\n{filler}",
    )
    _write(
        vault,
        _NEW,
        "01HQXR7K9YZ8M2N3PQRSTV4WX6",
        "# Employer update\n\n## Employer 2026-07-15\n\n"
        "CORRECTION: The Windows engineering employer is Woodgrove and replaces "
        "the old Tailspin statement for the platform team.\n",
    )


async def _build(vault: Path) -> DatacronApp:
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        repair_min_interval_seconds=0,
        redact_secrets="off",
    )
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db")
    return build_app(settings=settings, vault_root=vault, chunker=MarkdownChunker(), store=store)


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[DatacronApp]:
    opened = await _build(tmp_path)
    try:
        yield opened
    finally:
        await opened.store.close()


async def _scan(app: DatacronApp, content: dict[str, Any], before: Any = None) -> Any:
    async def answer(context: Any, params: ElicitRequestParams) -> ElicitResult:
        del context, params
        if before is not None:
            before()
        return ElicitResult(action="accept", content=content)

    async with Client(create_server(app), mode="legacy", elicitation_callback=answer) as client:
        return await client.call_tool("contradiction_scan", {"mode": "scan"})


async def test_an_unbuildable_choice_keeps_the_scan(app: DatacronApp) -> None:
    _write_pair(app.vault_root)

    result = await _scan(app, {"classification": "RAFFINEMENT", "scope": "whole_note"})

    assert not result.is_error, result.content
    payload = result.structured_content
    assert payload["elicitation_action"] == "rejected"
    assert "CONTRADICTION" in payload["elicitation_reason"]
    assert payload["candidate_count"] >= 1
    assert payload["limits"]["max_sections"] == _MAX_SECTIONS


async def test_a_confirmation_over_budget_keeps_the_scan(app: DatacronApp) -> None:
    _write_pair(app.vault_root, filler="The platform team notes go on.\n" * 1500)

    result = await _scan(app, {"classification": "CONTRADICTION", "scope": "section"})

    assert not result.is_error, result.content
    payload = result.structured_content
    assert payload["elicitation_action"] == "rejected"
    assert "budget" in payload["elicitation_reason"]
    assert payload["candidate_count"] >= 1


async def test_a_note_changed_since_the_scan_asks_for_a_new_scan(app: DatacronApp) -> None:
    _write_pair(app.vault_root)

    def edit() -> None:
        target = app.vault_root / _OLD
        target.write_text(target.read_text(encoding="utf-8") + "\nEdited.\n", encoding="utf-8")

    result = await _scan(app, {"classification": "CONTRADICTION", "scope": "section"}, edit)

    assert result.is_error
    text = result.content[0].text
    assert "scan" in text
    assert "cs2:" not in text


async def test_a_note_that_cannot_be_opened_does_not_fail_the_scan(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_pair(app.vault_root)
    first = await _contradiction_scan_impl(app)
    assert first["candidate_count"] >= 1
    await app.store.close()
    reopened = await _build(app.vault_root)
    original = reopened.vault_reader.read_note

    async def read_note(path: Path) -> Note:
        if path.name == Path(_NEW).name:
            raise PermissionError("locked by another program")
        return await original(path)

    monkeypatch.setattr(reopened.vault_reader, "read_note", read_note)
    try:
        result = await _contradiction_scan_impl(reopened)
    finally:
        await reopened.store.close()

    assert "error" not in result, result
    assert any("unreadable" in (item.get("manual_action") or "") for item in result["candidates"])


def _first_token(value: Any) -> str | None:
    if isinstance(value, dict):
        token = value.get("proposal_token")
        if isinstance(token, str):
            return token
        value = list(value.values())
    if isinstance(value, list):
        return next((found for item in value if (found := _first_token(item))), None)
    return None


async def test_a_target_changed_after_the_rescan_raises_the_stale_proposal_error(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_pair(app.vault_root)
    token = _first_token(await _contradiction_scan_impl(app))
    assert token is not None
    found: list[bool] = []
    original_find = contradictions._find_proposal
    original_read = contradictions._read_note

    def find(*args: Any, **kwargs: Any) -> Any:
        proposal = original_find(*args, **kwargs)
        found.append(proposal is not None)
        return proposal

    async def read(app_: DatacronApp, rel_path: str) -> Note:
        note = await original_read(app_, rel_path)
        # Only the read that follows the rescan sees the edit.
        return note.model_copy(update={"content_hash": "0" * 64}) if found else note

    monkeypatch.setattr(contradictions, "_find_proposal", find)
    monkeypatch.setattr(contradictions, "_read_note", read)

    with pytest.raises(contradictions.StaleProposalError) as refused:
        await contradictions.confirm_proposal(app, token)

    assert "contradiction_scan(mode='scan')" in str(refused.value)
    assert found == [True]
