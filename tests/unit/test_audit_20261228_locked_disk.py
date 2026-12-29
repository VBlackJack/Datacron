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
"""A locked or failing disk must not stop a restore to another disk.

The lock is stood in for: ``os.stat`` and ``os.path.realpath`` raise for one folder.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner, Result

from datacron.backup import BackupError
from datacron.backup import destinations as destinations_module
from datacron.backup.layout import ensure_allowed_path
from datacron.backup.settings import ENV_BACKUP_CONFIG
from datacron.cli import app
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE, load_system_policy
from datacron.i18n import t
from datacron.installers.claude_desktop import config_path_for_platform
from datacron.installers.env_merge import merge_server_env
from datacron.setup_wizard import (
    SOURCE_USE_UNDETERMINED,
    SetupPlan,
    SetupResult,
    clients_using_source,
    run_setup,
)

from .backup_vaults import make_vaults

# What Windows answers for a volume locked by BitLocker, as Python 3.11 shows it.
_LOCKED_WINERROR = -2144272384
_CLIENT = "claude-desktop"


@pytest.fixture(autouse=True)
def _private_backup_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations_module, "fixed_drives", list)


@pytest.fixture
def disk(tmp_path: Path) -> Path:
    """The folder that stands for the disk which gets locked."""
    folder = tmp_path.resolve() / "disk"
    for name in ("vault", "mem", "other"):
        (folder / name).mkdir(parents=True)
    return folder


def _lock_volume(monkeypatch: pytest.MonkeyPatch, volume: Path) -> None:
    """Make ``os.stat`` and ``os.path.realpath`` raise for everything on ``volume``."""
    for owner, name in ((os, "stat"), (os.path, "realpath")):
        real = getattr(owner, name)

        def guarded(path: Any, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            if isinstance(path, str | os.PathLike) and str(path).startswith(str(volume)):
                raise OSError(errno.EINVAL, "This drive is locked", str(path), _LOCKED_WINERROR)
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(owner, name, guarded)


def _joined(*folders: object) -> str:
    return os.pathsep.join(str(folder) for folder in folders)


def _set_env(monkeypatch: pytest.MonkeyPatch, **values: object) -> None:
    for name, value in values.items():
        monkeypatch.setenv(f"DATACRON_{name.upper()}", str(value))
    reset_settings_cache()


def _policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *roots: Path) -> None:
    path = tmp_path / "policy.yaml"
    body = {"policy_version": 1, "allowed_write_roots": [str(root) for root in roots]}
    path.write_text(yaml.safe_dump(body), encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(path))
    reset_settings_cache()


# Settings


@pytest.mark.parametrize("name", ["vault_root", "memory_root", "runbook_vault"])
def test_a_folder_on_a_locked_disk_keeps_its_spelling(
    name: str, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_env(monkeypatch, **{name: disk / "vault"})
    _lock_volume(monkeypatch, disk)

    assert getattr(Settings(), name) == disk / "vault"


def test_a_relative_folder_that_cannot_be_resolved_is_made_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    expected = Path(os.path.abspath("notes"))
    _lock_volume(monkeypatch, expected)
    real = os.path.realpath

    def relative_too(path: Any, *args: Any, **kwargs: Any) -> Any:
        return real(os.path.abspath(path), *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", relative_too)

    _set_env(monkeypatch, vault_root="notes")

    assert Settings().vault_root == expected


def test_path_lists_and_mounts_keep_every_folder(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = (tmp_path / "healthy").resolve()
    healthy.mkdir()
    _set_env(
        monkeypatch,
        read_paths=_joined(disk / "vault", healthy),
        write_paths=_joined(disk / "other", healthy),
        extra_read_vaults=f"ext={disk / 'mem'}",
    )
    _lock_volume(monkeypatch, disk)

    settings = Settings()

    assert settings.write_paths == [disk / "other", healthy]
    assert settings.extra_read_vaults == {"ext": disk / "mem"}
    assert settings.read_paths == [disk / "vault", healthy, disk / "mem"]


# Enterprise policy


def test_a_locked_root_leaves_the_rest_of_the_policy_in_force(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = (tmp_path / "healthy").resolve()
    healthy.mkdir()
    # The locked root comes first: it must not hide the one after it.
    _policy(monkeypatch, tmp_path, disk, healthy)
    _set_env(
        monkeypatch,
        write_paths=_joined(disk / "other", healthy / "in", tmp_path / "outside"),
        runbook_vault=disk / "mem",
    )
    _lock_volume(monkeypatch, disk)

    _, policy = load_system_policy()
    settings = Settings()

    assert policy is not None
    assert policy.allowed_write_roots == (disk, healthy)
    assert settings.write_paths == [healthy / "in"]
    assert settings.runbook_vault is None
    ensure_allowed_path(healthy / "target")
    with pytest.raises(BackupError) as refused:
        ensure_allowed_path(tmp_path / "outside")
    assert refused.value.key == "backup.error.outside_allowed_roots"


def test_a_policy_whose_only_root_is_locked_refuses_everything(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = (tmp_path / "healthy").resolve()
    healthy.mkdir()
    _policy(monkeypatch, tmp_path, disk)
    _set_env(monkeypatch, write_paths=_joined(healthy), runbook_vault=healthy)
    _lock_volume(monkeypatch, disk)

    settings = Settings()

    assert settings.write_paths == []
    assert settings.runbook_vault is None
    for target in (healthy, disk / "other"):
        with pytest.raises(BackupError) as refused:
            ensure_allowed_path(target)
        assert refused.value.key == "backup.error.outside_allowed_roots"


def test_without_a_policy_a_locked_write_folder_stays_listed(
    disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_env(monkeypatch, write_paths=_joined(disk / "other"))
    _lock_volume(monkeypatch, disk)

    assert Settings().write_paths == [disk / "other"]
    ensure_allowed_path(disk / "other")


# Merging a client entry


@pytest.mark.parametrize("new_vault", [True, False])
def test_merging_decides_the_same_with_the_disk_locked(
    new_vault: bool, tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = (tmp_path / "healthy").resolve()
    existing = {
        "DATACRON_VAULT_ROOT": str(disk / "vault"),
        "DATACRON_MEMORY_ROOT": str(disk / "mem"),
        "DATACRON_WRITE_PATHS": _joined(disk / "mem" / "_memory", disk / "vault" / "_drafts"),
        "DATACRON_RUNBOOK_VAULT": str(disk / "mem" / "_runbooks"),
    }
    supplied = {
        "DATACRON_VAULT_ROOT": str(healthy / "vault" if new_vault else disk / "vault"),
        "DATACRON_MEMORY_ROOT": str(healthy / "mem"),
    }
    readable = merge_server_env(existing, supplied)
    _lock_volume(monkeypatch, disk)

    assert merge_server_env(existing, supplied) == readable


# The registration after a restore


def _write_entry(env: dict[str, str]) -> Path:
    config = config_path_for_platform()
    config.parent.mkdir(parents=True, exist_ok=True)
    entry = {"command": "datacron-mcp", "args": [], "env": env}
    config.write_text(json.dumps({"mcpServers": {"datacron": entry}}), encoding="utf-8")
    return config


def _entry_env(config: Path) -> dict[str, str]:
    env: dict[str, str] = json.loads(config.read_text("utf-8"))["mcpServers"]["datacron"]["env"]
    return env


def _invoke(*arguments: object, expect: int = 0) -> Result:
    reset_settings_cache()
    result = CliRunner().invoke(app, [str(argument) for argument in arguments])
    assert result.exit_code == expect, f"{result.output}\n{result.exception!r}"
    return result


def _archive(tmp_path: Path, *, dual: bool) -> Path:
    vaults = make_vaults(tmp_path / "source", dual=dual)
    vaults.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    archive = tmp_path / "move.zip"
    memory = [] if vaults.memory is None else ["--memory-vault", vaults.memory]
    _invoke("export", archive, "--vault", vaults.vault, *memory)
    return archive


def _old_entry(disk: Path, names: int) -> dict[str, str]:
    """An entry of the old computer disk, naming one, two or three folders of it."""
    env = {
        "DATACRON_VAULT_ROOT": str(disk / "vault"),
        "DATACRON_MEMORY_ROOT": str(disk / "mem"),
        "DATACRON_WRITE_PATHS": _joined(disk / "mem" / "_memory", disk / "other"),
    }
    return dict(list(env.items())[:names])


@pytest.mark.parametrize("names", [1, 2, 3])
@pytest.mark.parametrize("dual", [False, True])
def test_import_registers_while_the_old_entry_is_on_a_locked_disk(
    dual: bool, names: int, tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path, dual=dual)
    target = tmp_path.resolve() / "restored"
    arguments: list[object] = ["import", archive, "--vault", target / "docs", "--client", _CLIENT]
    if dual:
        arguments += ["--memory-vault", target / "mem"]
    config = _write_entry(_old_entry(disk, names))
    _invoke(*arguments)
    readable = _entry_env(config)
    shutil.rmtree(target)
    _write_entry(_old_entry(disk, names))
    _lock_volume(monkeypatch, disk)

    _invoke(*arguments)

    locked = _entry_env(config)
    assert locked["DATACRON_VAULT_ROOT"] == str(target / "docs")
    assert locked == readable


def _setup(plan: SetupPlan) -> SetupResult:
    result = asyncio.run(run_setup(plan))
    assert not result.client_errors
    assert result.client_installs
    assert all(outcome.installed for outcome in result.client_installs), result.client_installs
    return result


def _rerun_both_ways(
    monkeypatch: pytest.MonkeyPatch,
    disk: Path,
    entry: dict[str, str],
    plan: SetupPlan,
) -> tuple[dict[str, str], dict[str, str]]:
    """Register over ``entry`` with the disk readable, then locked; return both entries."""
    config = _write_entry(entry)
    _setup(plan)
    readable = _entry_env(config)
    shutil.rmtree(plan.vault_path.parent)
    _write_entry(entry)
    _lock_volume(monkeypatch, disk)
    reset_settings_cache()
    _setup(plan)
    return readable, _entry_env(config)


@pytest.mark.parametrize("keep_client_write", [False, True])
@pytest.mark.parametrize("held_memory", [False, True])
def test_an_entry_of_the_same_vault_with_folders_on_a_locked_disk(
    held_memory: bool,
    keep_client_write: bool,
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path.resolve() / "restored"
    vault, memory = target / "docs", target / "mem"
    entry = {
        "DATACRON_VAULT_ROOT": str(vault),
        "DATACRON_WRITE_PATHS": _joined(vault / "_memory", disk / "other"),
    }
    if held_memory:
        entry["DATACRON_MEMORY_ROOT"] = str(disk / "mem")
        entry["DATACRON_WRITE_PATHS"] = _joined(disk / "mem" / "_memory", disk / "other")
    plan = SetupPlan(
        vault_path=vault,
        memory_vault_path=memory,
        build_index=False,
        client=_CLIENT,
        keep_client_write=keep_client_write,
        claude_clients_as_detected=True,
    )

    readable, locked = _rerun_both_ways(monkeypatch, disk, entry, plan)

    assert locked == readable


def test_going_back_to_one_vault_while_the_memory_disk_is_locked(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path.resolve() / "restored" / "docs"
    entry = {"DATACRON_VAULT_ROOT": str(vault), "DATACRON_MEMORY_ROOT": str(disk / "mem")}
    plan = SetupPlan(
        vault_path=vault,
        single_vault=True,
        build_index=False,
        client=_CLIENT,
        claude_clients_as_detected=True,
    )

    readable, locked = _rerun_both_ways(monkeypatch, disk, entry, plan)

    assert locked == readable


def test_setup_under_a_policy_with_a_locked_root(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = (tmp_path / "healthy").resolve()
    vault = healthy / "docs"
    _policy(monkeypatch, tmp_path, disk, healthy)
    config = _write_entry(
        {
            "DATACRON_VAULT_ROOT": str(vault),
            "DATACRON_WRITE_PATHS": _joined(disk / "other", vault / "_drafts"),
        }
    )
    _lock_volume(monkeypatch, disk)

    _setup(
        SetupPlan(
            vault_path=vault,
            build_index=False,
            client=_CLIENT,
            keep_client_write=True,
            claude_clients_as_detected=True,
        )
    )

    assert _entry_env(config)["DATACRON_WRITE_PATHS"] == str(vault / "_drafts")


def test_interactive_setup_over_a_locked_memory_disk_says_why_and_writes_nothing(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path.resolve() / "docs"
    vault.mkdir()
    entry = {"DATACRON_VAULT_ROOT": str(vault), "DATACRON_MEMORY_ROOT": str(disk / "mem")}
    config = _write_entry(entry)
    before = config.read_bytes()
    _lock_volume(monkeypatch, disk)
    reset_settings_cache()

    result = CliRunner().invoke(
        app, ["setup", "--vault", str(vault), "--client", _CLIENT], input="\n" * 20
    )

    assert result.exit_code == 1, f"{result.output}\n{result.exception!r}"
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    words = t("cli.setup.os_error", detail="").strip()
    assert words in " ".join(result.output.split())
    assert "This drive is locked" in result.output
    assert config.read_bytes() == before
    assert not list(vault.iterdir())


# The command with the old folders still in the environment


@pytest.mark.parametrize("variable", ["vault_root", "memory_root"])
def test_import_succeeds_with_a_variable_naming_the_locked_disk(
    variable: str, tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path, dual=False)
    _set_env(monkeypatch, **{variable: disk / "vault"})
    _lock_volume(monkeypatch, disk)
    target = tmp_path.resolve() / "restored"

    result = _invoke("import", archive, "--vault", target, "--json")

    answer = json.loads(result.stdout)
    assert answer["restored"] is True
    assert answer["index_error"] is None
    assert (target / "_memory" / "alpha.md").is_file()


def test_import_under_a_policy_with_a_locked_root(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path, dual=False)
    healthy = (tmp_path / "healthy").resolve()
    healthy.mkdir()
    _policy(monkeypatch, tmp_path, disk, healthy)
    _lock_volume(monkeypatch, disk)

    _invoke("import", archive, "--vault", healthy / "notes")
    outside = _invoke("import", archive, "--vault", tmp_path / "outside", expect=1)

    expected = t(
        "backup.error.outside_allowed_roots",
        path=str(tmp_path.resolve() / "outside"),
        roots=f"{disk}, {healthy}",
    )
    assert expected in " ".join(outside.output.split())
    assert not (tmp_path / "outside").exists()


def test_import_registers_under_a_policy_and_variables_naming_the_locked_disk(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path, dual=False)
    healthy = (tmp_path / "healthy").resolve()
    healthy.mkdir()
    config = _write_entry(_old_entry(disk, 3))
    _policy(monkeypatch, tmp_path, disk, healthy)
    _set_env(
        monkeypatch,
        vault_root=disk / "vault",
        memory_root=disk / "mem",
        write_paths=_joined(disk / "other"),
    )
    _lock_volume(monkeypatch, disk)

    _invoke("import", archive, "--vault", healthy / "notes", "--client", _CLIENT)

    env = _entry_env(config)
    assert env["DATACRON_VAULT_ROOT"] == str(healthy / "notes")
    assert str(disk) not in json.dumps(list(env.values()))


def test_import_under_a_policy_with_only_a_locked_root_is_refused(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path, dual=False)
    _policy(monkeypatch, tmp_path, disk)
    _lock_volume(monkeypatch, disk)

    _invoke("import", archive, "--vault", tmp_path / "notes", expect=1)

    assert not (tmp_path / "notes").exists()


# What must keep blocking


def test_an_entry_under_a_locked_vault_is_not_taken_for_unused(
    disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Spelled below the vault but outside its memory folders: only a readable disk can
    # tell that this entry leaves them alone.
    _write_entry({"DATACRON_VAULT_ROOT": str(disk / "vault" / "projects")})
    _lock_volume(monkeypatch, disk / "vault" / "projects")

    uses = clients_using_source(disk / "vault")

    assert [use.reason for use in uses] == [SOURCE_USE_UNDETERMINED]


# What needs the locked vault still refuses it


@pytest.mark.parametrize("command", [["mcp", "serve"], ["status"], ["reindex"], ["doctor"]])
@pytest.mark.parametrize("variable", ["vault_root", "memory_root"])
def test_a_command_that_needs_the_locked_folder_still_refuses(
    variable: str,
    command: list[str],
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    healthy = make_vaults(tmp_path / "healthy").vault
    _set_env(monkeypatch, vault_root=healthy)
    _set_env(monkeypatch, **{variable: disk / "vault"})
    before = _files(healthy)
    _lock_volume(monkeypatch, disk)

    result = CliRunner().invoke(app, command, input="")

    assert result.exit_code != 0, result.output
    assert "This drive is locked" in result.output + str(result.exception)
    assert not list((disk / "vault").iterdir())
    assert _files(healthy) == before


def _files(vault: Path) -> dict[str, bytes]:
    """Every file of a vault but those a command keeps about its own work."""
    return {
        path.relative_to(vault).as_posix(): path.read_bytes()
        for path in sorted(vault.rglob("*"))
        if path.is_file()
    }
