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
from datacron.core.durability import atomic_durable_write
from datacron.core.policy import EnterprisePolicy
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
    (docs / _MEMORY / "other.md").write_text("# Other\n", encoding="utf-8")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    original = (memory / _MEMORY / "fact.md").read_bytes()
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
    (backup,) = (memory / ".datacron" / "backups").glob("vanished-*/_memory/fact.md")
    assert backup.read_bytes() == original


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
    other = _vault(tmp_path / "other")
    other_memory = _vault(tmp_path / "other-mem")
    _write_entry(
        _claude_code(),
        {_ENV_VAULT_ROOT: str(other), _ENV_MEMORY_ROOT: str(other_memory)},
    )
    foreign = _claude_code().read_bytes()

    result = _setup(docs)

    assert _env_of(_cursor())[_ENV_MEMORY_ROOT] == str(first)
    assert _env_of(_gemini())[_ENV_MEMORY_ROOT] == str(second)
    assert _env_of(_gemini())[_ENV_WRITE_PATHS] == str(second / _MEMORY)
    assert _claude_code().read_bytes() == foreign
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


# --- never delete a note that is not proven copied -----------------------------------------


def _bytes_of(root: Path) -> dict[str, bytes]:
    return {
        note.relative_to(root).as_posix(): note.read_bytes() for note in sorted(root.rglob("*.md"))
    }


@pytest.mark.parametrize("cleanup_only", [True, False])
def test_notes_stranded_in_an_older_tombstone_are_never_swept(
    tmp_path: Path, cleanup_only: bool
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    tombstone = docs / ".datacron" / "migration-tombstone-older"
    stranded = tombstone / _MEMORY / "only-copy.md"
    stranded.parent.mkdir(parents=True)
    stranded.write_bytes(b"the only copy")
    before = (_bytes_of(docs), _bytes_of(memory))

    with pytest.raises(migration_mod.MigrationError) as refused:
        asyncio.run(
            migrate_vault_to_dual(docs, memory, keep_source=cleanup_only, cleanup_only=cleanup_only)
        )

    assert str(tombstone) in str(refused.value)
    assert (_bytes_of(docs), _bytes_of(memory)) == before


def test_an_older_tombstone_without_memory_files_is_swept(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    older = docs / ".datacron" / "migration-tombstone-older"
    mirrored = older / "history" / _MEMORY / "fact.md"
    mirrored.parent.mkdir(parents=True)
    mirrored.write_bytes(b"old revision")

    result = asyncio.run(migrate_vault_to_dual(docs, tmp_path / "mem", keep_source=False))

    assert result.source_cleaned
    assert not older.exists()


def test_an_empty_source_removes_nothing_from_the_memory_vault(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md", "other.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    before = _bytes_of(memory)
    for note in (docs / _MEMORY).iterdir():
        note.unlink()

    result = asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))

    assert _bytes_of(memory) == before
    assert any("no memory file" in warning for warning in result.warnings)


def test_cleanup_after_an_interrupted_copy_keeps_the_only_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    memory = tmp_path / "mem"
    before = _bytes_of(docs)
    write = atomic_durable_write

    def _killed(path: Path, payload: bytes) -> None:
        if path.name == "fact.md":
            raise KeyboardInterrupt
        write(path, payload)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(migration_mod, "atomic_durable_write", _killed)
        with pytest.raises(KeyboardInterrupt):
            asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))

    with pytest.raises(migration_mod.MigrationError):
        asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert _bytes_of(docs) == before
    assert not (memory / _MEMORY / "fact.md").exists()


