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
"""Audit 2026-12-08, lot D: MCP tool error paths, wording and refusals."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from datacron.core.config import Settings
from datacron.core.paths import sidecar_index_db
from datacron.core.vault import DuplicateNoteIdentityError
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app, create_server
from datacron.mcp.tools import essential as essential_module
from datacron.mcp.tools import search as search_module
from datacron.mcp.tools.essential import (
    _REFUSAL_NO_WRITABLE_PATH,
    _what_changed_impl,
)
from datacron.mcp.tools.organization import _apply_organization_manifest_impl
from datacron.mcp.tools.runbook import RUNBOOK_CAPTURE_DESCRIPTION, _runbook_capture_impl
from datacron.mcp.tools.search import _get_backlinks_impl
from datacron.mcp.tools.write_validation import _WRITES_DISABLED_MESSAGE

from . import test_runbook_capture as runbook_fixtures

_LIMIT = 10
_NOTE_ID = "01J00000000000000000000099"
_ALPHA_ID = "01J00000000000000000000001"
_BETA_ID = "01J00000000000000000000002"
_RESTORE_SENTENCE = (
    "to_hash is the before_hash of a get_note_history entry whose restore_available is true."
)
_WRITE_STEP_FRAGMENTS = (
    "the user reruns the Datacron installer",
    "Datacron Companion > MCP Clients",
    "Let these assistants write notes (only in _memory, _drafts and _journal)",
    "clicks Configure,",
    "restarts the MCP client",
)
_ROUTING_SENTENCE = "goes to create_note_ai or append_journal"
_CREDENTIAL_SOURCE = "ticket 42 password=Hunter2Hunter2"
_HEX_64 = "a" * 64


@pytest.fixture
async def app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    settings = Settings(
        read_paths=[tmp_vault],
        write_paths=[tmp_vault],
        vault_root=tmp_vault,
        repair_min_interval_seconds=0,
    )
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(tmp_vault))
    try:
        yield build_app(
            settings=settings, vault_root=tmp_vault, chunker=MarkdownChunker(), store=store
        )
    finally:
        await store.close()


# --- Q-7: get_backlinks and duplicate identities --------------------------------


def _duplicate() -> DuplicateNoteIdentityError:
    return DuplicateNoteIdentityError(_ALPHA_ID, "a/one.md", "b/two.md")


async def test_backlinks_resolution_reports_a_duplicate_identity_as_such(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def duplicate(_app: DatacronApp, _target: str) -> str | None:
        raise _duplicate()

    monkeypatch.setattr(search_module, "_resolve_backlink_target", duplicate)

    result = await _get_backlinks_impl(app, target="Alpha", limit=_LIMIT)

    assert result["error"]["code"] == "duplicate_note_identity"
    assert result["error"]["type"] == "DuplicateNoteIdentityError"


async def test_backlinks_scan_reports_a_duplicate_identity_as_such(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def duplicate(*_args: Any, **_kwargs: Any) -> Any:
        raise _duplicate()

    monkeypatch.setattr(search_module, "_find_backlink_sources", duplicate)

    result = await _get_backlinks_impl(app, target=_BETA_ID, limit=_LIMIT)

    assert result["error"]["code"] == "duplicate_note_identity"
    assert result["error"]["type"] == "DuplicateNoteIdentityError"


# --- Q-8: what_changed index refresh failure is logged --------------------------


async def test_what_changed_logs_a_failed_index_refresh_and_keeps_its_payload(
    app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(_app: DatacronApp) -> dict[str, Any]:
        raise RuntimeError("synthetic repair failure")

    monkeypatch.setattr(essential_module, "_repair_index_on_read", broken)

    with caplog.at_level(logging.WARNING, logger="datacron.mcp.tools"):
        changes = await _what_changed_impl(app, since="7d")

    assert "error" not in changes
    assert changes["coverage"]["index_refreshed"] is False
    assert "what_changed index refresh failed" in caplog.text


# --- UX-4-5, UX-1-3, UX-4-4: model-facing wording --------------------------------


async def test_revert_note_description_names_where_to_hash_comes_from(
    app: DatacronApp,
) -> None:
    tools = {tool.name: tool for tool in await create_server(app).list_tools()}

    description = tools["revert_note"].description or ""

    assert description.startswith("Use this")
    assert _RESTORE_SENTENCE in description


def test_the_write_refusals_tell_the_user_how_to_turn_writes_on() -> None:
    assert _WRITES_DISABLED_MESSAGE.startswith("writes disabled -- set DATACRON_WRITE_PATHS")
    assert "no writable path" in _REFUSAL_NO_WRITABLE_PATH
    for message in (_WRITES_DISABLED_MESSAGE, _REFUSAL_NO_WRITABLE_PATH):
        for fragment in _WRITE_STEP_FRAGMENTS:
            assert fragment in message


def test_the_runbook_description_routes_other_facts_elsewhere() -> None:
    assert _ROUTING_SENTENCE in RUNBOOK_CAPTURE_DESCRIPTION
    assert RUNBOOK_CAPTURE_DESCRIPTION.startswith("File one durable fact")


# --- T-8: a credential in the source of runbook_capture --------------------------


async def test_runbook_capture_refuses_a_secret_in_source_and_writes_nothing(
    tmp_vault: Path,
) -> None:
    async for opened in runbook_fixtures._open(tmp_vault, block_secret_writes=True):
        before = runbook_fixtures._read(opened, runbook_fixtures._TROUBLESHOOTING)
        listing_before = sorted(path.name for path in opened.vault_root.rglob("*.md"))

        receipt = await _runbook_capture_impl(
            opened,
            subject="mail",
            kind="error_fix",
            evidence="measured",
            source=_CREDENTIAL_SOURCE,
            fields={"symptom": "Login fails", "fix": "Restart the relay"},
            observed_on=runbook_fixtures._DAY,
        )

        assert "looks like a secret" in receipt["error"]["message"]
        assert "Hunter2" not in str(receipt)
        assert runbook_fixtures._read(opened, runbook_fixtures._TROUBLESHOOTING) == before
        assert sorted(path.name for path in opened.vault_root.rglob("*.md")) == listing_before


# --- T-5: apply_organization_manifest refusals and progress ----------------------


def _write_bundle(vault: Path, bundle_root: Path) -> tuple[Path, str, Path]:
    """Create one content-addressed move bundle outside the served vault."""
    config_path = vault / ".datacron" / "VAULT.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        "history_mode: full\n"
        "organization:\n"
        "  scope: orgscope\n"
        "  rules:\n"
        "    - tag: memory/fact\n"
        "      folder: orgscope/facts\n"
        "      naming: '{slug}'\n"
        "      max_kb: 120\n",
        encoding="utf-8",
        newline="\n",
    )
    source = vault / "orgscope" / "inbox" / "organization-item.md"
    source.parent.mkdir(parents=True)
    payload = (
        f"---\nid: {_NOTE_ID}\ntitle: Organization item\naliases: []\ntags:\n  - memory/fact\n"
        "---\n# Organization item\n\nbody\n"
    ).encode()
    source.write_bytes(payload)
    target = vault / "orgscope" / "facts" / "organization-item.md"
    digest = hashlib.sha256(payload).hexdigest()
    payload_root = bundle_root / "payloads"
    payload_root.mkdir(parents=True)
    (payload_root / f"{digest}.md").write_bytes(payload)
    manifest = {
        "schema": "organization-apply-v1",
        "operations": [
            {
                "kind": "move_replace_exact",
                "source": source.relative_to(vault).as_posix(),
                "target": target.relative_to(vault).as_posix(),
                "expected_sha256": digest,
                "expected": {"id": _NOTE_ID, "aliases": []},
                "payload_sha256": digest,
                "result": {"id": _NOTE_ID, "aliases": []},
            }
        ],
        "config": None,
    }
    manifest_path = bundle_root / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
        newline="\n",
    )
    return manifest_path, hashlib.sha256(manifest_path.read_bytes()).hexdigest(), target


@pytest.fixture
async def org_app(tmp_vault: Path, tmp_path: Path) -> AsyncIterator[tuple[DatacronApp, Path]]:
    manifest_path, _manifest_sha, _target = _write_bundle(tmp_vault, tmp_path / "bundle")
    settings = Settings(read_paths=[tmp_vault], write_paths=[tmp_vault], vault_root=tmp_vault)
    built = build_app(settings=settings, vault_root=tmp_vault)
    await built.store.open(sidecar_index_db(tmp_vault))
    try:
        yield built, manifest_path
    finally:
        await built.store.close()


async def _apply(app: DatacronApp, **kwargs: Any) -> dict[str, Any]:
    return await _apply_organization_manifest_impl(app, **kwargs)


async def test_a_relative_manifest_path_is_refused(org_app: tuple[DatacronApp, Path]) -> None:
    app, _manifest = org_app
    result = await _apply(
        app, manifest_path="manifest.json", expected_manifest_sha256=_HEX_64, mode="validate"
    )
    assert "must be absolute" in result["error"]["message"]


async def test_an_unknown_mode_is_refused(org_app: tuple[DatacronApp, Path]) -> None:
    app, manifest = org_app
    result = await _apply(
        app,
        manifest_path=str(manifest.resolve()),
        expected_manifest_sha256=_HEX_64,
        mode="dry",
    )
    assert "mode must be" in result["error"]["message"]


async def test_a_token_in_validate_mode_is_refused(org_app: tuple[DatacronApp, Path]) -> None:
    app, manifest = org_app
    result = await _apply(
        app,
        manifest_path=str(manifest.resolve()),
        expected_manifest_sha256=_HEX_64,
        mode="validate",
        confirmation_token=_HEX_64,
    )
    assert "must be null in validate mode" in result["error"]["message"]


async def test_apply_without_a_token_is_refused(org_app: tuple[DatacronApp, Path]) -> None:
    app, manifest = org_app
    result = await _apply(
        app,
        manifest_path=str(manifest.resolve()),
        expected_manifest_sha256=_HEX_64,
        mode="apply",
    )
    assert result["error"]["code"] == "organization_confirmation_mismatch"


@pytest.mark.parametrize("bad_hash", ["not-hex", "A" * 64, "a" * 63])
async def test_a_non_hex_manifest_hash_is_refused(
    org_app: tuple[DatacronApp, Path], bad_hash: str
) -> None:
    app, manifest = org_app
    result = await _apply(
        app,
        manifest_path=str(manifest.resolve()),
        expected_manifest_sha256=bad_hash,
        mode="validate",
    )
    assert "lowercase 64-character SHA-256" in result["error"]["message"]


async def test_a_manifest_hash_mismatch_is_refused(org_app: tuple[DatacronApp, Path]) -> None:
    app, manifest = org_app
    result = await _apply(
        app,
        manifest_path=str(manifest.resolve()),
        expected_manifest_sha256=_HEX_64,
        mode="validate",
    )
    assert result["error"]["code"] == "manifest_hash_mismatch"


async def test_a_vault_config_that_is_not_a_regular_file_is_refused(
    org_app: tuple[DatacronApp, Path],
) -> None:
    app, manifest = org_app
    manifest_sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    config_path = app.vault_root / ".datacron" / "VAULT.yaml"
    config_path.unlink()
    config_path.mkdir()

    result = await _apply(
        app,
        manifest_path=str(manifest.resolve()),
        expected_manifest_sha256=manifest_sha,
        mode="validate",
    )

    assert "error" in result
    assert result["error"]["code"] == "source_missing"
    assert "VAULT.yaml is not a file" in result["error"]["message"]


class _ProgressContext:
    """A minimal context that records the progress notifications it receives."""

    def __init__(self) -> None:
        self.calls: list[tuple[float, float | None]] = []

    async def report_progress(
        self, progress: float, total: float | None = None, message: str | None = None
    ) -> None:
        self.calls.append((progress, total))


async def test_an_apply_reports_progress_and_moves_the_note(
    org_app: tuple[DatacronApp, Path],
) -> None:
    app, manifest = org_app
    manifest_sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    target = app.vault_root / "orgscope" / "facts" / "organization-item.md"
    validated = await _apply(
        app,
        manifest_path=str(manifest.resolve()),
        expected_manifest_sha256=manifest_sha,
        mode="validate",
    )
    token = validated["confirmation_token"]
    context = _ProgressContext()

    applied = await _apply(
        app,
        manifest_path=str(manifest.resolve()),
        expected_manifest_sha256=manifest_sha,
        mode="apply",
        confirmation_token=token,
        ctx=context,
    )

    assert applied["status"] == "applied"
    assert target.is_file()
    assert context.calls
    completed, total = context.calls[-1]
    assert completed == total
