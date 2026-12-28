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
"""A healthy vault is backed up while folders of other vaults are on a locked disk."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from datacron.backup.archive import read_manifest
from datacron.backup.settings import local_backups_dir, profile_key, read_profiles
from datacron.companion import destination
from datacron.core.config import reset_settings_cache

from .backup_vaults import Vaults, make_vaults
from .test_audit_20261221_companion import _profile
from .test_audit_20261228_locked_disk import _set_env, disk
from .test_backup_commands import _invoke, _private_backup_settings
from .test_backup_destination_look import _lock_volume
from .test_companion_restore import _link

__all__ = ["_private_backup_settings", "disk"]

_CASES = ["entry memory", "write folder", "runbook vault"]


@pytest.fixture
def healthy(tmp_path: Path) -> Vaults:
    """A Single-Vault on a disk that stays readable."""
    made = make_vaults((tmp_path / "healthy").resolve())
    made.write("_memory/alpha.md", "# Alpha\n")
    return made


def _foreign(case: str, vault: Path, disk: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Name a folder of another vault, on the disk that gets locked."""
    if case == "entry memory":
        env = {
            "DATACRON_VAULT_ROOT": str(disk / "vault"),
            "DATACRON_MEMORY_ROOT": str(disk / "mem"),
        }
        entry = {"command": "datacron-mcp", "env": env}
        (vault / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"datacron": entry}}), encoding="utf-8"
        )
    elif case == "write folder":
        _set_env(monkeypatch, write_paths=disk / "vault" / "_memory")
    else:
        _set_env(monkeypatch, vault_root=disk / "vault", runbook_vault=disk / "other")


@pytest.mark.parametrize("order", ["locked before configure", "locked before the run"])
@pytest.mark.parametrize("case", _CASES)
def test_the_healthy_vault_is_configured_backed_up_and_exported(
    case: str,
    order: str,
    healthy: Vaults,
    disk: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud = tmp_path.resolve() / "cloud"
    cloud.mkdir()
    monkeypatch.setenv("OneDrive", str(cloud))
    _foreign(case, healthy.vault, disk, monkeypatch)
    if order == "locked before configure":
        _lock_volume(monkeypatch, disk)
    # A synced folder without the history: the complete copy then stays on this computer.
    _invoke(
        "backup",
        "configure",
        "--destination",
        cloud / "backups",
        "--vault",
        healthy.vault,
        "--acknowledge-cleartext",
    )
    if order == "locked before the run":
        _lock_volume(monkeypatch, disk)

    _invoke("backup", "run")
    _invoke("export", tmp_path / "copy.zip", "--vault", healthy.vault)

    assert len(list((cloud / "backups").glob("*.zip"))) == 1
    local = local_backups_dir(profile_key(healthy.base))
    (complete,) = local.glob("*.zip")
    for archive in (complete, tmp_path / "copy.zip"):
        _manifest, names = read_manifest(archive)
        assert any(entry.endswith("alpha.md") for entry in names), names
    panel = _profile(tmp_path, vault_path=str(healthy.vault), ui_language="en")
    chosen = {"destination": str(tmp_path / "from-the-panel")}
    (tmp_path / "from-the-panel").mkdir()
    review = asyncio.run(destination.check_backup_destination(chosen, profile_path=panel))
    assert review["folder"] == str(tmp_path / "from-the-panel")


@pytest.mark.parametrize("where", ["docs", "memory"])
def test_a_stored_runbook_vault_of_the_saved_vault_that_is_locked_stops_the_run(
    where: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = make_vaults((tmp_path / "healthy").resolve(), dual=True)
    assert made.memory is not None
    runbooks = (made.vault if where == "docs" else made.memory) / "_runbooks"
    runbooks.mkdir()
    (runbooks / "note.md").write_text("# Note\n", encoding="utf-8")
    chosen = tmp_path.resolve() / "backups"
    _set_env(monkeypatch, runbook_vault=runbooks)
    _invoke(
        "backup",
        "configure",
        "--destination",
        chosen,
        "--vault",
        made.vault,
        "--memory-vault",
        made.memory,
    )
    monkeypatch.delenv("DATACRON_RUNBOOK_VAULT")
    reset_settings_cache()
    _lock_volume(monkeypatch, runbooks)

    result = _invoke("backup", "run", expect=1)

    assert not list(chosen.glob("*.zip")), result.output


@pytest.mark.parametrize("name", ["runbook vault", "write folder"])
def test_a_locked_folder_of_the_saved_vault_is_not_left_out_silently(
    name: str, healthy: Vaults, disk: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside = healthy.vault / "drafts"
    inside.mkdir()
    if name == "runbook vault":
        # No vault is named: the runbook vault of the environment serves this one.
        _set_env(monkeypatch, runbook_vault=disk / "other")
        _lock_volume(monkeypatch, disk)
    else:
        _set_env(monkeypatch, write_paths=inside)
        _lock_volume(monkeypatch, inside)

    result = _invoke("export", tmp_path / "copy.zip", "--vault", healthy.vault, expect=1)

    assert not (tmp_path / "copy.zip").exists(), result.output


def test_a_destination_moved_into_onedrive_behind_a_link_receives_nothing(
    healthy: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = tmp_path.resolve() / "cloud"
    cloud.mkdir()
    monkeypatch.setenv("OneDrive", str(cloud))
    chosen = tmp_path.resolve() / "backups"
    _invoke("backup", "configure", "--destination", chosen, "--vault", healthy.vault)
    chosen.rename(cloud / "backups")
    _link(chosen, cloud / "backups")

    result = _invoke("backup", "run", expect=1)

    assert not list(chosen.glob("*.zip")), result.output
    (profile,) = read_profiles()[0].values()
    assert profile.synced is True