@pytest.mark.parametrize("change", ["edit", "rename", "delete"])
def test_cleanup_still_runs_after_the_memory_vault_was_worked_in(
    tmp_path: Path, change: str
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md", "other.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    note = memory / _MEMORY / "fact.md"
    if change == "edit":
        note.write_bytes(b"edited")
    elif change == "rename":
        note.rename(note.with_name("renamed.md"))
    else:
        note.unlink()

    result = asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert result.source_cleaned


def test_an_unlistable_memory_folder_stops_the_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _vault(tmp_path / "docs", "sub/fact.md")
    before = _bytes_of(docs)
    scandir = os.scandir

    def _locked(path: Any = ".") -> Any:
        if Path(path) == docs / _MEMORY / "sub":
            raise PermissionError("locked")
        return scandir(path)

    with monkeypatch.context() as locked:
        locked.setattr(os, "scandir", _locked)
        with pytest.raises(PermissionError):
            asyncio.run(migrate_vault_to_dual(docs, tmp_path / "mem", keep_source=False))

    assert _bytes_of(docs) == before


def test_a_case_only_rename_keeps_the_file_just_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md", "other.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    content = (docs / _MEMORY / "fact.md").read_bytes()
    (docs / _MEMORY / "fact.md").rename(docs / _MEMORY / "Fact.md")
    lexists = os.path.lexists

    def _case_sensitive(path: Any) -> bool:
        target = Path(path)
        if target.parent == docs / _MEMORY:
            return target.name in os.listdir(target.parent)
        return lexists(path)

    monkeypatch.setattr(os.path, "lexists", _case_sensitive)

    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))

    assert (memory / _MEMORY / "Fact.md").read_bytes() == content


# --- layouts and leftovers -----------------------------------------------------------------


