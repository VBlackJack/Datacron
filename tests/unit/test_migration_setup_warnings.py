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
"""Setup warnings reach the migration result, and a scope-less client gets an accurate message."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from typer.testing import CliRunner

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.cli import app as cli_app
from datacron.companion.api import run_companion_migration
from datacron.config_contract import write_companion_profile_cas
from datacron.i18n import t
from datacron.installers.claude_desktop import MCPServerInvocation, config_path_for_platform
from datacron.installers.mcp_clients import InstallOutcome
from datacron.migration import migrate_vault_to_dual
from datacron.setup_wizard import SetupPlan, run_setup

_ENV_VAULT_ROOT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
_ENV_READ_ONLY: Final[str] = "DATACRON_READ_ONLY"
_SERVER_KEY: Final[str] = "datacron"
_MEMORY_FOLDER: Final[str] = "_memory"
_SYNCED_FOLDER: Final[str] = "OneDrive"
_CLAUDE_DESKTOP: Final[str] = "claude-desktop"
_CLAUDE_CODE: Final[str] = "claude-code"
_LMSTUDIO: Final[str] = "lmstudio"
_WINDSURF: Final[str] = "windsurf"
_SCOPE_PROJECT: Final[str] = "project"
_SCOPE_USER: Final[str] = "user"
_SOME_WARNING: Final[str] = "a warning raised by setup"


@pytest.fixture(autouse=True)
def _deterministic_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    """No client is detected through a binary on PATH; only marker folders count."""
    monkeypatch.setattr("datacron.installers.mcp_clients.shutil.which", lambda _name: None)
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )


def _single_vault(root: Path) -> Path:
    initialize_vault(root)
    (root / _MEMORY_FOLDER).mkdir()
    (root / _MEMORY_FOLDER / "fact.md").write_text("# Fact\n\nv1\n", encoding="utf-8")
    return root


def _profile(tmp_path: Path, vault: Path) -> Path:
    path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {
            "vault_path": str(vault),
            "memory_vault_path": "",
            "enable_write": False,
            "ui_language": "en",
        },
        path=path,
        expect_absent=True,
    )
    return path


def _lmstudio_dir() -> Path:
    path = Path.home() / ".lmstudio"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _windsurf_dir() -> Path:
    path = Path.home() / ".codeium" / "windsurf"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _desktop_dir() -> Path:
    path = config_path_for_platform().parent
    path.mkdir(parents=True, exist_ok=True)
    return path


def _not_detected(client: str, scope: str, locale: str = "en") -> str:
    return t("cli.setup.client_not_detected", locale=locale, client=repr(client), scope=repr(scope))


def _unsupported(clients: str, locale: str = "en") -> str:
    return t(
        "cli.setup.client_scope_unsupported",
        locale=locale,
        clients=clients,
        scope=repr(_SCOPE_PROJECT),
    )


def _failed_row(path: Path) -> InstallOutcome:
    return InstallOutcome(
        _CLAUDE_CODE, "Claude Code", "user", path, installed=False, detail="denied"
    )


def _migrate_cli(docs: Path, memory: Path, *extra: str) -> Any:
    return CliRunner().invoke(
        cli_app,
        ["migrate-memory", "--vault", str(docs), "--memory-vault", str(memory), *extra],
    )


def _write_entry(path: Path, vault: Path, env: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = {
        "mcpServers": {
            _SERVER_KEY: {
                "command": "datacron-mcp",
                "args": [],
                "env": {_ENV_VAULT_ROOT: str(vault), **env},
            }
        }
    }
    path.write_text(json.dumps(content), encoding="utf-8")


def _entry_env(path: Path) -> dict[str, str]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    env: dict[str, str] = loaded["mcpServers"][_SERVER_KEY]["env"]
    return env


# --- 1. engine, real setup ---------------------------------------------------------------


def test_engine_reports_an_undetected_client_with_the_exact_text(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")

    result = asyncio.run(
        migrate_vault_to_dual(
            docs,
            tmp_path / "memory",
            keep_source=False,
            client=_CLAUDE_CODE,
            install_scope=_SCOPE_USER,
        )
    )

    assert _not_detected(_CLAUDE_CODE, _SCOPE_USER) in result.warnings
    assert result.client_installs == []
    assert result.client_errors == []


# --- 2. command line, real setup ---------------------------------------------------------


def test_migrate_memory_names_the_missing_project_scope_of_a_present_client(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    lmstudio = _lmstudio_dir()

    result = _migrate_cli(docs, tmp_path / "memory", "--client", _LMSTUDIO, "--scope", "project")

    assert result.exit_code == 0, result.output
    assert _unsupported(_LMSTUDIO) in result.output
    assert "was not detected" not in result.output
    assert not (lmstudio / "mcp.json").exists()


# --- 3. companion, real engine and setup -------------------------------------------------


def test_companion_shows_the_single_writer_warning_once_and_keeps_each_write_setting(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / _SYNCED_FOLDER / "memory"
    memory.parent.mkdir()
    profile = _profile(tmp_path, docs)
    vault = docs.resolve()
    home = Path.home()
    writable = {_ENV_WRITE_PATHS: str(vault / _MEMORY_FOLDER)}
    cursor_config = home / ".cursor" / "mcp.json"
    gemini_config = home / ".gemini" / "settings.json"
    lmstudio_config = home / ".lmstudio" / "mcp.json"
    _write_entry(cursor_config, vault, writable)
    _write_entry(gemini_config, vault, writable)
    _write_entry(lmstudio_config, vault, {_ENV_READ_ONLY: "true"})

    out = asyncio.run(
        run_companion_migration(
            {
                "vault_path": str(docs),
                "memory_vault_path": str(memory),
                "client": "all",
                "install_scope": _SCOPE_USER,
                "keep_source": True,
            },
            profile_path=profile,
        )
    )

    warning = t("cli.setup.single_writer_warning", locale="en")
    assert out["migration"]["warnings"].count(warning) == 1
    assert out["migration"]["client_errors"] == []
    assert _ENV_WRITE_PATHS in _entry_env(cursor_config)
    assert _ENV_WRITE_PATHS in _entry_env(gemini_config)
    assert _ENV_WRITE_PATHS not in _entry_env(lmstudio_config)
    assert _entry_env(lmstudio_config)[_ENV_READ_ONLY] == "true"
    assert _ENV_READ_ONLY not in _entry_env(cursor_config)


# --- 4. companion, all clients, project scope --------------------------------------------


def _companion_all_project(tmp_path: Path) -> dict[str, Any]:
    docs = _single_vault(tmp_path / "docs")
    out = asyncio.run(
        run_companion_migration(
            {
                "vault_path": str(docs),
                "memory_vault_path": str(tmp_path / "memory"),
                "client": "all",
                "install_scope": _SCOPE_PROJECT,
                "keep_source": True,
            },
            profile_path=_profile(tmp_path, docs),
        )
    )
    migration: dict[str, Any] = out["migration"]
    return migration


def test_companion_all_project_scope_with_only_claude_desktop_names_the_scope(
    tmp_path: Path,
) -> None:
    _desktop_dir()

    migration = _companion_all_project(tmp_path)

    expected = t("companion.mcp.warn_no_project_settings", names="Claude Desktop")
    assert expected in migration["warnings"]
    assert migration["client_installs"] == []
    assert migration["client_errors"] == []


def test_companion_all_project_scope_without_any_client_says_none_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _must_not_run(_plan: Any) -> Any:
        raise AssertionError("run_setup must not be called when no client is found")

    monkeypatch.setattr("datacron.companion.api.run_setup", _must_not_run)
    migration = _companion_all_project(tmp_path)

    assert t("cli.setup.no_clients_detected", locale="en") in migration["warnings"]
    assert migration["client_installs"] == []


# --- 5. setup ----------------------------------------------------------------------------


@pytest.mark.parametrize("locale", ["en", "fr"])
@pytest.mark.parametrize(
    ("client", "present"),
    [
        (_CLAUDE_DESKTOP, (_CLAUDE_DESKTOP,)),
        (_LMSTUDIO, (_LMSTUDIO,)),
        (_WINDSURF, (_WINDSURF,)),
        ("all", (_CLAUDE_DESKTOP, _LMSTUDIO, _WINDSURF)),
    ],
)
def test_setup_project_scope_names_the_missing_scope_and_writes_nothing(
    tmp_path: Path, client: str, present: tuple[str, ...], locale: str
) -> None:
    makers = {_CLAUDE_DESKTOP: _desktop_dir, _LMSTUDIO: _lmstudio_dir, _WINDSURF: _windsurf_dir}
    for client_id in present:
        makers[client_id]()
    vault = tmp_path / "vault"
    initialize_vault(vault)

    result = asyncio.run(
        run_setup(
            SetupPlan(
                vault_path=vault,
                build_index=False,
                client=client,
                install_scope=_SCOPE_PROJECT,
                locale=locale,
                claude_clients_as_detected=True,
            )
        )
    )

    assert _unsupported(", ".join(present), locale) in result.warnings
    assert result.client_installs == []
    assert result.client_errors == []
    assert not config_path_for_platform().exists()
    assert not (Path.home() / ".lmstudio" / "mcp.json").exists()
    assert not (Path.home() / ".codeium" / "windsurf" / "mcp_config.json").exists()
    assert not (vault / ".mcp.json").exists()


def test_the_unsupported_scope_text_is_translated() -> None:
    english = _unsupported(_LMSTUDIO, "en")
    french = _unsupported(_LMSTUDIO, "fr")

    assert english != french
    assert "{" not in english
    assert "{" not in french


# --- 6. failure path ---------------------------------------------------------------------


def test_a_failed_row_keeps_the_source_and_shows_the_setup_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")

    async def _failing_setup(_plan: Any) -> Any:
        return SimpleNamespace(
            client_installs=[_failed_row(tmp_path / "config.json")],
            client_errors=[],
            warnings=[_SOME_WARNING],
        )

    monkeypatch.setattr("datacron.migration.run_setup", _failing_setup)

    result = _migrate_cli(docs, tmp_path / "memory", "--client", _CLAUDE_CODE, "--cleanup-source")

    assert result.exit_code == 1, result.output
    assert _SOME_WARNING in result.output
    assert t("migration.warning.cleanup_skipped_client_errors", locale="en") in result.output
    assert (docs / _MEMORY_FOLDER / "fact.md").is_file()


# --- 7. regression guards ----------------------------------------------------------------


def test_an_absent_client_on_project_scope_still_reports_not_detected(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")

    result = asyncio.run(
        migrate_vault_to_dual(
            docs,
            tmp_path / "memory",
            keep_source=False,
            client=_LMSTUDIO,
            install_scope=_SCOPE_PROJECT,
        )
    )

    assert _not_detected(_LMSTUDIO, _SCOPE_PROJECT) in result.warnings
    assert result.source_cleaned is True


def test_a_warning_alone_neither_fails_the_command_nor_keeps_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")

    async def _warning_setup(_plan: Any) -> Any:
        return SimpleNamespace(client_installs=[], client_errors=[], warnings=[_SOME_WARNING])

    monkeypatch.setattr("datacron.migration.run_setup", _warning_setup)

    result = _migrate_cli(docs, tmp_path / "memory", "--client", _CLAUDE_CODE, "--cleanup-source")

    assert result.exit_code == 0, result.output
    assert _SOME_WARNING in result.output
    assert not (docs / _MEMORY_FOLDER / "fact.md").exists()
