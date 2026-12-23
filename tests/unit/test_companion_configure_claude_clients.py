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
"""Claude Desktop and Claude Code are written like any other client by Configure and migration."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from typer.testing import CliRunner

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.cli import app as cli_app
from datacron.companion import api as companion_api
from datacron.companion.api import run_companion_mcp_setup, run_companion_migration
from datacron.config_contract import write_companion_profile_cas
from datacron.i18n import t
from datacron.installers.claude_desktop import (
    ClaudeDesktopConfigError,
    MCPServerInvocation,
    config_path_for_platform,
)
from datacron.installers.mcp_clients import InstallOutcome, client_display_name
from datacron.migration import (
    MigrationResult,
    client_reconfiguration_failed,
    migrate_vault_to_dual,
)
from datacron.setup_wizard import SetupPlan, run_setup

_ENV_VAULT_ROOT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_READ_PATHS: Final[str] = "DATACRON_READ_PATHS"
_ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_CLAUDE_DESKTOP: Final[str] = "claude-desktop"
_CLAUDE_CODE: Final[str] = "claude-code"
_SERVER_KEY: Final[str] = "datacron"
_MEMORY_FOLDER: Final[str] = "_memory"
_SERVER_COMMAND: Final[str] = "datacron-mcp"


@pytest.fixture(autouse=True)
def _deterministic_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    """No client is detected through a binary on PATH; only marker files count."""
    monkeypatch.setattr("datacron.installers.mcp_clients.shutil.which", lambda _name: None)
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command=_SERVER_COMMAND, args=()),
    )


def _vault(tmp_path: Path) -> Path:
    root = (tmp_path / "vault").resolve()
    initialize_vault(root)
    return root


def _profile(tmp_path: Path, vault: Path, *, language: str = "en") -> Path:
    path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {
            "vault_path": str(vault),
            "memory_vault_path": "",
            "enable_write": False,
            "ui_language": language,
        },
        path=path,
        expect_absent=True,
    )
    return path


def _claude_code_config() -> Path:
    return Path.home() / ".claude.json"


def _write_json(path: Path, content: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")


def _datacron_env(path: Path) -> dict[str, str]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    env: dict[str, str] = loaded["mcpServers"][_SERVER_KEY]["env"]
    return env


def _detect_claude_desktop() -> Path:
    config = config_path_for_platform()
    config.parent.mkdir(parents=True, exist_ok=True)
    return config


def _configure(profile: Path, client: str, scope: str = "both") -> dict[str, Any]:
    return asyncio.run(
        run_companion_mcp_setup({"client": client, "install_scope": scope}, profile_path=profile)
    )


def _migration_result(
    vault: Path, memory: Path, *, source_cleaned: bool = False
) -> MigrationResult:
    return MigrationResult(
        vault_path=vault,
        memory_vault_path=memory,
        copied_sidecar_files=1,
        copied_memory_files=1,
        verified_files=2,
        indexed_notes=1,
        indexed_chunks=1,
        source_cleaned=source_cleaned,
    )


def _failed_row(path: Path) -> InstallOutcome:
    return InstallOutcome(
        _CLAUDE_CODE, "Claude Code", "user", path, installed=False, detail="denied"
    )


def _written_row(path: Path) -> InstallOutcome:
    return InstallOutcome(_CLAUDE_CODE, "Claude Code", "user", path, installed=True)


# --- a. Claude Desktop through the Companion ---------------------------------------------


def test_configure_claude_desktop_reports_a_row_and_writes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    config = _detect_claude_desktop()

    def _direct_writer(*_args: Any, **_kwargs: Any) -> Path:
        raise AssertionError("the direct Claude Desktop writer must not be used")

    monkeypatch.setattr(setup_wizard, "install_claude_desktop_config", _direct_writer)

    result = _configure(profile, _CLAUDE_DESKTOP)

    assert result["errors"] == []
    assert [(row["client_id"], row["installed"]) for row in result["installed"]] == [
        (_CLAUDE_DESKTOP, True)
    ]
    assert result["installed"][0]["config_path"] == str(config)
    assert _datacron_env(config)[_ENV_VAULT_ROOT] == str(vault)


# --- b. Claude Code through the Companion ------------------------------------------------


def test_configure_claude_code_writes_user_and_project_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    user_config = _claude_code_config()
    _write_json(
        user_config,
        {
            "projects": {"some/project": {"allowedTools": []}},
            "mcpServers": {"other": {"command": "other-server", "args": []}},
        },
    )

    def _snippet(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("the paste snippet must not be built")

    monkeypatch.setattr(setup_wizard, "claude_code_stdio_config", _snippet)

    result = _configure(profile, _CLAUDE_CODE, "both")

    assert result["errors"] == []
    rows = {row["scope"]: row for row in result["installed"]}
    assert set(rows) == {"user", "project"}
    assert all(row["installed"] for row in rows.values())
    assert rows["user"]["config_path"] == str(user_config)
    project_config = vault / ".mcp.json"
    assert rows["project"]["config_path"] == str(project_config)
    assert _datacron_env(user_config)[_ENV_VAULT_ROOT] == str(vault)
    assert _datacron_env(project_config)[_ENV_VAULT_ROOT] == str(vault)
    stored = json.loads(user_config.read_text(encoding="utf-8"))
    assert stored["projects"] == {"some/project": {"allowedTools": []}}
    assert stored["mcpServers"]["other"] == {"command": "other-server", "args": []}


# --- c. Not detected ----------------------------------------------------------------------


@pytest.mark.parametrize("locale", ["en", "fr"])
@pytest.mark.parametrize("client", [_CLAUDE_DESKTOP, _CLAUDE_CODE])
def test_configure_reports_a_claude_client_that_is_not_detected(
    tmp_path: Path, client: str, locale: str
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault, language=locale)

    result = _configure(profile, client, "both")

    assert result["installed"] == []
    assert result["errors"] == []
    expected = t("companion.mcp.warn_not_found", locale=locale, names=client_display_name(client))
    assert result["warnings"] == [expected]


# --- d. Command resolution failure --------------------------------------------------------


def test_command_resolution_failure_is_an_error_not_an_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    _write_json(_claude_code_config(), {})

    def _unresolvable() -> MCPServerInvocation:
        raise ClaudeDesktopConfigError("no command")

    monkeypatch.setattr(setup_wizard, "resolve_mcp_invocation", _unresolvable)

    result = _configure(profile, _CLAUDE_CODE, "user")

    assert result["errors"]
    assert result["installed"] == []


# --- e. run_setup level -------------------------------------------------------------------


def test_run_setup_registers_claude_code_only_when_asked(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _write_json(_claude_code_config(), {})

    registered = asyncio.run(
        run_setup(
            SetupPlan(
                vault_path=vault,
                build_index=False,
                client=_CLAUDE_CODE,
                install_scope="user",
                claude_clients_as_detected=True,
            )
        )
    )
    assert registered.stdio_config is None
    assert [(row.client_id, row.installed) for row in registered.client_installs] == [
        (_CLAUDE_CODE, True)
    ]

    snippet = asyncio.run(
        run_setup(
            SetupPlan(
                vault_path=vault,
                build_index=False,
                client=_CLAUDE_CODE,
                install_scope="user",
            )
        )
    )
    assert snippet.stdio_config is not None
    assert snippet.client_installs == []


# --- f. Migration keeps each client's own write setting -----------------------------------


def test_migration_keeps_the_claude_code_write_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    memory = (tmp_path / "memory").resolve()
    memory.mkdir()
    profile = _profile(tmp_path, vault)
    write_paths = os.pathsep.join(str(path) for path in setup_wizard.default_write_paths(vault))
    claude_config = _claude_code_config()
    _write_json(
        claude_config,
        {
            "mcpServers": {
                _SERVER_KEY: {
                    "command": "old",
                    "args": [],
                    "env": {
                        _ENV_VAULT_ROOT: str(vault),
                        _ENV_READ_PATHS: str(vault),
                        _ENV_WRITE_PATHS: write_paths,
                    },
                }
            }
        },
    )
    cursor_config = Path.home() / ".cursor" / "mcp.json"
    _write_json(
        cursor_config,
        {
            "mcpServers": {
                _SERVER_KEY: {
                    "command": "old",
                    "args": [],
                    "env": {_ENV_VAULT_ROOT: str(vault), _ENV_READ_PATHS: str(vault)},
                }
            }
        },
    )

    async def _copy_engine(vault_root: Path, memory_root: Path, **_kwargs: Any) -> MigrationResult:
        return _migration_result(vault_root, memory_root)

    monkeypatch.setattr(companion_api, "migrate_vault_to_dual", _copy_engine)

    out = asyncio.run(
        run_companion_migration(
            {"vault_path": str(vault), "memory_vault_path": str(memory)}, profile_path=profile
        )
    )

    assert out["migration"]["client_errors"] == []
    written = {row["client_id"]: row["installed"] for row in out["migration"]["client_installs"]}
    assert written == {_CLAUDE_CODE: True, "cursor": True}
    code_env = _datacron_env(claude_config)
    assert code_env[_ENV_WRITE_PATHS]
    assert str(memory / _MEMORY_FOLDER) in code_env[_ENV_WRITE_PATHS]
    assert code_env[_ENV_MEMORY_ROOT] == str(memory)
    cursor_env = _datacron_env(cursor_config)
    assert _ENV_WRITE_PATHS not in cursor_env
    assert cursor_env[_ENV_MEMORY_ROOT] == str(memory)


# --- g. Single-Vault profile inherits the memory vault ------------------------------------


def test_configure_claude_code_inherits_the_memory_vault_of_its_entry(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)
    memory = (tmp_path / "memory").resolve()
    memory.mkdir()
    profile = _profile(tmp_path, vault)
    claude_config = _claude_code_config()
    _write_json(
        claude_config,
        {
            "mcpServers": {
                _SERVER_KEY: {
                    "command": "old",
                    "args": [],
                    "env": {_ENV_VAULT_ROOT: str(vault), _ENV_MEMORY_ROOT: str(memory)},
                }
            }
        },
    )

    result = _configure(profile, _CLAUDE_CODE, "user")

    page = t("companion.nav.vaults", locale="en")
    kept = t("companion.mcp.warn_memory_kept", locale="en", path=str(memory), page=page)
    assert kept in result["warnings"]
    assert _datacron_env(claude_config)[_ENV_MEMORY_ROOT] == str(memory)


# --- h. Cleanup gate ----------------------------------------------------------------------


def test_reconfiguration_failure_helper(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    assert client_reconfiguration_failed([], []) is False
    assert client_reconfiguration_failed([_written_row(config)], []) is False
    assert client_reconfiguration_failed([], ["boom"]) is True
    assert client_reconfiguration_failed([_failed_row(config)], []) is True
    assert client_reconfiguration_failed([_written_row(config), _failed_row(config)], []) is True


def _cleanup_payload(vault: Path, memory: Path, client: str) -> dict[str, Any]:
    return {
        "vault_path": str(vault),
        "memory_vault_path": str(memory),
        "client": client,
        "keep_source": False,
        "confirm_cleanup": True,
    }


def test_companion_keeps_the_source_when_an_install_row_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    memory = tmp_path / "memory"
    profile = _profile(tmp_path, vault)
    calls: list[dict[str, Any]] = []

    async def _engine(vault_root: Path, memory_root: Path, **kwargs: Any) -> MigrationResult:
        calls.append(kwargs)
        return _migration_result(vault_root, memory_root)

    async def _failing_setup(_plan: Any) -> Any:
        return SimpleNamespace(
            client_installs=[_failed_row(tmp_path / "config.json")],
            client_errors=[],
            warnings=[],
            stdio_config=None,
        )

    monkeypatch.setattr(companion_api, "migrate_vault_to_dual", _engine)
    monkeypatch.setattr(companion_api, "run_setup", _failing_setup)

    out = asyncio.run(
        run_companion_migration(_cleanup_payload(vault, memory, _CLAUDE_CODE), profile_path=profile)
    )

    assert all("cleanup_only" not in call for call in calls)
    assert out["migration"]["source_cleaned"] is False
    assert (
        t("migration.warning.cleanup_skipped_client_errors", locale="en")
        in (out["migration"]["warnings"])
    )


def test_companion_cleans_the_source_when_a_client_is_not_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    memory = tmp_path / "memory"
    profile = _profile(tmp_path, vault)
    calls: list[dict[str, Any]] = []

    async def _engine(vault_root: Path, memory_root: Path, **kwargs: Any) -> MigrationResult:
        calls.append(kwargs)
        return _migration_result(
            vault_root, memory_root, source_cleaned=bool(kwargs.get("cleanup_only"))
        )

    monkeypatch.setattr(companion_api, "migrate_vault_to_dual", _engine)

    out = asyncio.run(
        run_companion_migration(_cleanup_payload(vault, memory, _CLAUDE_CODE), profile_path=profile)
    )

    assert out["migration"]["client_installs"] == []
    assert out["migration"]["client_errors"] == []
    assert {"cleanup_only": True} in calls
    assert out["migration"]["source_cleaned"] is True


def _single_vault(root: Path) -> Path:
    initialize_vault(root)
    (root / _MEMORY_FOLDER).mkdir()
    (root / _MEMORY_FOLDER / "fact.md").write_text("# Fact\n\nv1\n", encoding="utf-8")
    return root


def test_engine_keeps_the_source_when_an_install_row_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"

    async def _failing_setup(_plan: Any) -> Any:
        return SimpleNamespace(
            client_installs=[_failed_row(tmp_path / "config.json")],
            client_errors=[],
            warnings=[],
        )

    monkeypatch.setattr("datacron.migration.run_setup", _failing_setup)

    result = asyncio.run(
        migrate_vault_to_dual(docs, memory, keep_source=False, client=_CLAUDE_CODE)
    )

    assert result.source_cleaned is False
    assert t("migration.warning.cleanup_skipped_client_errors", locale="en") in result.warnings
    assert (docs / _MEMORY_FOLDER / "fact.md").is_file()


def _migrate_memory_cli(docs: Path, memory: Path) -> Any:
    return CliRunner().invoke(
        cli_app,
        [
            "migrate-memory",
            "--vault",
            str(docs),
            "--memory-vault",
            str(memory),
            "--client",
            _CLAUDE_CODE,
        ],
    )


def test_migrate_memory_command_fails_and_lists_a_failed_client_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"

    async def _failing_setup(_plan: Any) -> Any:
        return SimpleNamespace(
            client_installs=[_failed_row(tmp_path / "config.json")],
            client_errors=[],
            warnings=[],
        )

    monkeypatch.setattr("datacron.migration.run_setup", _failing_setup)

    result = _migrate_memory_cli(docs, memory)

    assert result.exit_code == 1, result.output
    assert "Claude Code (user)" in result.output
    assert "denied" in result.output


def test_migrate_memory_command_still_succeeds_for_an_undetected_client(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"

    result = _migrate_memory_cli(docs, memory)

    assert result.exit_code == 0, result.output
    assert "[err]" not in result.output
    assert "[FAILED]" not in result.output


def test_engine_cleans_the_source_when_a_client_is_not_detected(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"

    result = asyncio.run(
        migrate_vault_to_dual(docs, memory, keep_source=False, client=_CLAUDE_CODE)
    )

    assert result.client_installs == []
    assert result.client_errors == []
    assert result.source_cleaned is True
