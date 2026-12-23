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
"""A source cleanup is refused while an MCP client entry still uses the source."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Final

import pytest
from typer.testing import CliRunner

from datacron import migration as migration_mod
from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.cli import app as cli_app
from datacron.companion.api import run_companion_migration
from datacron.config_contract import write_companion_profile_cas
from datacron.i18n import t
from datacron.installers.claude_desktop import MCPServerInvocation
from datacron.migration import MigrationError, _clients_on_source_message, migrate_vault_to_dual
from datacron.setup_wizard import (
    SOURCE_USE_SOURCE,
    SOURCE_USE_UNDETERMINED,
    SOURCE_USE_UNREADABLE,
    clients_using_source,
)

_ENV_VAULT_ROOT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
_ENV_RUNBOOK_VAULT: Final[str] = "DATACRON_RUNBOOK_VAULT"
_SERVER_KEY: Final[str] = "datacron"
_MEMORY_FOLDER: Final[str] = "_memory"
_RUNBOOKS_FOLDER: Final[str] = "_runbooks"
_SIDECAR_FOLDER: Final[str] = ".datacron"
_TOMBSTONE_PREFIX: Final[str] = "migration-tombstone-"
_SCOPE_USER: Final[str] = "user"
_SCOPE_PROJECT: Final[str] = "project"
_CLIENT_NONE: Final[str] = "none"
_CLIENT_ALL: Final[str] = "all"
_CLIENT_CURSOR: Final[str] = "cursor"
_REASON_EN_SOURCE: Final[str] = "still on the old layout"
_REASON_FR_SOURCE: Final[str] = "encore sur l'ancienne organisation"
_STATE_REFUSED_EN: Final[str] = "cleanup not completed, see the warning"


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
    (root / _RUNBOOKS_FOLDER).mkdir()
    (root / _RUNBOOKS_FOLDER / "book.md").write_text("# Book\n\nv1\n", encoding="utf-8")
    return root.resolve()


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


def _cursor_user() -> Path:
    return Path.home() / ".cursor" / "mcp.json"


def _gemini_user() -> Path:
    return Path.home() / ".gemini" / "settings.json"


def _antigravity_project(docs: Path) -> Path:
    return docs / ".agents" / "mcp_config.json"


def _write_entry(path: Path, env: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = {"mcpServers": {_SERVER_KEY: {"command": "datacron-mcp", "args": [], "env": env}}}
    path.write_text(json.dumps(content), encoding="utf-8")


def _old_entry(path: Path, docs: Path) -> None:
    """An entry on the old layout: it names the docs vault and no memory vault."""
    _write_entry(path, {_ENV_VAULT_ROOT: str(docs)})


def _dual_entry(path: Path, docs: Path, memory: Path) -> None:
    _write_entry(path, {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(memory)})


def _source_files(docs: Path) -> set[str]:
    return {str(item.relative_to(docs)) for item in docs.rglob("*") if item.is_file()}


def _migrate_cli(docs: Path, memory: Path, *extra: str) -> Any:
    return CliRunner().invoke(
        cli_app,
        ["migrate-memory", "--vault", str(docs), "--memory-vault", str(memory), *extra],
    )


def _copy_only(docs: Path, memory: Path) -> None:
    """Run the full migration with the source kept and no client touched."""
    result = _migrate_cli(docs, memory, "--client", _CLIENT_NONE)
    assert result.exit_code == 0, result.output


def _uses(docs: Path) -> list[tuple[str, str, str]]:
    return [(item.display_name, item.scope, item.reason) for item in clients_using_source(docs)]


def _row(name: str, path: Path, reason: str, scope: str = _SCOPE_USER) -> str:
    return f"{name} ({scope}): {path} [{reason}]"


# --- 1-4. full run ------------------------------------------------------------------------


def test_client_cursor_keeps_the_source_and_names_gemini_on_the_old_layout(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    _old_entry(_cursor_user(), docs)
    _old_entry(_gemini_user(), docs)

    result = _migrate_cli(docs, memory, "--client", _CLIENT_CURSOR, "--cleanup-source")

    assert result.exit_code == 1, result.output
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()
    assert _row("Gemini CLI", _gemini_user(), _REASON_EN_SOURCE) in result.output
    assert f"Cursor (user): {_cursor_user()} [" not in result.output
    assert _STATE_REFUSED_EN in result.output


def test_scope_project_names_an_old_user_entry(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _old_entry(_cursor_user(), docs)

    result = _migrate_cli(
        docs,
        tmp_path / "memory",
        "--client",
        _CLIENT_CURSOR,
        "--scope",
        "project",
        "--cleanup-source",
    )

    assert result.exit_code == 1, result.output
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()
    assert _row("Cursor", _cursor_user(), _REASON_EN_SOURCE) in result.output


def test_client_none_names_an_old_entry(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _old_entry(_gemini_user(), docs)

    result = _migrate_cli(docs, tmp_path / "memory", "--client", _CLIENT_NONE, "--cleanup-source")

    assert result.exit_code == 1, result.output
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()
    assert (docs / _RUNBOOKS_FOLDER / "book.md").exists()
    assert _row("Gemini CLI", _gemini_user(), _REASON_EN_SOURCE) in result.output


def test_a_leftover_project_mcp_json_in_the_vault_keeps_the_source(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    leftover = docs / ".mcp.json"
    _old_entry(leftover, docs)

    result = _migrate_cli(
        docs,
        tmp_path / "memory",
        "--client",
        _CLIENT_ALL,
        "--scope",
        _SCOPE_USER,
        "--cleanup-source",
    )

    assert result.exit_code == 1, result.output
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()
    assert _row("Claude Code", leftover, _REASON_EN_SOURCE, _SCOPE_PROJECT) in result.output


def test_the_engine_flags_the_blocked_cleanup(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _old_entry(_gemini_user(), docs)

    outcome = asyncio.run(
        migrate_vault_to_dual(docs, tmp_path / "memory", keep_source=False, client=_CLIENT_NONE)
    )

    assert outcome.cleanup_blocked_by_clients is True
    assert outcome.source_cleaned is False
    assert any("Gemini CLI" in warning for warning in outcome.warnings)


# --- 5. cleanup-only ----------------------------------------------------------------------


def test_cleanup_only_moves_nothing_while_a_client_uses_the_source(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    _copy_only(docs, memory)
    _old_entry(_gemini_user(), docs)
    before = _source_files(docs)

    result = _migrate_cli(docs, memory, "--cleanup-only")

    assert result.exit_code == 1, result.output
    assert "Gemini CLI" in result.output
    assert _source_files(docs) == before
    assert not list((docs / _SIDECAR_FOLDER).glob(f"{_TOMBSTONE_PREFIX}*"))
    assert not list(docs.glob(f"{_TOMBSTONE_PREFIX}*"))

    _dual_entry(_gemini_user(), docs, memory)
    done = _migrate_cli(docs, memory, "--cleanup-only")

    assert done.exit_code == 0, done.output
    assert not (docs / _MEMORY_FOLDER).exists()
    assert not (docs / _RUNBOOKS_FOLDER).exists()


# --- 6-9, 11. the entry rules ---------------------------------------------------------------


def test_another_vaults_entry_whose_memory_root_is_this_vault_blocks(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    other = tmp_path / "other"
    other.mkdir()
    _write_entry(
        _gemini_user(),
        {_ENV_VAULT_ROOT: str(other), _ENV_MEMORY_ROOT: str(docs / _MEMORY_FOLDER)},
    )

    result = _migrate_cli(docs, tmp_path / "memory", "--client", _CLIENT_NONE, "--cleanup-source")

    assert result.exit_code == 1, result.output
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()
    assert _uses(docs) == [("Gemini CLI", _SCOPE_USER, SOURCE_USE_SOURCE)]


def test_a_project_config_of_an_undetected_client_and_antigravity_are_named(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    codex = docs / ".codex" / "config.toml"
    codex.parent.mkdir(parents=True)
    codex.write_text(
        f'[mcp_servers.datacron.env]\n{_ENV_VAULT_ROOT} = "{docs.as_posix()}"\n',
        encoding="utf-8",
    )
    _old_entry(_antigravity_project(docs), docs)

    assert sorted(_uses(docs)) == [
        ("Antigravity", _SCOPE_PROJECT, SOURCE_USE_SOURCE),
        ("Codex CLI", _SCOPE_PROJECT, SOURCE_USE_SOURCE),
    ]


@pytest.mark.parametrize(
    ("memory", "expected"),
    [
        (None, SOURCE_USE_SOURCE),
        ("", SOURCE_USE_SOURCE),
        ("   ", SOURCE_USE_SOURCE),
        ("VAULT", SOURCE_USE_SOURCE),
        ("VAULT_UPPER", SOURCE_USE_SOURCE),
        ("INSIDE", SOURCE_USE_SOURCE),
        ("relative/memory", SOURCE_USE_UNDETERMINED),
        ("${MEMORY_HOME}", SOURCE_USE_UNDETERMINED),
        (7, SOURCE_USE_UNDETERMINED),
        ("OTHER", None),
    ],
)
def test_the_memory_value_of_an_entry_naming_this_vault(
    tmp_path: Path, memory: object, expected: str | None
) -> None:
    docs = _single_vault(tmp_path / "docs")
    other = tmp_path / "dedicated-memory"
    other.mkdir()
    substitutions: dict[str, object] = {
        "VAULT": str(docs),
        "VAULT_UPPER": str(docs).upper() if sys.platform == "win32" else str(docs),
        "INSIDE": str(docs / _MEMORY_FOLDER),
        "OTHER": str(other),
    }
    env: dict[str, Any] = {_ENV_VAULT_ROOT: str(docs)}
    if memory is not None:
        env[_ENV_MEMORY_ROOT] = (
            substitutions.get(memory, memory) if isinstance(memory, str) else memory
        )
    _write_entry(_gemini_user(), env)

    found = _uses(docs)

    assert found == ([] if expected is None else [("Gemini CLI", _SCOPE_USER, expected)])


def test_a_variable_set_only_in_the_shell_does_not_rescue_an_entry_naming_the_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    monkeypatch.setenv(_ENV_MEMORY_ROOT, str(tmp_path / "memory"))
    _old_entry(_gemini_user(), docs)

    assert _uses(docs) == [("Gemini CLI", _SCOPE_USER, SOURCE_USE_SOURCE)]


@pytest.mark.parametrize("vault_text", ["${workspaceFolder}", "relative/vault"])
def test_a_project_entry_with_an_unresolved_vault_is_undetermined(
    tmp_path: Path, vault_text: str
) -> None:
    docs = _single_vault(tmp_path / "docs")
    project = docs / ".cursor" / "mcp.json"
    _write_entry(project, {_ENV_VAULT_ROOT: vault_text})

    assert _uses(docs) == [("Cursor", _SCOPE_PROJECT, SOURCE_USE_UNDETERMINED)]


def test_a_user_entry_with_an_unexpanded_vault_is_undetermined(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: "${workspaceFolder}"})

    assert _uses(docs) == [("Cursor", _SCOPE_USER, SOURCE_USE_UNDETERMINED)]


def test_an_unreadable_file_that_may_hold_an_entry_is_named(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _gemini_user().parent.mkdir(parents=True)
    _gemini_user().write_bytes(b'{"mcpServers": {"Datacron": not json')

    result = _migrate_cli(docs, tmp_path / "memory", "--client", _CLIENT_NONE, "--cleanup-source")

    assert _uses(docs) == [("Gemini CLI", _SCOPE_USER, SOURCE_USE_UNREADABLE)]
    assert result.exit_code == 1, result.output
    assert _row("Gemini CLI", _gemini_user(), "unreadable file") in result.output
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()


def test_an_entry_without_a_vault_takes_it_from_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_gemini_user(), {})
    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: "  "})
    undetermined = [
        ("Cursor", _SCOPE_USER, SOURCE_USE_UNDETERMINED),
        ("Gemini CLI", _SCOPE_USER, SOURCE_USE_UNDETERMINED),
    ]
    assert sorted(_uses(docs)) == undetermined

    monkeypatch.setenv(_ENV_VAULT_ROOT, str(docs))
    assert sorted(_uses(docs)) == [
        ("Cursor", _SCOPE_USER, SOURCE_USE_SOURCE),
        ("Gemini CLI", _SCOPE_USER, SOURCE_USE_SOURCE),
    ]

    # The shell may cause a block, never a pass: a GUI client does not inherit it.
    monkeypatch.setenv(_ENV_MEMORY_ROOT, str(tmp_path / "memory"))
    assert sorted(_uses(docs)) == undetermined

    monkeypatch.setenv(_ENV_MEMORY_ROOT, str(docs / _MEMORY_FOLDER))
    assert sorted(_uses(docs)) == [
        ("Cursor", _SCOPE_USER, SOURCE_USE_SOURCE),
        ("Gemini CLI", _SCOPE_USER, SOURCE_USE_SOURCE),
    ]


# --- 10. Companion ---------------------------------------------------------------------------


def test_companion_full_flow_warns_and_keeps_the_source_and_the_button_refuses(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    _old_entry(_cursor_user(), docs)
    _old_entry(_gemini_user(), docs)
    profile = _profile(tmp_path, docs)

    out = asyncio.run(
        run_companion_migration(
            {
                "vault_path": str(docs),
                "memory_vault_path": str(memory),
                "client": _CLIENT_CURSOR,
                "install_scope": _SCOPE_USER,
                "keep_source": False,
                "confirm_cleanup": True,
            },
            profile_path=profile,
        )
    )

    migration = out["migration"]
    assert migration["source_cleaned"] is False
    scope = t("companion.choices.scope_short_user", locale="en")
    row = _row("Gemini CLI", _gemini_user(), _REASON_EN_SOURCE, scope)
    assert any(row in w for w in migration["warnings"])
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()

    with pytest.raises(MigrationError, match=rf"Gemini CLI \({scope}\)"):
        asyncio.run(
            run_companion_migration(
                {
                    "vault_path": str(docs),
                    "memory_vault_path": str(memory),
                    "cleanup_only": True,
                    "confirm_cleanup": True,
                },
                profile_path=profile,
            )
        )
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()


# --- 12. texts -------------------------------------------------------------------------------


def test_the_message_is_localized_in_english_and_french(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _old_entry(_gemini_user(), docs)

    english = _clients_on_source_message(docs, tmp_path / "memory", locale="en")
    french = _clients_on_source_message(docs, tmp_path / "memory", locale="fr")

    assert english is not None
    assert french is not None
    assert english.startswith("The source was kept:")
    assert _row("Gemini CLI", _gemini_user(), _REASON_EN_SOURCE) in english
    assert french.startswith("La source a été conservée")
    assert _row("Gemini CLI", _gemini_user(), _REASON_FR_SOURCE) in french
    assert "Clients MCP" in french
    assert "MCP Clients" in english


def test_the_refused_state_line_exists_in_both_languages() -> None:
    assert t("cli.migrate_memory.state_kept_refused", locale="en") == _STATE_REFUSED_EN
    assert "nettoyage non terminé" in t("cli.migrate_memory.state_kept_refused", locale="fr")
    for reason in ("source", "undetermined", "unreadable", "all_clients"):
        assert t(f"migration.client_reason.{reason}", locale="fr") != (
            t(f"migration.client_reason.{reason}", locale="en")
        )


def test_the_generic_row_names_all_client_configurations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")

    def _explode(**_kwargs: object) -> list[object]:
        raise OSError("boom")

    monkeypatch.setattr(setup_wizard, "discover_unregistration_targets", _explode)

    found = clients_using_source(docs)
    message = _clients_on_source_message(docs, tmp_path / "memory", locale="en")

    assert [(item.config_path, item.reason) for item in found] == [(None, SOURCE_USE_UNREADABLE)]
    assert message is not None
    assert "MCP client configurations [unreadable file]" in message


# --- guards: the cleanup goes on -----------------------------------------------------------


def _assert_cleaned(docs: Path, result: Any) -> None:
    assert result.exit_code == 0, result.output
    assert not (docs / _MEMORY_FOLDER).exists()
    assert not (docs / _RUNBOOKS_FOLDER).exists()


def test_an_entry_on_another_dedicated_memory_vault_does_not_block(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _dual_entry(_gemini_user(), docs, elsewhere)

    _assert_cleaned(
        docs,
        _migrate_cli(docs, tmp_path / "memory", "--client", _CLIENT_NONE, "--cleanup-source"),
    )


def test_a_dual_entry_with_stale_runbook_and_write_paths_does_not_block(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    _write_entry(
        _gemini_user(),
        {
            _ENV_VAULT_ROOT: str(docs),
            _ENV_MEMORY_ROOT: str(memory),
            _ENV_RUNBOOK_VAULT: str(docs / _RUNBOOKS_FOLDER),
            _ENV_WRITE_PATHS: os.pathsep.join([str(docs / _MEMORY_FOLDER), str(docs)]),
        },
    )

    _assert_cleaned(docs, _migrate_cli(docs, memory, "--client", _CLIENT_NONE, "--cleanup-source"))


def test_an_unreadable_file_without_datacron_does_not_block(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _gemini_user().parent.mkdir(parents=True)
    _gemini_user().write_bytes(b'{"mcpServers": {"other": not json')

    _assert_cleaned(
        docs,
        _migrate_cli(docs, tmp_path / "memory", "--client", _CLIENT_NONE, "--cleanup-source"),
    )


def test_an_entry_for_an_unrelated_vault_does_not_block(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    _old_entry(_gemini_user(), unrelated)

    _assert_cleaned(
        docs,
        _migrate_cli(docs, tmp_path / "memory", "--client", _CLIENT_NONE, "--cleanup-source"),
    )


# --- the decision order: memory first, then vault, then the fallback --------------------------


def _scoped_file(docs: Path, scope: str) -> Path:
    return docs / ".cursor" / "mcp.json" if scope == _SCOPE_PROJECT else _cursor_user()


_BOTH_SCOPES = pytest.mark.parametrize("scope", [_SCOPE_USER, _SCOPE_PROJECT])


@_BOTH_SCOPES
def test_an_absolute_dedicated_memory_does_not_block_whatever_the_vault_value(
    tmp_path: Path, scope: str
) -> None:
    docs = _single_vault(tmp_path / "docs")
    for vault_value in ("${workspaceFolder}", "relative/vault", str(docs), str(tmp_path / "x")):
        _write_entry(
            _scoped_file(docs, scope),
            {_ENV_VAULT_ROOT: vault_value, _ENV_MEMORY_ROOT: str(tmp_path / "memory")},
        )
        assert _uses(docs) == [], vault_value


@_BOTH_SCOPES
@pytest.mark.parametrize("memory", ["relative/memory", "~nobodyatall/memory", "${HOME}/m", 5])
def test_an_unresolved_memory_is_undetermined_whatever_the_vault(
    tmp_path: Path, scope: str, memory: object
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(
        _scoped_file(docs, scope),
        {_ENV_VAULT_ROOT: str(tmp_path / "elsewhere"), _ENV_MEMORY_ROOT: memory},
    )

    found = _uses(docs)

    assert [item[2] for item in found] == [SOURCE_USE_UNDETERMINED]


@_BOTH_SCOPES
def test_a_memory_inside_the_source_blocks_whatever_the_vault(tmp_path: Path, scope: str) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(
        _scoped_file(docs, scope),
        {_ENV_VAULT_ROOT: "${workspaceFolder}", _ENV_MEMORY_ROOT: str(docs / _MEMORY_FOLDER)},
    )

    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


def test_no_vault_and_no_memory_depends_on_the_scope(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_cursor_user(), {})
    assert _uses(docs) == [("Cursor", _SCOPE_USER, SOURCE_USE_UNDETERMINED)]

    (docs / ".cursor").mkdir()
    _cursor_user().unlink()
    _write_entry(docs / ".cursor" / "mcp.json", {})
    assert _uses(docs) == [("Cursor", _SCOPE_PROJECT, SOURCE_USE_SOURCE)]


@_BOTH_SCOPES
@pytest.mark.parametrize("vault_value", ["${workspaceFolder}", "relative/vault", 5])
def test_an_unresolved_vault_without_memory_is_undetermined(
    tmp_path: Path, scope: str, vault_value: object
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_scoped_file(docs, scope), {_ENV_VAULT_ROOT: vault_value})

    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_UNDETERMINED]


@_BOTH_SCOPES
@pytest.mark.parametrize(
    ("sub", "expected"),
    [
        ("", SOURCE_USE_SOURCE),
        (".datacron", SOURCE_USE_SOURCE),
        ("_memory", SOURCE_USE_SOURCE),
        ("_memory/sub/deeper", SOURCE_USE_SOURCE),
        ("_runbooks", SOURCE_USE_SOURCE),
        ("notes", None),
    ],
)
def test_a_vault_inside_the_source_folders_without_memory(
    tmp_path: Path, scope: str, sub: str, expected: str | None
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_scoped_file(docs, scope), {_ENV_VAULT_ROOT: str(docs / sub)})

    assert [item[2] for item in _uses(docs)] == ([] if expected is None else [expected])


def test_another_absolute_vault_without_memory_does_not_block(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: str(tmp_path / "elsewhere")})

    assert _uses(docs) == []


def test_the_entry_memory_wins_over_the_shell_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    elsewhere = str(tmp_path / "memory")
    inside = str(docs / _MEMORY_FOLDER)
    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: elsewhere})
    monkeypatch.setenv(_ENV_MEMORY_ROOT, inside)
    assert _uses(docs) == []

    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: inside})
    monkeypatch.setenv(_ENV_MEMORY_ROOT, elsewhere)
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


def test_the_shell_memory_is_used_only_when_the_vault_comes_from_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    inside = str(docs / _MEMORY_FOLDER)
    monkeypatch.setenv(_ENV_VAULT_ROOT, str(tmp_path / "other"))
    monkeypatch.setenv(_ENV_MEMORY_ROOT, inside)
    _write_entry(_cursor_user(), {})
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]

    # An entry that names another vault is not rescued, or condemned, by the shell memory.
    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: str(tmp_path / "other")})
    assert _uses(docs) == []


# --- other server names and spellings -----------------------------------------------------------


def _old_servers_json(path: Path, docs: Path, memory: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    good = {
        "command": "datacron-mcp",
        "env": {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(memory)},
    }
    old = {"command": "datacron-mcp", "env": {_ENV_VAULT_ROOT: str(docs)}}
    servers = {
        "datacron": good,
        "Datacron": old,
        "datacron-docs": old,
        "renamed": {"command": "uvx", "args": ["datacron-mcp"], "env": {}},
        "unrelated": {"command": "node", "env": {"OTHER": "1"}},
    }
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def test_other_server_names_are_checked_beside_a_valid_datacron_entry(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    _old_servers_json(_cursor_user(), docs, memory)

    found = clients_using_source(docs)

    assert sorted((item.server_name, item.reason) for item in found) == [
        ("Datacron", SOURCE_USE_SOURCE),
        ("datacron-docs", SOURCE_USE_SOURCE),
        ("renamed", SOURCE_USE_UNDETERMINED),
    ]
    message = _clients_on_source_message(docs, memory, locale="en")
    assert message is not None
    assert f'Cursor (user) "datacron-docs": {_cursor_user()} [{_REASON_EN_SOURCE}]' in message
    assert f"Cursor (user): {_cursor_user()}" not in message


def test_other_server_names_in_a_codex_toml_are_checked(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    codex = docs / ".codex" / "config.toml"
    codex.parent.mkdir(parents=True)
    codex.write_text(
        "[mcp_servers.datacron.env]\n"
        f'{_ENV_VAULT_ROOT} = "{docs.as_posix()}"\n'
        f'{_ENV_MEMORY_ROOT} = "{(tmp_path / "memory").as_posix()}"\n'
        "[mcp_servers.Datacron.env]\n"
        f'{_ENV_VAULT_ROOT} = "{docs.as_posix()}"\n'
        "[mcp_servers.datacron-docs]\n"
        'command = "datacron-mcp"\n'
        "[mcp_servers.datacron-docs.env]\n"
        f'{_ENV_VAULT_ROOT} = "{docs.as_posix()}"\n',
        encoding="utf-8",
    )

    found = clients_using_source(docs)

    assert sorted((item.server_name, item.reason) for item in found) == [
        ("Datacron", SOURCE_USE_SOURCE),
        ("datacron-docs", SOURCE_USE_SOURCE),
    ]


def test_spaces_dotdot_and_lowercase_env_keys_are_normalized(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory_inside = f"{docs}{os.sep}..{os.sep}docs{os.sep}{_MEMORY_FOLDER}"
    cases: list[dict[str, Any]] = [
        {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: f"  {docs / _MEMORY_FOLDER}  "},
        {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: memory_inside},
        {_ENV_VAULT_ROOT: f"  {docs}  "},
        {_ENV_VAULT_ROOT.lower(): str(docs)},
        {_ENV_VAULT_ROOT.lower(): str(docs), _ENV_MEMORY_ROOT.lower(): memory_inside},
    ]
    for env in cases:
        _write_entry(_cursor_user(), env)
        assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE], env


def test_a_utf16_file_that_cannot_be_parsed_is_named(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _gemini_user().parent.mkdir(parents=True)
    _gemini_user().write_bytes('{"mcpServers": {"datacron": not json'.encode("utf-16"))

    assert _uses(docs) == [("Gemini CLI", _SCOPE_USER, SOURCE_USE_UNREADABLE)]


def test_a_symlink_alias_of_the_vault_is_recognised(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    link = tmp_path / "alias"
    try:
        os.symlink(docs, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        # Windows without the symlink privilege: a junction is the same kind of alias.
        try:
            winapi = importlib.import_module("_winapi")
            winapi.CreateJunction(str(docs), str(link))
        except (ImportError, AttributeError, OSError):
            pytest.skip("the host refuses symbolic links")
    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: str(link / _MEMORY_FOLDER)})
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]

    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(link)})
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]

    _write_entry(
        _cursor_user(),
        {_ENV_VAULT_ROOT: str(tmp_path / "x"), _ENV_MEMORY_ROOT: str(link / "missing" / "deep")},
    )
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


def test_an_oserror_while_comparing_is_undetermined_not_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(
        _cursor_user(),
        {_ENV_VAULT_ROOT: str(tmp_path / "x"), _ENV_MEMORY_ROOT: str(tmp_path / "memory")},
    )

    def _refuse(_first: object, _second: object) -> bool:
        raise OSError("denied")

    monkeypatch.setattr(os.path, "samefile", _refuse)

    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_UNDETERMINED]


# --- command line text and lock ----------------------------------------------------------------


def test_a_refusal_prints_no_manual_deletion_advice(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _old_entry(_gemini_user(), docs)

    result = _migrate_cli(docs, tmp_path / "memory", "--client", _CLIENT_NONE, "--cleanup-source")

    assert result.exit_code == 1, result.output
    assert t("cli.migrate_memory.follow_up_source") not in result.output
    assert "remove .datacron/" not in result.output


def test_the_check_runs_while_the_source_lock_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    held: list[bool] = []
    state = {"locked": False}
    real_lock = migration_mod._source_write_lock

    class _Spy:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._inner = real_lock(*args, **kwargs)

        async def __aenter__(self) -> None:
            await self._inner.__aenter__()
            state["locked"] = True

        async def __aexit__(self, *exc: Any) -> None:
            state["locked"] = False
            await self._inner.__aexit__(*exc)

    def _spy_check(_vault: Path) -> list[object]:
        held.append(state["locked"])
        return []

    monkeypatch.setattr(migration_mod, "_source_write_lock", _Spy)
    monkeypatch.setattr(migration_mod, "clients_using_source", _spy_check)

    asyncio.run(
        migrate_vault_to_dual(docs, tmp_path / "memory", keep_source=False, client=_CLIENT_NONE)
    )

    assert held == [True]


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_a_kept_source_points_to_the_cleanup_only_option(locale: str) -> None:
    assert "--cleanup-only" in t("cli.migrate_memory.follow_up_source", locale=locale)


# --- which server entries are Datacron ---------------------------------------------------------


def _write_server(path: Path, name: str, entry: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": {name: entry}}), encoding="utf-8")


_WIN_LAUNCHER: Final[str] = "C:" + chr(92) + "tools" + chr(92) + "datacron-mcp.exe"


@pytest.mark.parametrize(
    "entry",
    [
        {"command": "python", "args": ["-m", "datacron.mcp.server"]},
        {"command": "uvx", "args": ["datacron"]},
        {"command": "uvx", "args": ["--from", "datacron[extras]", "datacron-mcp"]},
        {"command": "pipx", "args": ["run", "datacron"]},
        {"command": "uvx", "args": ["datacron==1.0"]},
        {"command": "sh", "args": ["-c", "uvx datacron-mcp"]},
        {"command": "docker", "args": ["run", "-e", "datacron_vault_root=/v", "image"]},
        {"command": _WIN_LAUNCHER},
        {"command": "/usr/local/bin/datacron.cmd"},
        {"command": "node", "args": ["C:/tools/datacron.exe"]},
        {"command": "any", "env": {"datacron_x": "1"}},
    ],
)
def test_an_entry_that_starts_datacron_counts_under_any_name(
    tmp_path: Path, entry: dict[str, Any]
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_server(_cursor_user(), "renamed", entry)

    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_UNDETERMINED]


@pytest.mark.parametrize(
    ("name", "entry"),
    [
        ("tools", {"command": "node", "args": ["--root", "G:/_Projects/Datacron"]}),
        ("git", {"command": "mcp-server-git", "args": ["--repository", "/home/me/datacron"]}),
        ("datacron-cloud", {"url": "https://example.test/mcp"}),
        ("other", {"command": "C:/Users/datacron/venv/python.exe", "args": ["server.py"]}),
        ("other", {"command": "uvx", "args": ["datacron-tools-helper-not"]}),
    ],
)
def test_an_entry_that_only_mentions_the_word_does_not_count(
    tmp_path: Path, name: str, entry: dict[str, Any]
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_server(_cursor_user(), name, entry)

    assert _uses(docs) == []


def test_a_server_named_datacron_with_a_command_counts_by_name(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_server(_cursor_user(), "datacron-docs", {"command": "my-wrapper"})

    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_UNDETERMINED]


# --- paths are resolved before the ancestors are walked ----------------------------------------


def test_a_memory_path_with_dotdot_that_leaves_the_vault_does_not_block(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    (tmp_path / "memory").mkdir()
    leaving = f"{docs}{os.sep}..{os.sep}memory"
    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: leaving})

    assert _uses(docs) == []


def test_a_link_inside_the_vault_to_a_dedicated_vault_does_not_block(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    dedicated = tmp_path / "dedicated"
    dedicated.mkdir()
    link = docs / "linked-memory"
    try:
        os.symlink(dedicated, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        try:
            winapi = importlib.import_module("_winapi")
            winapi.CreateJunction(str(dedicated), str(link))
        except (ImportError, AttributeError, OSError):
            pytest.skip("the host refuses symbolic links")
    _write_entry(_cursor_user(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(link)})

    assert _uses(docs) == []


# --- the --vault option of the server command --------------------------------------------------


def _serve(path: Path, args: list[str], env: dict[str, Any] | None = None) -> None:
    _write_server(
        path,
        "datacron",
        {"command": "datacron", "args": ["mcp", "serve", *args], "env": env or {}},
    )


@pytest.mark.parametrize("style", ["--vault X", "--vault=X", "-v X", "-vX"])
def test_a_vault_option_naming_this_vault_blocks_even_when_the_env_names_another(
    tmp_path: Path, style: str
) -> None:
    docs = _single_vault(tmp_path / "docs")
    other = tmp_path / "other"
    other.mkdir()
    args = (
        style.replace("X", str(docs)).split(" ", 1)
        if " " in style
        else [style.replace("X", str(docs))]
    )
    _serve(
        _cursor_user(),
        args,
        {_ENV_VAULT_ROOT: str(other), _ENV_MEMORY_ROOT: str(tmp_path / "memory")},
    )

    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


def test_a_vault_option_naming_another_vault_with_an_empty_env_does_not_block(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _serve(_cursor_user(), ["--vault", str(tmp_path / "other")])

    assert _uses(docs) == []


def test_the_env_memory_is_ignored_when_the_vault_option_differs_from_the_env_vault(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _serve(
        _cursor_user(),
        ["--vault", str(tmp_path / "other")],
        {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(docs / _MEMORY_FOLDER)},
    )

    assert _uses(docs) == []


def test_the_env_memory_applies_when_the_vault_option_equals_the_env_vault(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _serve(
        _cursor_user(),
        ["--vault", str(docs)],
        {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(tmp_path / "memory")},
    )
    assert _uses(docs) == []

    _serve(
        _cursor_user(),
        ["--vault", str(docs)],
        {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(docs / _MEMORY_FOLDER)},
    )
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


def test_a_relative_vault_option_is_undetermined_and_the_last_one_wins(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _serve(_cursor_user(), ["--vault", "relative/vault"])
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_UNDETERMINED]

    _serve(_cursor_user(), ["--vault", str(tmp_path / "other"), "--vault", str(docs)])
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


# --- the shell never turns a block into a pass -------------------------------------------------


def test_a_serve_vault_option_with_a_dedicated_memory_only_in_the_shell_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    monkeypatch.setenv(_ENV_MEMORY_ROOT, str(tmp_path / "memory"))
    _serve(_cursor_user(), ["--vault", str(docs)])

    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


def test_a_serve_vault_option_is_not_rescued_by_a_foreign_shell_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    monkeypatch.setenv(_ENV_VAULT_ROOT, str(tmp_path / "other"))
    _serve(
        _cursor_user(),
        ["--vault", str(docs)],
        {_ENV_MEMORY_ROOT: str(docs / _MEMORY_FOLDER)},
    )

    # Without the shell the entry memory applies and lies inside the source.
    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


@pytest.mark.parametrize("shell", ["memory", "other_vault"])
def test_a_bare_project_entry_blocks_whatever_the_shell_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    docs = _single_vault(tmp_path / "docs")
    if shell == "memory":
        monkeypatch.setenv(_ENV_MEMORY_ROOT, str(tmp_path / "memory"))
    else:
        monkeypatch.setenv(_ENV_VAULT_ROOT, str(tmp_path / "other"))
    _write_entry(docs / ".cursor" / "mcp.json", {})

    assert _uses(docs) == [("Cursor", _SCOPE_PROJECT, SOURCE_USE_SOURCE)]


def test_a_bare_user_entry_is_undetermined_whatever_the_shell_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    monkeypatch.setenv(_ENV_VAULT_ROOT, str(tmp_path / "other"))
    monkeypatch.setenv(_ENV_MEMORY_ROOT, str(tmp_path / "memory"))
    _write_entry(_cursor_user(), {})

    assert _uses(docs) == [("Cursor", _SCOPE_USER, SOURCE_USE_UNDETERMINED)]


@pytest.mark.parametrize(
    "entry",
    [
        {"command": "datacron-mcp", "args": ["--vault", "OTHER"]},
        {"command": "docker", "args": ["run", "-v", "OTHER:/vault", "datacron-image-x"]},
        {"command": "docker", "args": ["run", "-v", "OTHER:/vault", "-e", "DATACRON_X=1", "img"]},
    ],
)
def test_vault_options_outside_a_serve_command_are_ignored(
    tmp_path: Path, entry: dict[str, Any]
) -> None:
    docs = _single_vault(tmp_path / "docs")
    other = str(tmp_path / "other")
    entry = {**entry, "args": [arg.replace("OTHER", other) for arg in entry["args"]]}
    _write_server(_cursor_user(), "datacron", {**entry, "env": {_ENV_VAULT_ROOT: str(docs)}})

    assert [item[2] for item in _uses(docs)] == [SOURCE_USE_SOURCE]


def test_a_launcher_verbose_flag_does_not_hide_a_dual_entry(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_server(
        _cursor_user(),
        "datacron",
        {
            "command": "uvx",
            "args": ["-v", "datacron-mcp"],
            "env": {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(tmp_path / "memory")},
        },
    )

    assert _uses(docs) == []


def test_a_fully_specified_dual_entry_does_not_block_whatever_the_shell_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    monkeypatch.setenv(_ENV_VAULT_ROOT, str(docs))
    monkeypatch.setenv(_ENV_MEMORY_ROOT, str(docs / _MEMORY_FOLDER))
    _dual_entry(_cursor_user(), docs, tmp_path / "memory")
    _dual_entry(docs / ".cursor" / "mcp.json", docs, tmp_path / "memory")

    assert _uses(docs) == []
