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
"""The Companion Configure action reports setup warnings and states what it keeps."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Final

import pytest

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.companion import api as companion_api
from datacron.companion.api import companion_i18n_bundle, run_companion_mcp_setup
from datacron.companion.ui import render_companion_html
from datacron.config_contract import write_companion_profile_cas
from datacron.i18n import t
from datacron.installers.claude_desktop import MCPServerInvocation
from datacron.installers.mcp_clients import ClientTarget

_CLIENT_ID: Final[str] = "cursor"
_ENV_VAULT_ROOT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_UNRELATED_KEY: Final[str] = "UNRELATED_KEY"
_CANARY: Final[str] = "canary-value-7f3a91c2"
_SINGLE_VAULT_FLAG: Final[str] = "--single-vault"
_SETUP_COMMAND: Final[str] = "datacron setup"
_FR_KEPT_PREFIX: Final[str] = "Vault mémoire "


def _write_profile(tmp_path: Path, vault: Path, *, language: str = "en") -> Path:
    path = tmp_path / "companion.json"
    values: dict[str, Any] = {
        "vault_path": str(vault),
        "memory_vault_path": "",
        "enable_write": False,
        "ui_language": language,
    }
    write_companion_profile_cas(values, path=path, expect_absent=True)
    return path


def _client_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str] | None = None,
) -> Path:
    """Write one client config under a temp profile and route setup to it."""
    profile_home = tmp_path / "profile"
    profile_home.mkdir(exist_ok=True)
    for variable in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(variable, str(profile_home))
    monkeypatch.setattr(Path, "home", lambda: profile_home)
    config = profile_home / ".cursor" / "mcp.json"
    config.parent.mkdir(parents=True)
    entry: dict[str, object] = {"command": "old", "args": [], "env": env or {}}
    config.write_text(json.dumps({"mcpServers": {"datacron": entry}}), encoding="utf-8")
    target = ClientTarget(_CLIENT_ID, "Cursor", "user", config, "json-mcpservers")
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: [target])
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )
    return config


def _written_env(config: Path) -> dict[str, str]:
    env: dict[str, str] = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["datacron"][
        "env"
    ]
    return env


def _run_setup(profile: Path, **payload: Any) -> dict[str, Any]:
    body = {"client": _CLIENT_ID, "install_scope": "user", **payload}
    return asyncio.run(run_companion_mcp_setup(body, profile_path=profile))


def _dedicated_memory_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> tuple[Path, Path, dict[str, Any]]:
    vault = (tmp_path / "vault").resolve()
    memory = (tmp_path / "memory").resolve()
    initialize_vault(vault)
    memory.mkdir()
    profile = _write_profile(tmp_path, vault, language=language)
    config = _client_config(
        tmp_path,
        monkeypatch,
        env={
            _ENV_VAULT_ROOT: str(vault),
            _ENV_MEMORY_ROOT: str(memory),
            _UNRELATED_KEY: _CANARY,
        },
    )
    return memory, config, _run_setup(profile)


def test_configure_reports_the_kept_memory_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory, config, result = _dedicated_memory_setup(tmp_path, monkeypatch, "en")

    assert any(str(memory) in warning for warning in result["warnings"])
    assert _CANARY not in json.dumps(result)
    written = _written_env(config)
    assert written[_ENV_MEMORY_ROOT] == str(memory)
    assert written[_UNRELATED_KEY] == _CANARY


def test_configure_warning_follows_the_companion_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory, _config, result = _dedicated_memory_setup(tmp_path, monkeypatch, "fr")

    kept = [warning for warning in result["warnings"] if str(memory) in warning]
    assert kept
    assert kept[0].startswith(_FR_KEPT_PREFIX)
    assert " conservé, tel que l'entrée cliente existante le nomme." in kept[0]


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_configure_reports_when_no_client_is_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    vault = (tmp_path / "vault").resolve()
    initialize_vault(vault)
    profile = _write_profile(tmp_path, vault, language=locale)
    profile_home = tmp_path / "profile"
    profile_home.mkdir()
    for variable in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(variable, str(profile_home))
    monkeypatch.setattr(Path, "home", lambda: profile_home)
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: [])
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )

    result = asyncio.run(
        run_companion_mcp_setup({"client": "all", "install_scope": "user"}, profile_path=profile)
    )

    assert t("cli.setup.no_clients_detected", locale=locale) in result["warnings"]


def test_warnings_title_is_shipped_and_rendered() -> None:
    mcp_keys = dict(companion_api._COMPANION_I18N_SECTIONS)["mcp"]
    assert "warnings_title" in mcp_keys
    for locale in ("en", "fr"):
        assert companion_i18n_bundle(locale)["mcp"]["warnings_title"].strip()

    html = render_companion_html("test-session-token")
    start = html.index("function renderMcpSetup(")
    body = html[start : html.index("\nfunction ", start + 1)]
    assert 'i18nText("mcp.warnings_title")' in body
    assert "out.warnings" in body


def test_configure_confirm_states_what_is_kept() -> None:
    for locale in ("en", "fr"):
        text = companion_i18n_bundle(locale)["mcp"]["configure_confirm"]
        assert "{client}" in text
        assert "{scope}" in text
    assert "overwritten" not in companion_i18n_bundle("en")["mcp"]["configure_confirm"]
    assert "remplacée" not in companion_i18n_bundle("fr")["mcp"]["configure_confirm"]


def test_memory_vault_kept_names_the_command_and_the_flag() -> None:
    for locale in ("en", "fr"):
        text = t("cli.setup.memory_vault_kept", locale=locale, path="X")
        assert _SETUP_COMMAND in text
        assert _SINGLE_VAULT_FLAG in text
