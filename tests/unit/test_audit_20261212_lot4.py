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
"""Regression tests for 2026-12-12 audit Lot 4 (Companion topology, perf, UX, A11y)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from datacron.bootstrap import initialize_vault
from datacron.companion.api import (
    _SEARCH_SWEEP_CACHE,
    _migration_payload,
    companion_i18n_bundle,
    run_companion_mcp_setup,
    run_companion_search,
    run_companion_sync,
    save_companion_topology,
)
from datacron.companion.theme import LAYOUT_TOKENS, verify_theme_wcag_aa
from datacron.companion.ui import render_companion_html
from datacron.config_contract import ConfigValidationError, write_companion_profile_cas
from datacron.core import operation_log as oplog_mod
from datacron.core.operation_log import OperationJournal, OperationRecord
from datacron.installers.mcp_clients import CURSOR, InstallOutcome
from datacron.migration import MigrationResult


def test_companion_topology_rejects_overlapping_roots(tmp_path: Path) -> None:
    """P1-04: Companion topology save refuses nested docs/memory/extra roots."""
    docs = tmp_path / "docs"
    nested_memory = docs / "memory"
    docs.mkdir()
    nested_memory.mkdir()
    profile_path = tmp_path / "companion.json"

    with pytest.raises(ConfigValidationError):
        asyncio.run(
            save_companion_topology(
                {
                    "profile": {
                        "vault_path": str(docs),
                        "memory_vault_path": str(nested_memory),
                        "extra_read_vaults": {},
                    }
                },
                profile_path=profile_path,
            )
        )


def test_companion_single_vault_mcp_setup_preserves_client_memory_inheritance_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-10: Companion MCP setup keeps client memory inheritance when profile memory is blank."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    docs = tmp_path / "docs"
    old_mem = tmp_path / "old-mem"
    docs.mkdir()
    old_mem.mkdir()
    initialize_vault(docs)

    cursor_cfg = home / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    cursor_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "datacron": {
                        "command": "datacron-mcp",
                        "args": [],
                        "env": {
                            "DATACRON_VAULT_ROOT": str(docs.resolve()),
                            "DATACRON_MEMORY_ROOT": str(old_mem.resolve()),
                            "DATACRON_READ_PATHS": str(docs.resolve()),
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(docs), "memory_vault_path": "", "enable_write": False},
        path=profile_path,
    )
    res = asyncio.run(
        run_companion_mcp_setup(
            {"client": CURSOR, "install_scope": "user", "enable_write": False},
            profile_path=profile_path,
        )
    )
    assert res["installed"]
    assert res["installed"][0]["installed"] is True
    assert res["warnings"]
    written = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    entry_env = written["mcpServers"]["datacron"]["env"]
    assert entry_env["DATACRON_MEMORY_ROOT"] == str(old_mem.resolve())


def test_operation_journal_stat_cache_avoids_redundant_parses_and_invalidates_on_append(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-16: OperationJournal caches parsed records by (mtime_ns, size) and invalidates."""
    vault = tmp_path / "vault"
    vault.mkdir()
    journal = OperationJournal(vault, retention_days=30, history_mode="redacted")
    rec1 = OperationRecord(
        operation_id="01J5S0C0000000000000000001",
        timestamp=datetime(2026, 12, 12, 10, 0, 0, tzinfo=UTC).isoformat(),
        op="create",
        tool="create_note_ai",
        actor="test",
        rel_path="a.md",
        note_id="01J5S0C0000000000000000010",
        before_hash=None,
        after_hash="a" * 64,
        history_stored=False,
        parameters={},
    )
    journal.append_record(rec1)

    parse_calls = 0
    real_parse = oplog_mod._parse_records

    def _counting_parse(data: bytes, *, verify_chain: bool = True) -> list[OperationRecord]:
        nonlocal parse_calls
        parse_calls += 1
        return real_parse(data, verify_chain=verify_chain)

    monkeypatch.setattr(oplog_mod, "_parse_records", _counting_parse)
    first = journal.read_records()
    second = journal.read_records()
    assert len(first) == 1
    assert len(second) == 1
    assert parse_calls == 1

    rec2 = OperationRecord(
        operation_id="01J5S0C0000000000000000002",
        timestamp=datetime(2026, 12, 12, 10, 1, 0, tzinfo=UTC).isoformat(),
        op="patch",
        tool="patch_note_section",
        actor="test",
        rel_path="a.md",
        note_id="01J5S0C0000000000000000010",
        before_hash="a" * 64,
        after_hash="b" * 64,
        history_stored=False,
        parameters={},
    )
    journal.append_record(rec2)
    third = journal.read_records()
    assert len(third) == 2
    assert parse_calls == 2


