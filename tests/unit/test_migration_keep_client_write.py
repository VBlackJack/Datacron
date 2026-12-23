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
"""A migration without a write option keeps each client entry's own write settings."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Final

import pytest
from typer.testing import CliRunner

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.cli import app as cli_app
from datacron.companion.api import run_companion_migration
from datacron.config_contract import write_companion_profile_cas
from datacron.core import policy as policy_mod
from datacron.i18n import t
from datacron.installers.claude_desktop import MCPServerInvocation
from datacron.migration import migrate_vault_to_dual
from datacron.setup_wizard import (
    SetupPlan,
    _enforce_read_only_setup,
    _relocated_write_paths,
    _validate_plan,
    default_write_paths,
)

_ENV_VAULT_ROOT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
_ENV_READ_ONLY: Final[str] = "DATACRON_READ_ONLY"
_SERVER_KEY: Final[str] = "datacron"
_MEMORY_FOLDER: Final[str] = "_memory"
_RUNBOOKS_FOLDER: Final[str] = "_runbooks"
_DRAFTS_FOLDER: Final[str] = "_drafts"
_SCOPE_USER: Final[str] = "user"
_SCOPE_BOTH: Final[str] = "both"
_SURFACES: Final[tuple[str, ...]] = ("cli", "companion")
_CLIENT_ALL: Final[str] = "all"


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


def _windsurf_user() -> Path:
    return Path.home() / ".codeium" / "windsurf" / "mcp_config.json"


def _write_entry(path: Path, vault: Path, env: dict[str, str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = {
        "mcpServers": {
            _SERVER_KEY: {
                "command": "datacron-mcp",
                "args": [],
                "env": {_ENV_VAULT_ROOT: str(vault), **(env or {})},
            }
        }
    }
    path.write_text(json.dumps(content), encoding="utf-8")


def _entry_env(path: Path) -> dict[str, str]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    env: dict[str, str] = loaded["mcpServers"][_SERVER_KEY]["env"]
    return env


def _write_paths(path: Path) -> list[str]:
    value = _entry_env(path).get(_ENV_WRITE_PATHS, "")
    return [part for part in value.split(os.pathsep) if part]


def _joined(*paths: Path | str) -> str:
    return os.pathsep.join(str(path) for path in paths)


def _migrate_cli(docs: Path, memory: Path, *extra: str) -> Any:
    return CliRunner().invoke(
        cli_app,
        ["migrate-memory", "--vault", str(docs), "--memory-vault", str(memory), *extra],
    )


def _migrate(
    surface: str,
    tmp_path: Path,
    docs: Path,
    memory: Path,
    *,
    scope: str = _SCOPE_USER,
) -> None:
    """Run the migration through the command line or the Companion, with no write option."""
    if surface == "cli":
        result = _migrate_cli(docs, memory, "--client", _CLIENT_ALL, "--scope", scope)
        assert result.exit_code == 0, result.output
        return
    out = asyncio.run(
        run_companion_migration(
            {
                "vault_path": str(docs),
                "memory_vault_path": str(memory),
                "client": _CLIENT_ALL,
                "install_scope": scope,
                "keep_source": True,
            },
            profile_path=_profile(tmp_path, docs),
        )
    )
    assert out["migration"]["client_errors"] == []


# --- 1-3. command line, several clients --------------------------------------------------


def test_cli_first_client_writable_second_client_gets_no_write_paths(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: str(docs / _MEMORY_FOLDER)})
    _write_entry(_gemini_user(), docs)

    _migrate("cli", tmp_path, docs, tmp_path / "memory")

    assert _write_paths(_cursor_user()) == [str(tmp_path / "memory" / _MEMORY_FOLDER)]
    assert _write_paths(_gemini_user()) == []
    assert _ENV_READ_ONLY not in _entry_env(_gemini_user())


def test_cli_second_client_writable_keeps_its_write_access(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_cursor_user(), docs)
    _write_entry(_gemini_user(), docs, {_ENV_WRITE_PATHS: str(docs / _DRAFTS_FOLDER)})

    _migrate("cli", tmp_path, docs, tmp_path / "memory")

    assert _write_paths(_cursor_user()) == []
    assert _write_paths(_gemini_user()) == [str(docs / _DRAFTS_FOLDER)]


def test_cli_clients_without_an_entry_or_bound_elsewhere_get_no_write_paths(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    other = tmp_path / "other"
    other.mkdir()
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: str(docs / _MEMORY_FOLDER)})
    _gemini_user().parent.mkdir(parents=True)
    _write_entry(_windsurf_user(), other, {_ENV_WRITE_PATHS: str(other / _MEMORY_FOLDER)})

    _migrate("cli", tmp_path, docs, tmp_path / "memory")

    assert _write_paths(_cursor_user()) != []
    assert _write_paths(_gemini_user()) == []
    assert _write_paths(_windsurf_user()) == []


# --- 4. both scopes ----------------------------------------------------------------------


@pytest.mark.parametrize("surface", _SURFACES)
@pytest.mark.parametrize("user_writable", [True, False])
def test_each_scope_of_a_client_keeps_its_own_write_setting(
    tmp_path: Path, surface: str, user_writable: bool
) -> None:
    docs = _single_vault(tmp_path / "docs")
    project_config = docs / ".cursor" / "mcp.json"
    writable = {_ENV_WRITE_PATHS: str(docs / _DRAFTS_FOLDER)}
    _write_entry(_cursor_user(), docs, writable if user_writable else None)
    _write_entry(project_config, docs, None if user_writable else writable)

    _migrate(surface, tmp_path, docs, tmp_path / "memory", scope=_SCOPE_BOTH)

    writer, other = (
        (_cursor_user(), project_config) if user_writable else (project_config, _cursor_user())
    )
    assert _write_paths(writer) == [str(docs / _DRAFTS_FOLDER)]
    assert _write_paths(other) == []


# --- 5. unreadable configuration ---------------------------------------------------------


def test_cli_leaves_a_malformed_config_untouched_reports_it_and_keeps_the_source(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: str(docs / _MEMORY_FOLDER)})
    broken = _gemini_user()
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b'{"mcpServers": {not json')

    result = _migrate_cli(docs, tmp_path / "memory", "--cleanup-source")

    assert result.exit_code == 1, result.output
    assert broken.read_bytes() == b'{"mcpServers": {not json'
    assert "[FAILED] Gemini CLI" in result.output
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()
    assert _write_paths(_cursor_user()) == [str(tmp_path / "memory" / _MEMORY_FOLDER)]


# --- 6. confined and custom folders ------------------------------------------------------


@pytest.mark.parametrize("surface", _SURFACES)
def test_an_entry_confined_to_drafts_and_a_custom_folder_keeps_exactly_those(
    tmp_path: Path, surface: str
) -> None:
    docs = _single_vault(tmp_path / "docs")
    custom = tmp_path / "custom-notes"
    held = [str(docs / _DRAFTS_FOLDER), str(custom)]
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: _joined(*held)})

    _migrate(surface, tmp_path, docs, tmp_path / "memory")

    assert _write_paths(_cursor_user()) == held


# --- 7. companion, read-only user entry, writable project entry --------------------------


def test_companion_read_only_user_entry_and_writable_project_entry_do_not_mix(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    project_config = docs / ".cursor" / "mcp.json"
    _write_entry(_cursor_user(), docs, {_ENV_READ_ONLY: "true"})
    _write_entry(project_config, docs, {_ENV_WRITE_PATHS: str(docs / _DRAFTS_FOLDER)})

    _migrate("companion", tmp_path, docs, tmp_path / "memory", scope=_SCOPE_BOTH)

    assert _entry_env(_cursor_user())[_ENV_READ_ONLY] == "true"
    assert _write_paths(_cursor_user()) == []
    assert _ENV_READ_ONLY not in _entry_env(project_config)
    assert _write_paths(project_config) == [str(docs / _DRAFTS_FOLDER)]


# --- 8. guards ---------------------------------------------------------------------------


@pytest.mark.parametrize("surface", _SURFACES)
def test_the_moved_memory_folder_is_rewritten_also_after_a_rerun(
    tmp_path: Path, surface: str
) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    held = _joined(docs / _MEMORY_FOLDER, docs / _DRAFTS_FOLDER)
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: held})
    expected = [str(memory / _MEMORY_FOLDER), str(docs / _DRAFTS_FOLDER)]

    _migrate(surface, tmp_path, docs, memory)
    first = _write_paths(_cursor_user())
    (tmp_path / "companion.json").unlink(missing_ok=True)
    _migrate(surface, tmp_path, docs, memory)

    assert first == expected
    assert _write_paths(_cursor_user()) == expected
    assert not any(Path(path).is_relative_to(docs / _MEMORY_FOLDER) for path in first)


def test_cli_enable_write_gives_every_target_the_default_folders(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: str(docs / _DRAFTS_FOLDER)})
    _write_entry(_gemini_user(), docs)

    result = _migrate_cli(docs, memory, "--client", _CLIENT_ALL, "--enable-write")

    assert result.exit_code == 0, result.output
    defaults = [str(path) for path in default_write_paths(docs, memory.resolve())]
    assert _write_paths(_cursor_user()) == defaults
    assert _write_paths(_gemini_user()) == defaults


def test_cli_no_write_removes_the_write_paths_everywhere(tmp_path: Path) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: str(docs / _DRAFTS_FOLDER)})
    _write_entry(_gemini_user(), docs, {_ENV_WRITE_PATHS: str(docs / _MEMORY_FOLDER)})

    result = _migrate_cli(docs, tmp_path / "memory", "--client", _CLIENT_ALL, "--no-write")

    assert result.exit_code == 0, result.output
    assert _write_paths(_cursor_user()) == []
    assert _write_paths(_gemini_user()) == []


def test_allowed_write_roots_drop_a_kept_custom_path_with_a_warning(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    policy_file = policy_mod.default_system_policy_path()
    policy_file.parent.mkdir(parents=True, exist_ok=True)
    policy_file.write_text(
        f"policy_version: 1\nallowed_write_roots: ['{work.resolve()}']\n", encoding="utf-8"
    )
    docs = _single_vault(work / "docs")
    outside = tmp_path / "outside" / "notes"
    _write_entry(
        _cursor_user(),
        docs,
        {_ENV_WRITE_PATHS: _joined(docs / _DRAFTS_FOLDER, outside)},
    )

    result = asyncio.run(
        migrate_vault_to_dual(
            docs,
            work / "memory",
            client=_CLIENT_ALL,
            install_scope=_SCOPE_USER,
            keep_source=True,
            keep_client_write=True,
        )
    )

    assert _write_paths(_cursor_user()) == [str(docs / _DRAFTS_FOLDER)]
    assert (
        t("cli.setup.write_path_outside_allowed_roots", locale="en", path=str(outside))
        in result.warnings
    )


def test_relocation_moves_the_memory_folders_and_keeps_everything_else(tmp_path: Path) -> None:
    vault = (tmp_path / "docs").resolve()
    memory = (tmp_path / "memory").resolve()
    relocated = _relocated_write_paths(
        [
            str(vault / _MEMORY_FOLDER),
            str(vault / _RUNBOOKS_FOLDER / "team"),
            str(vault / _DRAFTS_FOLDER),
            "notes/_memory",
            "_memory",
        ],
        vault,
        memory,
    )

    assert relocated == [
        str(memory / _MEMORY_FOLDER),
        str(memory / _RUNBOOKS_FOLDER / "team"),
        str(vault / _DRAFTS_FOLDER),
        "notes/_memory",
        "_memory",
    ]


@pytest.mark.parametrize("which", ["vault", "parent"])
def test_relocation_keeps_a_path_that_contains_the_vault_and_adds_the_moved_folders(
    tmp_path: Path, which: str
) -> None:
    vault = (tmp_path / "docs").resolve()
    memory = (tmp_path / "memory").resolve()
    holder = vault if which == "vault" else tmp_path.resolve()

    relocated = _relocated_write_paths([str(holder)], vault, memory)

    assert relocated == [
        str(holder),
        str(memory / _MEMORY_FOLDER),
        str(memory / _RUNBOOKS_FOLDER),
    ]
    assert _relocated_write_paths(relocated, vault, memory) == relocated


def test_relocation_is_idempotent_and_deduplicates_in_order(tmp_path: Path) -> None:
    vault = (tmp_path / "docs").resolve()
    memory = (tmp_path / "memory").resolve()
    once = _relocated_write_paths(
        [str(vault / _MEMORY_FOLDER), str(memory / _MEMORY_FOLDER), str(vault / _DRAFTS_FOLDER)],
        vault,
        memory,
    )

    assert once == [str(memory / _MEMORY_FOLDER), str(vault / _DRAFTS_FOLDER)]
    assert _relocated_write_paths(once, vault, memory) == once


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths are case-insensitive")
def test_relocation_ignores_case_on_windows(tmp_path: Path) -> None:
    vault = (tmp_path / "docs").resolve()
    memory = (tmp_path / "memory").resolve()

    relocated = _relocated_write_paths([str(vault).upper() + "\\_MEMORY\\Sub"], vault, memory)

    assert relocated == [str(memory / _MEMORY_FOLDER / "Sub")]


def test_keep_client_write_needs_the_detected_client_mode(tmp_path: Path) -> None:
    plan = SetupPlan(vault_path=tmp_path, keep_client_write=True)

    with pytest.raises(ValueError, match="claude_clients_as_detected") as caught:
        _validate_plan(plan)

    assert str(caught.value) == t("cli.setup.keep_client_write_requires_detected", locale="en")
    _validate_plan(
        SetupPlan(vault_path=tmp_path, keep_client_write=True, claude_clients_as_detected=True)
    )


def test_a_read_only_policy_drops_keep_client_write(tmp_path: Path) -> None:
    plan = SetupPlan(vault_path=tmp_path, keep_client_write=True, claude_clients_as_detected=True)

    enforced = _enforce_read_only_setup(plan, read_only_enforced=True)

    assert enforced.keep_client_write is False
    assert enforced.read_only is True
    assert enforced.enable_write is False


# --- 9. Dual-Vault entries, blank allowlists, failures ------------------------------------

_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_BOOM_MARKER: Final[str] = "boom-marker-path"


@pytest.mark.parametrize("other_memory", [False, True])
@pytest.mark.parametrize("held_name", ["", _MEMORY_FOLDER])
def test_a_dual_vault_entry_keeps_its_write_folders_as_they_are(
    tmp_path: Path, held_name: str, other_memory: bool
) -> None:
    """Folders are kept and never extended; the masked memory folder moves to the memory vault."""
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    entry_memory = tmp_path / ("elsewhere-memory" if other_memory else "memory")
    held = str(docs / held_name) if held_name else str(docs)
    _write_entry(
        _cursor_user(), docs, {_ENV_MEMORY_ROOT: str(entry_memory), _ENV_WRITE_PATHS: held}
    )

    _migrate("cli", tmp_path, docs, memory)
    _migrate("cli", tmp_path, docs, memory)

    expected = str(memory / _MEMORY_FOLDER) if held_name == _MEMORY_FOLDER else held
    assert _write_paths(_cursor_user()) == [expected]


def test_a_blank_allowlist_stays_blank_and_an_entry_without_the_key_gets_none(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    other = tmp_path / "other"
    other.mkdir()
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: ""})
    _write_entry(_gemini_user(), docs)
    _write_entry(_windsurf_user(), other, {_ENV_WRITE_PATHS: str(other / _MEMORY_FOLDER)})

    _migrate("cli", tmp_path, docs, tmp_path / "memory")

    assert _entry_env(_cursor_user())[_ENV_WRITE_PATHS] == ""
    assert _ENV_WRITE_PATHS not in _entry_env(_gemini_user())
    assert _entry_env(_windsurf_user())[_ENV_WRITE_PATHS] == ""


def test_a_policy_that_drops_every_path_leaves_a_blank_allowlist(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    policy_file = policy_mod.default_system_policy_path()
    policy_file.parent.mkdir(parents=True, exist_ok=True)
    policy_file.write_text(
        f"policy_version: 1\nallowed_write_roots: ['{work.resolve()}']\n", encoding="utf-8"
    )
    docs = _single_vault(work / "docs")
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: str(tmp_path / "outside" / "notes")})

    asyncio.run(
        migrate_vault_to_dual(
            docs,
            work / "memory",
            client=_CLIENT_ALL,
            install_scope=_SCOPE_USER,
            keep_source=True,
            keep_client_write=True,
        )
    )

    assert _entry_env(_cursor_user())[_ENV_WRITE_PATHS] == ""


def test_cli_an_unexpected_error_on_one_client_is_a_failed_row_and_the_others_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _single_vault(tmp_path / "docs")
    memory = tmp_path / "memory"
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: str(docs / _MEMORY_FOLDER)})
    _write_entry(_gemini_user(), docs, {_ENV_WRITE_PATHS: _BOOM_MARKER})
    gemini_bytes = _gemini_user().read_bytes()
    real = setup_wizard._relocated_write_paths

    def _explode(paths: Any, vault_root: Path, memory_root: Path) -> list[str]:
        if _BOOM_MARKER in paths:
            raise RuntimeError("unexpected failure")
        return real(paths, vault_root, memory_root)

    monkeypatch.setattr(setup_wizard, "_relocated_write_paths", _explode)

    result = _migrate_cli(docs, memory, "--cleanup-source")

    assert result.exit_code == 1, result.output
    assert "[FAILED] Gemini CLI" in result.output
    assert "[done] Cursor" in result.output
    assert _gemini_user().read_bytes() == gemini_bytes
    assert _write_paths(_cursor_user()) == [str(memory / _MEMORY_FOLDER)]
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()


def test_companion_an_unreadable_config_is_a_failed_row_and_keeps_the_source(
    tmp_path: Path,
) -> None:
    docs = _single_vault(tmp_path / "docs")
    _write_entry(_cursor_user(), docs, {_ENV_WRITE_PATHS: str(docs / _MEMORY_FOLDER)})
    broken = _gemini_user()
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b'{"mcpServers": {not json')

    out = asyncio.run(
        run_companion_migration(
            {
                "vault_path": str(docs),
                "memory_vault_path": str(tmp_path / "memory"),
                "client": _CLIENT_ALL,
                "install_scope": _SCOPE_USER,
                "keep_source": False,
                "confirm_cleanup": True,
            },
            profile_path=_profile(tmp_path, docs),
        )
    )

    migration = out["migration"]
    failed = [row for row in migration["client_installs"] if not row["installed"]]
    assert [row["client_id"] for row in failed] == ["gemini-cli"]
    assert migration["source_cleaned"] is False
    assert broken.read_bytes() == b'{"mcpServers": {not json'
    assert (docs / _MEMORY_FOLDER / "fact.md").exists()
