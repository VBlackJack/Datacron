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
"""Setup and migration must not lose notes, hide memory or drop client settings."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import pytest
from typer.testing import CliRunner

from datacron import migration as migration_mod
from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.cli import app as cli_app
from datacron.doctor import run_doctor_async
from datacron.installers import mcp_clients
from datacron.installers.claude_desktop import MCPServerInvocation
from datacron.installers.foreign_files import (
    BACKUP_SUFFIX,
    DATED_BACKUPS_KEPT,
    replace_foreign_file,
)
from datacron.installers.mcp_clients import ClientTarget, MCPClientError
from datacron.migration import migrate_vault_to_dual
from datacron.setup_wizard import SetupPlan, SetupResult, run_setup

_ENV_VAULT_ROOT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
_ENV_TOOL_PROFILE: Final[str] = "DATACRON_TOOL_PROFILE"
_ENV_MOUNTS: Final[str] = "DATACRON_EXTRA_READ_VAULTS"
_MEMORY: Final[str] = "_memory"


@pytest.fixture(autouse=True)
def _deterministic_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    """No client is detected through a binary on PATH; only marker folders count."""
    monkeypatch.setattr("datacron.installers.mcp_clients.shutil.which", lambda _name: None)
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )


def _vault(root: Path, *notes: str) -> Path:
    initialize_vault(root)
    for name in notes:
        note = root / _MEMORY / name
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(f"# {name}\n", encoding="utf-8")
    return root.resolve()


def _cursor() -> Path:
    return Path.home() / ".cursor" / "mcp.json"


def _gemini() -> Path:
    return Path.home() / ".gemini" / "settings.json"


def _claude_code() -> Path:
    return Path.home() / ".claude.json"


def _write_entry(path: Path, env: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = {"mcpServers": {"datacron": {"command": "datacron-mcp", "args": [], "env": env}}}
    path.write_text(json.dumps(content), encoding="utf-8")


def _env_of(path: Path) -> dict[str, str]:
    env: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["datacron"][
        "env"
    ]
    return env


def _setup(vault: Path, **options: Any) -> SetupResult:
    options.setdefault("build_index", False)
    options.setdefault("install_scope", "user")
    return asyncio.run(run_setup(SetupPlan(vault_path=vault, **options)))


# --- migration cleanup -----------------------------------------------------------------


def _edit_during_migration(monkeypatch: pytest.MonkeyPatch, change: Callable[[], object]) -> None:
    """Run ``change`` after the copy and verification, as an editor or a sync tool would."""
    original = migration_mod._record_destination_hashes

    def _record(*args: Any) -> None:
        original(*args)
        change()

    monkeypatch.setattr(migration_mod, "_record_destination_hashes", _record)


@pytest.mark.parametrize("name", ["fact.md", "new.md"])
def test_cleanup_keeps_the_source_when_a_note_changes_during_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    note = docs / _MEMORY / name
    _edit_during_migration(
        monkeypatch, lambda: note.write_text("edited meanwhile\n", encoding="utf-8")
    )

    result = asyncio.run(migrate_vault_to_dual(docs, tmp_path / "mem", keep_source=False))

    assert not result.source_cleaned
    assert note.read_text(encoding="utf-8") == "edited meanwhile\n"
    assert (docs / ".datacron" / "VAULT.yaml").is_file()
    assert any(f"{_MEMORY}/{name}" in warning for warning in result.warnings)
    assert not list((docs / ".datacron").glob("migration-tombstone-*"))


def test_cleanup_keeps_the_quarantine_when_the_folder_was_recreated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    _edit_during_migration(
        monkeypatch,
        lambda: (docs / _MEMORY / "fact.md").write_text("edited\n", encoding="utf-8"),
    )
    original = migration_mod._changed_since_copy

    def _recreate(*args: Any, **kwargs: Any) -> list[str]:
        (docs / _MEMORY).mkdir()
        (docs / _MEMORY / "later.md").write_text("later\n", encoding="utf-8")
        return original(*args, **kwargs)

    monkeypatch.setattr(migration_mod, "_changed_since_copy", _recreate)

    result = asyncio.run(migrate_vault_to_dual(docs, tmp_path / "mem", keep_source=False))

    tombstone = next((docs / ".datacron").glob("migration-tombstone-*"))
    assert (tombstone / _MEMORY / "fact.md").read_text(encoding="utf-8") == "edited\n"
    assert (docs / _MEMORY / "later.md").read_text(encoding="utf-8") == "later\n"
    assert not result.source_cleaned
    assert any(str(tombstone) in warning for warning in result.warnings)


def test_cleanup_only_keeps_the_source_when_a_note_changes_before_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    original = migration_mod._quarantine_source

    def _edit_then_move(*args: Any, **kwargs: Any) -> Any:
        (docs / _MEMORY / "fact.md").write_text("edited\n", encoding="utf-8")
        return original(*args, **kwargs)

    monkeypatch.setattr(migration_mod, "_quarantine_source", _edit_then_move)

    result = asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert not result.source_cleaned
    assert (docs / _MEMORY / "fact.md").read_text(encoding="utf-8") == "edited\n"


def test_cli_exits_1_when_the_requested_cleanup_leaves_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    monkeypatch.setattr(migration_mod, "_delete_tree", lambda _root: ["locked.bin"])

    result = CliRunner().invoke(
        cli_app,
        [
            "migrate-memory",
            "--vault",
            str(docs),
            "--memory-vault",
            str(tmp_path / "mem"),
            "--client",
            "none",
            "--cleanup-source",
        ],
    )

    assert result.exit_code == 1, result.output


@pytest.mark.parametrize("change", ["renamed", "deleted"])
def test_a_migration_can_be_rerun_after_a_source_note_moved(tmp_path: Path, change: str) -> None:
    docs = _vault(tmp_path / "docs")
    note = docs / _MEMORY / "fact.md"
    note.parent.mkdir(exist_ok=True)
    note.write_text("---\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n---\n# Fact\n", encoding="utf-8")
    kept = docs / _MEMORY / "kept.md"
    kept.write_text("# Kept\n", encoding="utf-8")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    (memory / _MEMORY / "kept.md").write_text("edited in the memory vault\n", encoding="utf-8")
    kept.unlink()
    if change == "renamed":
        note.rename(docs / _MEMORY / "renamed.md")
    else:
        note.unlink()

    result = asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))

    assert not (memory / _MEMORY / "fact.md").exists()
    assert (memory / _MEMORY / "kept.md").read_text(encoding="utf-8").startswith("edited")
    assert any(f"{_MEMORY}/fact.md" in warning for warning in result.warnings)


def test_a_recreated_source_folder_never_removes_memory_vault_notes(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=False))
    (docs / _MEMORY).mkdir()

    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))

    assert (memory / _MEMORY / "fact.md").is_file()


# --- layout the server refuses ----------------------------------------------------------


@pytest.mark.parametrize("inside", ["memory_in_vault", "vault_in_memory"])
def test_setup_refuses_nested_roots_before_creating_anything(tmp_path: Path, inside: str) -> None:
    _cursor().parent.mkdir(parents=True)
    outer = tmp_path / "outer"
    vault, memory = (
        (outer, outer / "Mem") if inside == "memory_in_vault" else (outer / "docs", outer)
    )

    with pytest.raises(ValueError, match="separate folders"):
        _setup(vault, memory_vault_path=memory)

    assert not outer.exists()
    assert not _cursor().exists()


def test_a_kept_mount_overlapping_the_new_memory_vault_is_not_written(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs")
    shared = tmp_path / "shared"
    _write_entry(
        _cursor(),
        {_ENV_VAULT_ROOT: str(docs), _ENV_MOUNTS: json.dumps({"ref": str(shared)})},
    )
    _gemini().parent.mkdir(parents=True)
    before = _cursor().read_bytes()

    result = _setup(docs, memory_vault_path=shared / "mem")

    outcomes = {outcome.client_id: outcome for outcome in result.client_installs}
    assert not outcomes["cursor"].installed
    assert "'ref'" in outcomes["cursor"].detail
    assert outcomes["gemini-cli"].installed
    assert _cursor().read_bytes() == before


# --- hidden and split memory -------------------------------------------------------------


def test_switching_to_dual_vault_warns_about_notes_left_behind(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")

    result = _setup(docs, memory_vault_path=tmp_path / "mem", client="none")

    assert any("migrate-memory" in warning for warning in result.warnings)


def test_returning_to_single_vault_warns_about_notes_left_behind(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs")
    memory = _vault(tmp_path / "mem", "fact.md")
    _write_entry(_cursor(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(memory)})

    result = _setup(docs, single_vault=True)

    assert any("migrate-memory" in w and str(memory) in w for w in result.warnings)


def test_a_client_added_to_a_dual_install_takes_the_memory_vault(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs")
    memory = _vault(tmp_path / "mem")
    _write_entry(_cursor(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(memory)})
    _gemini().parent.mkdir(parents=True)

    result = _setup(docs, client="gemini-cli")

    assert _env_of(_gemini())[_ENV_MEMORY_ROOT] == str(memory)
    assert any(str(memory) in warning for warning in result.warnings)


def test_clients_on_different_memory_vaults_each_keep_their_own(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs")
    first = _vault(tmp_path / "m1")
    second = _vault(tmp_path / "m2")
    for path, memory in ((_cursor(), first), (_gemini(), second)):
        _write_entry(
            path,
            {
                _ENV_VAULT_ROOT: str(docs),
                _ENV_MEMORY_ROOT: str(memory),
                _ENV_WRITE_PATHS: str(memory / _MEMORY),
            },
        )
    _claude_code().write_text("{}", encoding="utf-8")

    result = _setup(docs)

    assert _env_of(_cursor())[_ENV_MEMORY_ROOT] == str(first)
    assert _env_of(_gemini())[_ENV_MEMORY_ROOT] == str(second)
    assert _env_of(_gemini())[_ENV_WRITE_PATHS] == str(second / _MEMORY)
    assert "datacron" not in _claude_code().read_text(encoding="utf-8")
    assert result.memory_vault_path is None
    assert any("Claude Code" in warning for warning in result.warnings)


# --- snippet --------------------------------------------------------------------------


@pytest.mark.parametrize(("client", "config"), [("claude-code", _claude_code), ("cursor", _cursor)])
def test_the_snippet_keeps_what_the_held_entry_allows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    client: str,
    config: Callable[[], Path],
) -> None:
    docs = _vault(tmp_path / "docs")
    _write_entry(
        config(),
        {
            _ENV_VAULT_ROOT: str(docs),
            _ENV_WRITE_PATHS: str(docs / _MEMORY),
            _ENV_TOOL_PROFILE: "essential",
        },
    )
    if client == "cursor":
        # The snippet is Cursor's fallback when its file cannot be written.
        def _refuse(*_args: Any, **_kwargs: Any) -> None:
            raise MCPClientError("locked")

        monkeypatch.setattr(mcp_clients, "replace_foreign_file", _refuse)

    result = _setup(docs, client=client)

    assert result.stdio_config is not None
    env = json.loads(result.stdio_config)["mcpServers"]["datacron"]["env"]
    assert env[_ENV_WRITE_PATHS] == str(docs / _MEMORY)
    assert env[_ENV_TOOL_PROFILE] == "essential"
    if client == "claude-code":
        assert result.write_paths == [docs / _MEMORY]


# --- unreadable client file ---------------------------------------------------------------


def test_one_unreadable_client_file_does_not_blind_doctor(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs")
    memory = _vault(tmp_path / "mem")
    _write_entry(_cursor(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(memory)})
    _gemini().parent.mkdir(parents=True)
    _gemini().write_text("{not json", encoding="utf-8")

    entries = setup_wizard.registered_client_entries(docs)
    report = asyncio.run(run_doctor_async(docs))

    assert entries is not None
    assert [entry.client_id for entry in entries] == ["cursor"]
    rows = {check.name: check for check in report.checks}
    assert rows["client_configs"].status == "warn"
    assert str(_gemini()) in rows["client_configs"].summary
    assert entries[0].memory_root == memory


# --- backups and writers -------------------------------------------------------------------


def _dated(config: Path) -> list[Path]:
    return sorted(config.parent.glob(f"{config.name}{BACKUP_SUFFIX}.*"))


def test_the_first_backup_survives_later_changes_and_dated_ones_are_bounded(
    tmp_path: Path,
) -> None:
    config = tmp_path / "mcp.json"
    config.write_bytes(b"original")
    for index in range(DATED_BACKUPS_KEPT + 3):
        replace_foreign_file(config, f"v{index}".encode(), error=MCPClientError)

    first = config.with_name(config.name + BACKUP_SUFFIX)
    assert first.read_bytes() == b"original"
    assert len(_dated(config)) == DATED_BACKUPS_KEPT
    assert _dated(config)[-1].read_bytes() == f"v{DATED_BACKUPS_KEPT + 1}".encode()


def test_the_backup_of_a_read_only_file_is_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "mcp.json"
    config.write_bytes(b"original")
    os.chmod(config, stat.S_IREAD)
    # Only the backup is under test: replacing a read-only file fails on Windows.
    monkeypatch.setattr(
        "datacron.installers.foreign_files.atomic_durable_write", lambda *_args: None
    )
    try:
        replace_foreign_file(config, b"new", error=MCPClientError)

        backup = config.with_name(config.name + BACKUP_SUFFIX)
        assert backup.stat().st_mode & stat.S_IWRITE
        assert not config.stat().st_mode & stat.S_IWRITE
    finally:
        os.chmod(config, stat.S_IREAD | stat.S_IWRITE)


def test_a_lone_surrogate_in_a_client_file_does_not_stop_the_write(tmp_path: Path) -> None:
    config = tmp_path / "mcp.json"
    config.write_text('{"note": "\\ud800"}', encoding="utf-8")
    target = ClientTarget("cursor", "Cursor", "user", config, "json-mcpservers")

    installed = mcp_clients.install_targets([target], command="x", args=[], env={})
    removed = mcp_clients.unregister_targets([target])

    assert installed[0].installed, installed[0].detail
    assert removed[0].changed, removed[0].detail
    assert json.loads(config.read_text(encoding="ascii"))["note"] == "\ud800"


@pytest.mark.parametrize("command", ["unregister", "mcp", "protocol"])
def test_refusals_of_the_writers_use_the_cli_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setenv("DATACRON_LANG", "fr")
    home = Path.home()
    config = {
        "unregister": _cursor(),
        "mcp": tmp_path / "desktop.json",
        "protocol": home / ".claude" / "CLAUDE.md",
    }[command]
    if command == "protocol":
        config.parent.mkdir(parents=True)
        config.write_text("# mine\n", encoding="utf-8")
    else:
        _write_entry(config, {})
    # A linked backup is refused by the shared writer; faked so no privilege is needed.
    monkeypatch.setattr(
        "datacron.installers.foreign_files._link_target",
        lambda path: "elsewhere" if path.name.endswith(BACKUP_SUFFIX) else None,
    )
    arguments = {
        "unregister": ["unregister", "--client", "cursor", "--scope", "user", "--yes"],
        "mcp": [
            "mcp",
            "install",
            "--client",
            "claude-desktop",
            "--vault",
            str(tmp_path),
            "--config-path",
            str(config),
        ],
        "protocol": ["protocol", "install", "--client", "claude-code"],
    }[command]

    result = CliRunner().invoke(cli_app, arguments)

    output = " ".join(result.output.split())
    assert result.exit_code == 1, output
    assert "n'écrira pas de sauvegarde" in output
