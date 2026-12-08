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
"""A new note named after a registered subject, but not tagged with it, is flagged."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from datacron.core.config import Settings
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import _create_note_ai_impl
from datacron.mcp.tools.essential import _remember_impl
from datacron.mcp.tools.subject_state import FOLD_GUIDANCE, NAME_SUBJECT_GUIDANCE
from datacron.organization.rules import strip_iso_date_prefix

_STATE_NOTE = "_memory/subjects/heimdall/heimdall.md"
_SUBJECT_FOLDER = "_memory/subjects/heimdall"
_FACT_PATH = "_memory/facts/2026-09-25-heimdall-x.md"
_POLICY = {
    "scope": "_memory",
    "rules": [
        {"tag": "project/heimdall", "folder": _SUBJECT_FOLDER},
        {"tag": "memory/fact", "folder": "_memory/facts"},
        {"tag": "memory/project", "folder": "_memory/projects"},
    ],
    "tags": {
        "placement_namespace": "memory",
        "subject_namespace": "project",
        "subjects": [{"tag": "project/heimdall", "aliases": ["heimdall.next"]}],
        "allowed_namespaces": ["kind"],
    },
}


@pytest.fixture
async def app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    config_path = tmp_vault / ".datacron" / "VAULT.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    document: dict[str, Any] = {}
    if config_path.exists():
        document = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    document["organization"] = _POLICY
    config_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    settings = Settings(
        read_paths=[tmp_vault],
        write_paths=[tmp_vault],
        vault_root=tmp_vault,
        max_result_count=20,
        max_result_tokens=8000,
    )
    store = SQLiteFTS5Store()
    await store.open(tmp_vault / ".datacron" / "index" / "datacron.db")
    try:
        yield build_app(
            settings=settings, vault_root=tmp_vault, chunker=MarkdownChunker(), store=store
        )
    finally:
        await store.close()


async def _create(
    app: DatacronApp,
    rel_path: str,
    tags: list[str],
    body: str = "# Note\n",
    last_verified: str | None = None,
) -> dict[str, Any]:
    return await _create_note_ai_impl(
        app,
        rel_path=rel_path,
        title="Heimdall state" if rel_path == _STATE_NOTE else "Note",
        body=body,
        origin="ai",
        confidence="high",
        tags=tags,
        last_verified=last_verified,
    )


async def test_an_untagged_note_named_after_a_subject_is_flagged(app: DatacronApp) -> None:
    result = await _create(app, _FACT_PATH, ["memory/fact"])

    assert result["indexed"] is True
    guidance = result["organization"]
    assert guidance["name_subject"] == "project/heimdall"
    assert guidance["next_step"] == NAME_SUBJECT_GUIDANCE
    assert "subject" not in guidance


async def test_a_note_tagged_with_the_subject_keeps_the_fold_guidance(app: DatacronApp) -> None:
    state = await _create(
        app,
        _STATE_NOTE,
        ["memory/project", "project/heimdall", "kind/development"],
        body="# Heimdall\n\n## Etat date\n\nCurrent.\n",
        last_verified="2026-09-01",
    )
    assert "error" not in state

    result = await _create(app, _FACT_PATH, ["memory/fact", "project/heimdall"])

    guidance = result["organization"]
    assert guidance["next_step"] == FOLD_GUIDANCE
    assert "name_subject" not in guidance


async def test_a_note_outside_the_organization_scope_is_not_flagged(app: DatacronApp) -> None:
    result = await _create(app, "notes/2026-09-25-heimdall-x.md", ["memory/fact"])

    assert "error" not in result
    assert "name_subject" not in result.get("organization", {})


async def test_an_untagged_note_matching_no_subject_carries_no_hint(app: DatacronApp) -> None:
    result = await _create(app, "_memory/facts/2026-09-25-rust.md", ["memory/fact"])

    assert "error" not in result
    guidance = result.get("organization", {})
    assert "name_subject" not in guidance
    assert "next_step" not in guidance


async def test_a_state_note_tag_without_a_subject_tag_is_not_flagged(app: DatacronApp) -> None:
    result = await _create(
        app,
        "_memory/projects/2026-09-25-heimdall-state.md",
        ["memory/project", "kind/development"],
    )

    assert "error" not in result
    assert "name_subject" not in result.get("organization", {})


async def test_a_guidance_failure_never_fails_the_committed_write(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch, tmp_vault: Path
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("guidance exploded")

    monkeypatch.setattr("datacron.mcp.tools.subject_state.untagged_name_subject", broken)

    result = await _create(app, _FACT_PATH, ["memory/fact"])

    assert "error" not in result
    assert result["indexed"] is True
    assert "organization" not in result
    assert (tmp_vault / _FACT_PATH).is_file()


async def test_a_history_note_is_not_flagged(app: DatacronApp) -> None:
    result = await _create(app, "_memory/facts/heimdall-history-2025.md", ["memory/fact"])

    assert "error" not in result
    assert "name_subject" not in result.get("organization", {})


async def test_a_backslash_path_is_flagged_like_a_posix_path(app: DatacronApp) -> None:
    result = await _create(app, "_memory\\facts\\2026-09-25-heimdall-x.md", ["memory/fact"])

    assert "error" not in result
    assert result["organization"]["name_subject"] == "project/heimdall"


async def test_the_essential_remember_receipt_carries_no_organization_key(
    app: DatacronApp,
) -> None:
    receipt = await _remember_impl(app, content="Heimdall build notes.", kind="fact")

    assert "error" not in receipt
    assert receipt["created"] is True
    assert strip_iso_date_prefix(Path(receipt["rel_path"]).stem).startswith("heimdall")
    assert "organization" not in receipt
