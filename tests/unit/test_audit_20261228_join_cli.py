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
"""Commands on a healthy vault while the environment still names folders of a locked disk."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.cli import app
from datacron.cli_support import bind_cli_vault
from datacron.core.config import Settings, VaultConfig, reset_settings_cache
from datacron.core.paths import PathConfinementError
from datacron.core.vault_writer import FilesystemVaultWriter
from datacron.doctor import run_doctor

from .backup_vaults import make_vaults, tree
from .test_audit_20261228_join_runbook import _vault as _vault_with_runbooks
from .test_audit_20261228_locked_disk import (
    _archive,
    _invoke,
    _joined,
    _policy,
    _private_backup_settings,
    _set_env,
    _write_entry,
    disk,
)
from .test_backup_destination_look import _lock_volume

__all__ = ["_private_backup_settings", "disk"]


@pytest.fixture
def healthy(tmp_path: Path) -> Path:
    """An initialized vault on a disk that stays readable."""
    return make_vaults((tmp_path / "healthy").resolve()).vault


def _write_note(settings: Settings, vault: Path) -> None:
    """Write through the real writer, confined to the write folders of ``settings``."""
    writer = FilesystemVaultWriter(vault, settings, VaultConfig())
    asyncio.run(writer.write_note_atomic("_memory/new.md", "# New\n", overwrite=False))


def test_a_write_list_emptied_by_a_locked_disk_is_not_the_whole_vault(
    tmp_path: Path, healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _policy(monkeypatch, tmp_path, disk, healthy.parent)
    _set_env(monkeypatch, write_paths=disk / "drafts")
    _lock_volume(monkeypatch, disk)

    _, settings = bind_cli_vault(healthy, None)

    assert settings.write_paths == []
    with pytest.raises(PathConfinementError):
        _write_note(settings, healthy)
    assert not (healthy / "_memory" / "new.md").exists()


def test_a_readable_write_list_outside_the_policy_is_treated_as_before(
    tmp_path: Path, healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _policy(monkeypatch, tmp_path, disk, healthy.parent)
    _set_env(monkeypatch, write_paths=tmp_path / "outside")

    _, settings = bind_cli_vault(healthy, None)

    assert settings.write_paths == [healthy]
    _write_note(settings, healthy)
    assert (healthy / "_memory" / "new.md").is_file()


def test_a_locked_write_folder_leaves_the_other_one_writable(
    tmp_path: Path, healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _policy(monkeypatch, tmp_path, disk, healthy.parent)
    _set_env(monkeypatch, write_paths=_joined(disk / "drafts", healthy / "_drafts"))
    _lock_volume(monkeypatch, disk)

    _, settings = bind_cli_vault(healthy, None)

    assert settings.write_paths == [healthy / "_drafts"]


@pytest.mark.parametrize("command", [["status"], ["reindex"], ["doctor"]])
@pytest.mark.parametrize("names", [1, 2, 3], ids=["vault", "and memory", "and write list"])
def test_a_healthy_vault_named_beside_a_locked_environment(
    names: int,
    command: list[str],
    healthy: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variables = {
        "vault_root": disk / "vault",
        "memory_root": disk / "mem",
        "write_paths": disk / "other",
    }
    _set_env(monkeypatch, **dict(list(variables.items())[:names]))
    _invoke("reindex", "--vault", healthy)
    _lock_volume(monkeypatch, disk)

    _, settings = bind_cli_vault(healthy, None)
    result = _invoke(*command, "--vault", healthy)

    assert settings.vault_root == healthy
    assert settings.memory_root is None
    assert str(disk) not in result.stdout
    if names == 3:
        # The named write folder cannot be judged: nothing else becomes writable.
        assert settings.write_paths == []


def test_the_vault_found_in_the_current_folder_still_refuses_a_locked_memory_folder(
    healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard: the memory vault the environment names is never silently set aside."""
    _set_env(monkeypatch, memory_root=disk / "mem")
    monkeypatch.chdir(healthy)
    before = tree(healthy.parent, healthy.name)
    _lock_volume(monkeypatch, disk)

    result = _invoke("status", expect=1)

    assert isinstance(result.exception, OSError), repr(result.exception)
    assert "This drive is locked" in str(result.exception)
    assert tree(healthy.parent, healthy.name) == before