def test_single_and_dual_entries_each_keep_their_layout(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs")
    memory = _vault(tmp_path / "mem")
    _write_entry(_cursor(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(memory)})
    _write_entry(_gemini(), {_ENV_VAULT_ROOT: str(docs)})

    result = _setup(docs)

    assert _env_of(_cursor())[_ENV_MEMORY_ROOT] == str(memory)
    assert _ENV_MEMORY_ROOT not in _env_of(_gemini())
    assert any("Single-Vault" in warning for warning in result.warnings)
    assert not any("different memory vaults" in warning for warning in result.warnings)


def test_an_uninstalled_client_does_not_decide_the_memory_vault(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs")
    memory = _vault(tmp_path / "mem")
    stale = _vault(tmp_path / "stale")
    # Antigravity is detected by its own folder, not by the one holding its config.
    leftover = Path.home() / ".gemini" / "config" / "mcp_config.json"
    _write_entry(leftover, {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(stale)})
    _write_entry(_cursor(), {_ENV_VAULT_ROOT: str(docs), _ENV_MEMORY_ROOT: str(memory)})

    _setup(docs, client="gemini-cli")

    assert _env_of(_gemini())[_ENV_MEMORY_ROOT] == str(memory)


def test_the_snippet_filters_write_folders_where_they_move_to(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs")
    memory = _vault(tmp_path / "mem")
    _write_entry(
        _claude_code(),
        {_ENV_VAULT_ROOT: str(docs), _ENV_WRITE_PATHS: str(docs / _MEMORY)},
    )
    plan = SetupPlan(vault_path=docs, memory_vault_path=memory, install_scope="user")

    env = setup_wizard._snippet_env(
        plan,
        "claude-code",
        vault_root=docs,
        memory_root=memory,
        extra_env={_ENV_MEMORY_ROOT: str(memory)},
        removed_env=(),
        policy=EnterprisePolicy(allowed_write_roots=(memory,)),
        warnings=[],
    )

    assert env is not None
    assert env[_ENV_WRITE_PATHS] == str(memory / _MEMORY)


def _migrate_interrupted_on(
    docs: Path, memory: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _killed(path: Path, payload: bytes) -> None:
        if path.name == name:
            raise KeyboardInterrupt
        atomic_durable_write(path, payload)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(migration_mod, "atomic_durable_write", _killed)
        with pytest.raises(KeyboardInterrupt):
            asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))


@pytest.mark.parametrize("then", ["cleanup", "rerun_without_the_note", "resume"])
def test_an_interrupted_update_never_vouches_for_bytes_not_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md", "other.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    source = docs / _MEMORY / "fact.md"
    copy = memory / _MEMORY / "fact.md"
    first = copy.read_bytes()
    edited = source.read_bytes() + b"second version\n"
    source.write_bytes(edited)
    _migrate_interrupted_on(docs, memory, "fact.md", monkeypatch)

    if then == "resume":
        asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
        assert copy.read_bytes() == edited
        return
    if then == "rerun_without_the_note":
        source.unlink()  # not synchronized while the rerun happens
        with monkeypatch.context() as kept:
            # A source that lost a note sets its copy aside; keep it for this sequence.
            kept.setattr(migration_mod, "_remove_vanished_copies", lambda *a, **k: None)
            asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
        source.write_bytes(edited)

    with pytest.raises(migration_mod.MigrationError):
        asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert source.read_bytes() == edited
    assert copy.read_bytes() == first


def test_notes_stranded_while_waiting_for_the_lock_are_not_swept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    stranded = docs / ".datacron" / "migration-tombstone-other-run" / _MEMORY / "only-copy.md"

    def _other_run(*_args: object, **_kwargs: object) -> None:
        stranded.parent.mkdir(parents=True)
        stranded.write_bytes(b"the only copy")

    monkeypatch.setattr(migration_mod, "_clients_on_source_message", _other_run)

    result = asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert not result.source_cleaned
    assert stranded.read_bytes() == b"the only copy"
    assert (docs / _MEMORY / "fact.md").is_file()


def test_cleanup_refuses_a_memory_vault_that_lost_every_note(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md", "other.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    before = _bytes_of(docs)
    for note in (memory / _MEMORY).rglob("*"):
        if note.is_file():
            note.unlink()

    with pytest.raises(migration_mod.MigrationError):
        asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert _bytes_of(docs) == before


def test_cleanup_names_the_notes_the_memory_vault_no_longer_has(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md", "other.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    kept = (memory / _MEMORY / "other.md").read_bytes()
    (memory / _MEMORY / "fact.md").unlink()

    result = asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert result.source_cleaned
    assert any(f"{_MEMORY}/fact.md" in warning for warning in result.warnings)
    assert (memory / _MEMORY / "other.md").read_bytes() == kept


def test_an_unmarked_manifest_needs_the_note_in_the_memory_vault(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md", "other.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    manifest = migration_mod._copy_manifest_path(memory)
    decoded = json.loads(manifest.read_bytes())
    del decoded["complete"]
    manifest.write_text(json.dumps(decoded), encoding="utf-8")
    before = _bytes_of(docs)
    (memory / _MEMORY / "fact.md").unlink()

    with pytest.raises(migration_mod.MigrationError):
        asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert _bytes_of(docs) == before


def test_the_vanished_backup_folder_name_stays_short(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md", "other.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    original = (memory / _MEMORY / "fact.md").read_bytes()
    (docs / _MEMORY / "fact.md").unlink()

    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))

    (folder,) = (memory / ".datacron" / "backups").iterdir()
    assert len(folder.name) <= len("vanished-20261222T000000000000Z-12345678")
    assert (folder / _MEMORY / "fact.md").read_bytes() == original


def test_a_file_that_appeared_where_a_copy_never_arrived_is_not_vouched_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    source = docs / _MEMORY / "new.md"
    source.write_bytes(b"# New\n\nwritten in the source\n")
    original = source.read_bytes()
    _migrate_interrupted_on(docs, memory, "new.md", monkeypatch)
    other = memory / _MEMORY / "new.md"
    other.write_bytes(b"# Other\n\nappeared in the memory vault\n")
    appeared = other.read_bytes()
    source.unlink()  # not synchronized while the rerun happens
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    source.write_bytes(original)

    with pytest.raises(migration_mod.MigrationError):
        asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert source.read_bytes() == original
    assert other.read_bytes() == appeared


def test_system_files_do_not_make_an_emptied_memory_vault_look_alive(tmp_path: Path) -> None:
    docs = _vault(tmp_path / "docs", "fact.md")
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    before = _bytes_of(docs)
    (memory / _MEMORY / "fact.md").unlink()
    (memory / _MEMORY / "desktop.ini").write_bytes(b"[.ShellClassInfo]")

    with pytest.raises(migration_mod.MigrationError):
        asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert _bytes_of(docs) == before


def test_a_cut_list_of_absent_notes_says_so_before_deleting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"note{index:02}.md" for index in range(12)]
    docs = _vault(tmp_path / "docs", *names)
    memory = tmp_path / "mem"
    asyncio.run(migrate_vault_to_dual(docs, memory, keep_source=True))
    for name in names[:11]:
        (memory / _MEMORY / name).unlink()
    said: list[str] = []
    clean = migration_mod._clean_source

    def _recording(
        vault: Path, memory_vault: Path, warnings: list[str], *, locale: str = "en"
    ) -> bool:
        said.extend(warnings)
        return clean(vault, memory_vault, warnings, locale=locale)

    monkeypatch.setattr(migration_mod, "_clean_source", _recording)

    asyncio.run(migrate_vault_to_dual(docs, memory, cleanup_only=True))

    assert any(w.startswith("11 ") and "first 10" in w.lower() for w in said)
