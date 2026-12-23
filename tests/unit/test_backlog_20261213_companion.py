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
"""Companion MCP setup: tool profile under policy, and the paste snippet for a refused client."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import datacron.cli as cli_module
from datacron import migration as migration_mod
from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.companion import api as companion_api
from datacron.companion.api import (
    _COMPANION_I18N_SECTIONS,
    run_companion_mcp_setup,
    run_companion_migration,
)
from datacron.companion.ui import render_companion_html
from datacron.config_contract import write_companion_profile_cas
from datacron.core.policy import EnterprisePolicy
from datacron.i18n import t
from datacron.installers.claude_desktop import MCPServerInvocation
from datacron.installers.mcp_clients import CURSOR, ClientTarget
from datacron.migration import MigrationError
from datacron.setup_wizard import SOURCE_USE_SOURCE, SourceClientUse

_TOOL_PROFILE = "DATACRON_TOOL_PROFILE"


def _setup_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_env: dict[str, str] | None,
    raw_config: str | None = None,
) -> tuple[Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    for variable in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(variable, str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    docs = tmp_path / "docs"
    docs.mkdir()
    initialize_vault(docs)
    config = home / ".cursor" / "mcp.json"
    config.parent.mkdir(parents=True)
    if raw_config is not None:
        config.write_text(raw_config, encoding="utf-8")
    else:
        env = {"DATACRON_VAULT_ROOT": str(docs.resolve()), **(entry_env or {})}
        entry = {"command": "datacron-mcp", "args": [], "env": env}
        config.write_text(json.dumps({"mcpServers": {"datacron": entry}}), encoding="utf-8")
    target = ClientTarget(CURSOR, "Cursor", "user", config, "json-mcpservers")
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: [target])
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )
    profile = tmp_path / "companion.json"
    write_companion_profile_cas({"vault_path": str(docs), "memory_vault_path": ""}, path=profile)
    return config, profile


def _policy(monkeypatch: pytest.MonkeyPatch, profiles: tuple[str, ...]) -> None:
    policy = EnterprisePolicy(allowed_tool_profiles=profiles)

    def load(_path: Path | None = None) -> tuple[Path, EnterprisePolicy | None]:
        return Path("policy.yaml"), policy

    monkeypatch.setattr(companion_api, "load_system_policy", load)
    monkeypatch.setattr(setup_wizard, "load_system_policy", load)


def _run(profile: Path) -> dict[str, Any]:
    body = {"client": CURSOR, "install_scope": "user"}
    return asyncio.run(run_companion_mcp_setup(body, profile_path=profile))


def _env(config: Path) -> dict[str, str]:
    data = json.loads(config.read_text(encoding="utf-8"))
    env: dict[str, str] = data["mcpServers"]["datacron"]["env"]
    return env


def test_policy_with_standard_keeps_a_held_essential_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, profile = _setup_env(tmp_path, monkeypatch, {_TOOL_PROFILE: "essential"})
    _policy(monkeypatch, ("standard", "essential"))
    assert _run(profile)["installed"][0]["installed"] is True
    assert _env(config)[_TOOL_PROFILE] == "essential"


def test_policy_with_standard_adds_no_profile_key_to_an_empty_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, profile = _setup_env(tmp_path, monkeypatch, {})
    _policy(monkeypatch, ("standard", "essential"))
    assert _run(profile)["installed"][0]["installed"] is True
    assert _TOOL_PROFILE not in _env(config)


def test_policy_with_only_essential_writes_essential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, profile = _setup_env(tmp_path, monkeypatch, {})
    _policy(monkeypatch, ("essential",))
    assert _run(profile)["installed"][0]["installed"] is True
    assert _env(config)[_TOOL_PROFILE] == "essential"


def test_refused_cursor_target_returns_the_paste_snippet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config, profile = _setup_env(tmp_path, monkeypatch, None, raw_config="{ not json")
    out = _run(profile)
    assert out["installed"][0]["installed"] is False
    snippet = out["stdio_config"]
    assert isinstance(snippet, str)
    assert "datacron" in snippet


def test_written_cursor_target_returns_no_snippet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config, profile = _setup_env(tmp_path, monkeypatch, {})
    assert _run(profile)["stdio_config"] is None


def test_ui_renders_the_snippet_as_text_with_a_localized_label() -> None:
    html = render_companion_html("token")
    start = html.index("function renderMcpSetup(out)")
    body = html[start : html.index("\n}\n", start)]
    assert "out.stdio_config" in body
    assert 'i18nText("mcp.stdio_config_title")' in body
    assert "snippet.readOnly = true" in body
    assert "snippet.value = out.stdio_config" in body
    assert "innerHTML" not in body


def test_stdio_config_title_is_exported_and_localized() -> None:
    whitelist = {f"{section}.{key}" for section, keys in _COMPANION_I18N_SECTIONS for key in keys}
    assert "mcp.stdio_config_title" in whitelist
    en = t("companion.mcp.stdio_config_title", locale="en")
    fr = t("companion.mcp.stdio_config_title", locale="fr")
    assert en != fr
    assert "entrée" in fr


# --- F6b: the cleanup refusal follows the Companion and CLI locale ---------------------------


def _fr_migration_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    for variable in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(variable, str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    docs = tmp_path / "docs"
    initialize_vault(docs)
    (docs / "_memory").mkdir()
    (docs / "_memory" / "fact.md").write_text("# Fact\n\nv1\n", encoding="utf-8")
    memory = tmp_path / "memory"
    profile = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(docs), "memory_vault_path": "", "ui_language": "fr"},
        path=profile,
        expect_absent=True,
    )
    use = SourceClientUse("Gemini CLI", "user", tmp_path / "gemini.json", SOURCE_USE_SOURCE)
    monkeypatch.setattr(migration_mod, "clients_using_source", lambda _vault: [use])
    return docs, memory, profile


def _fr_refusal(docs: Path, memory: Path) -> str:
    refusal = migration_mod._clients_on_source_message(
        docs.resolve(), memory.resolve(), locale="fr"
    )
    assert refusal is not None
    return refusal


def _as_the_panel_words_it(refusal: str) -> str:
    """The engine names a scope by its code; the panel says it in the words of its list."""
    assert "(user)" in refusal
    scope = t("companion.choices.scope_short_user", locale="fr")
    return refusal.replace("(user)", f"({scope})")


def test_companion_cleanup_only_refusal_is_french(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory, profile = _fr_migration_setup(tmp_path, monkeypatch)
    payload: dict[str, Any] = {
        "vault_path": str(docs),
        "memory_vault_path": str(memory),
        "client": "none",
    }
    asyncio.run(run_companion_migration(payload, profile_path=profile))
    payload = {**payload, "cleanup_only": True, "confirm_cleanup": True}
    with pytest.raises(MigrationError) as raised:
        asyncio.run(run_companion_migration(payload, profile_path=profile))
    assert str(raised.value) == _as_the_panel_words_it(_fr_refusal(docs, memory))


def test_companion_full_migration_cleanup_warning_is_french(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory, profile = _fr_migration_setup(tmp_path, monkeypatch)
    payload = {
        "vault_path": str(docs),
        "memory_vault_path": str(memory),
        "client": CURSOR,
        "install_scope": "user",
        "keep_source": False,
        "confirm_cleanup": True,
    }
    out = asyncio.run(run_companion_migration(payload, profile_path=profile))
    assert _as_the_panel_words_it(_fr_refusal(docs, memory)) in out["migration"]["warnings"]
    assert out["migration"]["source_cleaned"] is False


def test_cli_full_migration_forwards_the_cli_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    initialize_vault(docs)
    seen: list[dict[str, Any]] = []

    async def _spy(*_args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        raise MigrationError("stop")

    monkeypatch.setattr(cli_module, "cli_locale", lambda: "fr")
    monkeypatch.setattr(migration_mod, "migrate_vault_to_dual", _spy)
    CliRunner().invoke(
        cli_module.app,
        ["migrate-memory", "--vault", str(docs), "--memory-vault", str(tmp_path / "memory")],
    )
    assert seen
    assert seen[0]["locale"] == "fr"