def test_import_leaves_the_old_mounts_out_of_the_restored_vault(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path, dual=False)
    _set_env(monkeypatch, extra_read_vaults=f"ext={disk / 'mem'}")
    _lock_volume(monkeypatch, disk)

    result = _invoke("import", archive, "--vault", tmp_path / "restored", "--json")

    answer = json.loads(result.stdout)
    assert answer["index_error"] is None, answer
    assert list((tmp_path / "restored" / ".datacron" / "index").glob("*.db"))


# Which row must say what; the write list alone leaves the verdict to the other checks.
_EXPECTED_ROWS = {
    "write list alone": None,
    "runbook vault of an assistant": ("write_boundary", "error"),
    "runbook vault of the environment": ("write_boundary", "error"),
    "memory root of an assistant": ("memory_root", "warn"),
    "read mounts of the environment": ("health_scan", "error"),
}


@pytest.mark.parametrize("output", ["--json", "--support-bundle"])
@pytest.mark.parametrize("named", list(_EXPECTED_ROWS))
def test_doctor_on_a_healthy_vault_beside_a_folder_of_a_locked_disk(
    named: str,
    output: str,
    tmp_path: Path,
    healthy: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _invoke("reindex", "--vault", healthy)
    entry = {"DATACRON_VAULT_ROOT": str(healthy)}
    if named == "write list alone":
        _set_env(monkeypatch, write_paths=disk / "other")
    elif named == "runbook vault of an assistant":
        _write_entry({**entry, "DATACRON_RUNBOOK_VAULT": str(disk / "other")})
    elif named == "runbook vault of the environment":
        _set_env(monkeypatch, runbook_vault=disk / "other")
    elif named == "memory root of an assistant":
        _write_entry({**entry, "DATACRON_MEMORY_ROOT": str(disk / "mem")})
    else:
        _set_env(monkeypatch, extra_read_vaults=f"ext={disk / 'mem'}")
    _lock_volume(monkeypatch, disk)
    bundle = tmp_path / "bundle.json"
    options = [output] if output == "--json" else [output, str(bundle)]

    reset_settings_cache()
    result = CliRunner().invoke(app, ["doctor", "--vault", str(healthy), *options])

    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    if output == "--json":
        report = json.loads(result.stdout)
    else:
        written = bundle.read_text("utf-8")
        assert json.dumps(str(disk))[1:-1] not in written
        report = json.loads(written)["doctor"]
    rows = {check["name"]: check["status"] for check in report["checks"]}
    assert "write_boundary" in rows
    expected = _EXPECTED_ROWS[named]
    if expected is not None:
        # What cannot be read is never a pass.
        name, status = expected
        assert rows[name] == status, report
        assert result.exit_code == (1 if status == "error" else 0), result.output


def test_doctor_with_settings_that_name_a_vault_of_a_locked_disk(
    healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The library call, where no command line has rebound the settings to the vault."""
    _set_env(monkeypatch, vault_root=disk / "vault", memory_root=disk / "mem")
    _write_entry({"DATACRON_VAULT_ROOT": str(healthy)})
    _lock_volume(monkeypatch, disk)

    report = run_doctor(healthy)

    assert {check.name for check in report.checks} >= {"vault_directory", "write_boundary"}


def test_doctor_checks_runbook_domains_under_a_memory_root_of_a_locked_disk(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault_with_runbooks(tmp_path, domains=True)
    _write_entry({"DATACRON_VAULT_ROOT": str(vault), "DATACRON_MEMORY_ROOT": str(disk / "mem")})
    _lock_volume(monkeypatch, disk)

    report = run_doctor(vault)

    rows = {check.name: check.status for check in report.checks}
    assert rows["memory_root"] == "warn"
    assert rows["write_boundary"] == "error", report