def test_companion_search_unwraps_vault_content_and_caches_sweep_timestamp(
    tmp_path: Path,
) -> None:
    """P2-17 / P2-19: Companion search returns human snippets without <vault_content> wrapper."""
    vault = tmp_path / "vault"
    vault.mkdir()
    initialize_vault(vault)
    (vault / "guide.md").write_text(
        "# Guide\n\nAlpha bravo charlie unique_token_2026.\n",
        encoding="utf-8",
    )
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas({"vault_path": str(vault)}, path=profile_path)
    asyncio.run(run_companion_sync({"rebuild": True}, profile_path=profile_path))

    _SEARCH_SWEEP_CACHE.clear()
    res = asyncio.run(
        run_companion_search(
            {"query": "unique_token_2026", "mode": "fts"},
            profile_path=profile_path,
        )
    )
    assert res["returned"] >= 1
    snippet = res["results"][0]["snippet"]
    assert "<vault_content" not in snippet
    assert "unique_token_2026" in snippet
    assert len(_SEARCH_SWEEP_CACHE) >= 1


def test_companion_theme_wcag_aa_i18n_fields_and_ui_a11y_hooks(tmp_path: Path) -> None:
    """P2-18 / P2-19 / P2-20 / P2-21: WCAG AA pressed states, 44px controls, i18n, detail."""
    ratios = verify_theme_wcag_aa()
    assert ratios["btn_primary_pressed_on_card_control"] >= 3.0
    assert ratios["btn_danger_pressed_on_card_control"] >= 3.0
    assert LAYOUT_TOKENS["control_min_height"] == "44px"

    for lang in ("en", "fr"):
        bundle = companion_i18n_bundle(lang)
        graph = bundle["graph"]
        for expected in (
            "compact_field_note_id",
            "compact_field_title",
            "compact_field_entry_date",
            "compact_field_month_bucket",
            "compact_field_byte_size",
            "compact_field_source_note_count",
            "compact_field_source_rel_paths",
        ):
            assert graph.get(expected)

    mig_payload = _migration_payload(
        MigrationResult(
            vault_path=tmp_path / "docs",
            memory_vault_path=tmp_path / "mem",
            copied_sidecar_files=1,
            copied_memory_files=1,
            verified_files=2,
            indexed_notes=1,
            indexed_chunks=1,
            source_cleaned=False,
        ),
        source_cleaned=False,
        clients_reconfigured=True,
        installs=[
            InstallOutcome(
                CURSOR,
                "Cursor",
                "user",
                tmp_path / "mcp.json",
                installed=False,
                detail="linked config refused",
            )
        ],
        client_errors=[],
        profile_updated=True,
        warnings=[],
    )
    assert mig_payload["migration"]["client_installs"][0]["detail"] == "linked config refused"

    html = render_companion_html("tok", i18n=companion_i18n_bundle("en"), lang="en")
    assert ".list-item.selected:focus-visible" in html
    assert "function settingsPreferencesDirty()" in html
    assert "scopeName(item.scope)" in html
    assert 'return translateChoice("scope_short", scope);' in html
