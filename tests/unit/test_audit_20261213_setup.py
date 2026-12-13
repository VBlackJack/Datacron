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
"""Regression tests for the 2026-12-13 setup and Companion fixes (C1 to C7)."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import typer

import datacron.cli as cli_module
from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.companion import api as companion_api
from datacron.companion.api import run_companion_mcp_setup
from datacron.companion.ui import render_companion_html
from datacron.config_contract import read_companion_profile, write_companion_profile_cas
from datacron.core.config import Settings, VaultConfig
from datacron.core.models import EvalPipeline, EvalReport, EvalSummary, EvalTransport
from datacron.core.policy import EnterprisePolicy
from datacron.eval import baseline as baseline_module
from datacron.eval.baseline import baseline_path, legacy_baseline_path, load_baseline
from datacron.i18n import get_section, t
from datacron.installers import foreign_files
from datacron.installers.claude_desktop import MCPServerInvocation
from datacron.installers.foreign_files import replace_foreign_file
from datacron.installers.mcp_clients import CURSOR
from datacron.setup_wizard import (
    CLIENT_CLAUDE_CODE,
    DURABILITY_MIXED,
    SetupPlan,
    _apply_policy_ceilings,
    _effective_durability,
    resolve_policy_tool_profile,
    run_setup,
)

_DURABILITY = "DATACRON_DURABILITY"


def _write_cursor_entry(home: Path, vault: Path, env_extra: dict[str, str]) -> Path:
    config = home / ".cursor" / "mcp.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    env = {
        "DATACRON_VAULT_ROOT": str(vault.resolve()),
        "DATACRON_READ_PATHS": str(vault.resolve()),
        **env_extra,
    }
    config.write_text(
        json.dumps(
            {"mcpServers": {"datacron": {"command": "datacron-mcp", "args": [], "env": env}}}
        ),
        encoding="utf-8",
    )
    return config


def _cursor_env(config: Path) -> dict[str, str]:
    data = json.loads(config.read_text(encoding="utf-8"))
    env: dict[str, str] = data["mcpServers"]["datacron"]["env"]
    return env


def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


# C1 ---------------------------------------------------------------------------------------


def _claude_code_snippet_env(
    plan: SetupPlan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Any:
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command=str(tmp_path / "datacron-mcp"), args=()),
    )
    result = asyncio.run(run_setup(plan))
    assert result.stdio_config is not None
    env = json.loads(result.stdio_config)["mcpServers"]["datacron"]["env"]
    return env, result


def test_c1_interactive_enter_on_strict_keeps_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(typer, "prompt", lambda *_a, default=None, **_k: default)
    answer = cli_module._prompt_durability(None, False, current_durability="strict")
    assert answer == "strict"
    monkeypatch.setattr(setup_wizard, "existing_client_durability", lambda *_a: "strict")
    env, result = _claude_code_snippet_env(
        SetupPlan(
            vault_path=tmp_path, client=CLIENT_CLAUDE_CODE, durability=answer, build_index=False
        ),
        tmp_path,
        monkeypatch,
    )
    assert env[_DURABILITY] == "strict"
    assert result.durability == "strict"


def test_c1_yes_path_falls_back_to_the_held_durability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_wizard, "existing_client_durability", lambda *_a: "strict")
    env, result = _claude_code_snippet_env(
        SetupPlan(vault_path=tmp_path, client=CLIENT_CLAUDE_CODE, build_index=False),
        tmp_path,
        monkeypatch,
    )
    assert env[_DURABILITY] == "strict"
    assert result.durability == "strict"


def test_c1_no_held_value_still_defaults_to_best_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_wizard, "existing_client_durability", lambda *_a: None)
    env, _result = _claude_code_snippet_env(
        SetupPlan(vault_path=tmp_path, client=CLIENT_CLAUDE_CODE, build_index=False),
        tmp_path,
        monkeypatch,
    )
    assert env[_DURABILITY] == "best-effort"


# C2 ---------------------------------------------------------------------------------------


def test_c2_mcp_setup_persists_enable_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolated_home(tmp_path, monkeypatch)
    docs = tmp_path / "docs"
    docs.mkdir()
    initialize_vault(docs)
    _write_cursor_entry(home, docs, {})
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(docs), "memory_vault_path": "", "enable_write": False},
        path=profile_path,
    )
    res = asyncio.run(
        run_companion_mcp_setup(
            {"client": CURSOR, "install_scope": "user", "enable_write": True},
            profile_path=profile_path,
        )
    )
    assert res["installed"][0]["installed"] is True
    assert read_companion_profile(profile_path).profile.enable_write is True


def test_c2_save_topology_still_does_not_persist_the_write_checkbox() -> None:
    html = render_companion_html("token")
    save = html[html.index("async function saveTopology()") :]
    save = save[: save.index("\n}\n")]
    assert "draft.enable_write = stored.enable_write;" in save
    assert 'getElementById("chk-mcp-write")' not in save


# C3 ---------------------------------------------------------------------------------------


def test_c3_helper_precedence() -> None:
    allowed = ("essential", "standard")
    # held and allowed: nothing to write
    assert resolve_policy_tool_profile(allowed, held="essential", requested="standard") is None
    # held not allowed: the requested one when allowed
    assert resolve_policy_tool_profile(("essential", "full"), held="x", requested="full") == "full"
    # standard when allowed: replaced when a key is held, no key written when absent
    assert resolve_policy_tool_profile(allowed, held="bogus") == "standard"
    assert resolve_policy_tool_profile(allowed) is None
    # else the first allowed profile
    assert resolve_policy_tool_profile(("essential",)) == "essential"
    assert resolve_policy_tool_profile(("essential",), held="standard") == "essential"


def test_c3_setup_policy_keeps_standard_when_allowed() -> None:
    policy = EnterprisePolicy(allowed_tool_profiles=("essential", "standard"))
    warnings: list[str] = []
    plan = _apply_policy_ceilings(SetupPlan(vault_path=Path("v")), policy, warnings)
    assert plan.tool_profile is None
    assert not warnings
    restricted = EnterprisePolicy(allowed_tool_profiles=("essential",))
    plan = _apply_policy_ceilings(SetupPlan(vault_path=Path("v")), restricted, warnings)
    assert plan.tool_profile == "essential"


def test_c3_the_three_call_sites_use_the_shared_helper() -> None:
    assert "resolve_policy_tool_profile(" in inspect.getsource(cli_module.mcp_install)
    assert "resolve_policy_tool_profile(" in inspect.getsource(
        companion_api.run_companion_mcp_setup
    )
    assert "resolve_policy_tool_profile(" in inspect.getsource(setup_wizard._apply_policy_ceilings)
    assert "resolve_policy_tool_profile(" in inspect.getsource(
        setup_wizard._clamp_tool_profile_for_existing
    )


# C4 ---------------------------------------------------------------------------------------


def test_c4_configure_keeps_an_existing_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolated_home(tmp_path, monkeypatch)
    docs = tmp_path / "docs"
    docs.mkdir()
    initialize_vault(docs)
    config = _write_cursor_entry(home, docs, {_DURABILITY: "strict"})
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(docs), "memory_vault_path": "", "durability": "best-effort"},
        path=profile_path,
    )
    asyncio.run(
        run_companion_mcp_setup(
            {"client": CURSOR, "install_scope": "user", "enable_write": False},
            profile_path=profile_path,
        )
    )
    assert _cursor_env(config)[_DURABILITY] == "strict"


def test_c4_profile_durability_seeds_a_new_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolated_home(tmp_path, monkeypatch)
    docs = tmp_path / "docs"
    docs.mkdir()
    initialize_vault(docs)
    config = _write_cursor_entry(home, docs, {})
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(docs), "memory_vault_path": "", "durability": "strict"},
        path=profile_path,
    )
    asyncio.run(
        run_companion_mcp_setup(
            {"client": CURSOR, "install_scope": "user", "enable_write": False},
            profile_path=profile_path,
        )
    )
    assert _cursor_env(config)[_DURABILITY] == "strict"


# C5 ---------------------------------------------------------------------------------------


def _summary() -> EvalSummary:
    return EvalSummary(
        pipeline=EvalPipeline.TOOL,
        transport=EvalTransport.IMPL,
        question_count=1,
        mrr=0.5,
        ndcg_at_10=0.5,
        citation_precision=0.5,
        latency_p50_ms=1.0,
        latency_p95_ms=1.0,
        total_tokens_returned=1,
        avg_tokens_returned=1.0,
    )


def test_c5_baseline_read_falls_back_to_the_legacy_location(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    mem = tmp_path / "mem"
    docs.mkdir()
    mem.mkdir()
    settings = Settings(vault_root=docs, memory_root=mem, read_paths=[docs, mem])
    new_target = baseline_path(docs, settings=settings)
    legacy = legacy_baseline_path(docs)
    assert new_target != legacy
    with pytest.raises(FileNotFoundError):
        load_baseline(docs, settings=settings)
    baseline_module.save_baseline(
        EvalReport(summary=_summary(), results=[]),
        docs,
        settings.model_copy(update={"memory_root": None}),
        VaultConfig(),
    )
    assert legacy.is_file()
    assert not new_target.exists()
    assert load_baseline(docs, settings=settings).summary.question_count == 1
    # Once the new location holds a baseline it wins and writes go there.
    baseline_module.save_baseline(
        EvalReport(summary=_summary().model_copy(update={"question_count": 7}), results=[]),
        docs,
        settings,
        VaultConfig(),
    )
    assert new_target.is_file()
    assert load_baseline(docs, settings=settings).summary.question_count == 7


# C6 ---------------------------------------------------------------------------------------


def test_c6_effective_durability_uses_written_targets_and_reports_mixed() -> None:
    held: list[tuple[str, Mapping[str, object]]] = [
        ("a", {_DURABILITY: "strict"}),
        ("b", {_DURABILITY: "strict"}),
    ]
    assert _effective_durability(held, None) == "strict"
    # A failed first target is simply absent from the written list.
    assert _effective_durability([("b", {_DURABILITY: "strict"})], "best-effort") == "strict"
    mixed: list[tuple[str, Mapping[str, object]]] = [
        ("a", {_DURABILITY: "strict"}),
        ("b", {_DURABILITY: "best-effort"}),
    ]
    assert _effective_durability(mixed, None) == DURABILITY_MIXED
    assert _effective_durability([], None) == "best-effort"


def test_c6_summary_renders_the_localized_mixed_label() -> None:
    assert t("cli.setup.summary_durability_mixed")
    assert t("cli.setup.summary_durability_mixed", locale="fr")
    source = inspect.getsource(cli_module)
    assert "summary_durability_mixed" in source


# C7 ---------------------------------------------------------------------------------------

_FOREIGN_KEYS = ("appeared", "disappeared", "changed", "cannot_inspect", "linked", "backup_linked")


def test_c7_catalog_keys_exist_in_both_locales() -> None:
    for locale in ("en", "fr"):
        section = get_section("installers.foreign_files", locale=locale)
        assert set(_FOREIGN_KEYS) <= set(section)
        assert t("companion.mcp.target_detail", locale=locale, detail="x")
        assert t("companion.vaults.result_client_detail", locale=locale, detail="x")
    assert "mise à jour" in t("installers.foreign_files.changed", locale="fr", path="p")


def test_c7_foreign_file_refusals_are_localized_and_keep_their_type(tmp_path: Path) -> None:
    target = tmp_path / "mcp.json"
    target.write_bytes(b"{}\n")
    with pytest.raises(RuntimeError, match="changed while Datacron"):
        replace_foreign_file(target, b"x", error=RuntimeError, expected_bytes=b"other")
    with pytest.raises(RuntimeError, match="a changé pendant"):
        replace_foreign_file(target, b"x", error=RuntimeError, expected_bytes=b"other", locale="fr")
    source = inspect.getsource(foreign_files)
    assert "refusing to overwrite" not in source


def test_c7_companion_ui_has_no_raw_detail_concatenation() -> None:
    html = render_companion_html("token")
    assert '" - " + item.detail' not in html
    assert "vaults.result_client_detail" in html
    assert "mcp.target_detail" in html


# Review follow-ups ------------------------------------------------------------------------


def test_differing_entries_keep_each_clients_own_durability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envs = [{_DURABILITY: "best-effort"}, {_DURABILITY: "strict"}]
    monkeypatch.setattr(setup_wizard, "_existing_vault_envs", lambda *_a: envs)
    vault = Path("v")
    assert setup_wizard.existing_client_durabilities(vault, "all", "user") == {
        "best-effort",
        "strict",
    }
    assert setup_wizard.existing_client_durability(vault, "all", "user") is None
    # Enter keeps each entry (None); a mode typed explicitly applies to all.
    monkeypatch.setattr(typer, "prompt", lambda *_a, default=None, **_k: default)
    assert cli_module._prompt_durability(None, False, entries_differ=True) is None
    monkeypatch.setattr(typer, "prompt", lambda *_a, **_k: "strict")
    assert cli_module._prompt_durability(None, False, entries_differ=True) == "strict"


def test_companion_strict_profile_upgrades_an_existing_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolated_home(tmp_path, monkeypatch)
    docs = tmp_path / "docs"
    docs.mkdir()
    initialize_vault(docs)
    config = _write_cursor_entry(home, docs, {_DURABILITY: "best-effort"})
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(docs), "memory_vault_path": "", "durability": "strict"},
        path=profile_path,
    )
    asyncio.run(
        run_companion_mcp_setup(
            {"client": CURSOR, "install_scope": "user", "enable_write": False},
            profile_path=profile_path,
        )
    )
    assert _cursor_env(config)[_DURABILITY] == "strict"


def test_protocol_cursor_legacy_check_receives_the_locale() -> None:
    from datacron.installers import protocol

    source = inspect.getsource(protocol._cursor_legacy_defect)
    assert "foreign_file_check(path, locale=locale)" in source
    assert "locale" in inspect.signature(protocol.install_memory_protocol).parameters
