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
"""A vault on a locked or failing disk stops no restore to another disk, and stays protected."""

from __future__ import annotations

import errno
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from datacron.backup import BackupError
from datacron.backup import restore as restoring
from datacron.core.config import reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE

from .backup_vaults import Vaults
from .test_backup_commands import _configure, _flags, _invoke, _private_backup_settings
from .test_backup_destination_look import _lock_volume
from .test_companion_restore import _look, _restore, copy, disks, panel, stick, vaults

__all__ = ["_private_backup_settings", "copy", "disks", "panel", "stick", "vaults"]


def _unresolvable(monkeypatch: pytest.MonkeyPatch, *folders: Path) -> None:
    """Make resolving these folders fail, and only them: what is under them still answers."""
    real = os.path.realpath
    names = {str(folder) for folder in folders}

    def guarded(path: Any, *args: Any, **kwargs: Any) -> Any:
        if os.fspath(path) in names:
            raise OSError(errno.EIO, "I/O device error", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", guarded)


def _assistant_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    entry = {"command": "datacron-mcp", "env": env}
    (project / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"datacron": entry}}), encoding="utf-8"
    )
    monkeypatch.chdir(project)


@pytest.fixture
def archive(vaults: Vaults, tmp_path: Path) -> Path:
    made = tmp_path / "copy.zip"
    _invoke("export", made, *_flags(vaults))
    return made


@pytest.mark.parametrize("named_by", ["assistant", "profile", "both"])
def test_the_command_restores_to_another_disk(
    vaults: Vaults,
    archive: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    named_by: str,
) -> None:
    if named_by != "assistant":
        _configure(vaults, tmp_path / "backups")
    if named_by != "profile":
        _assistant_entry(
            tmp_path,
            monkeypatch,
            DATACRON_VAULT_ROOT=str(vaults.vault),
            DATACRON_MEMORY_ROOT=str(vaults.base),
        )
    _lock_volume(monkeypatch, vaults.vault.parent)
    docs, memory = tmp_path / "new" / "docs", tmp_path / "new" / "memory"

    _invoke("import", archive, "--vault", docs, "--memory-vault", memory)

    assert (memory / "_memory" / "lesson.md").is_file()


@pytest.mark.parametrize("how", ["volume", "folder only"])
def test_a_target_inside_the_locked_vault_is_refused(
    vaults: Vaults,
    archive: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    _configure(vaults, tmp_path / "backups")
    if how == "volume":
        _lock_volume(monkeypatch, vaults.vault.parent)
    else:
        _unresolvable(monkeypatch, vaults.vault, vaults.base)
    target = vaults.vault / "inside"

    said = _invoke(
        "import", archive, "--vault", target, "--memory-vault", tmp_path / "memory", expect=1
    )

    assert not os.path.lexists(target)
    assert not (tmp_path / "memory").exists()
    if how == "folder only":
        with pytest.raises(BackupError) as caught:
            restoring.check_target(target, restoring.live_roots())
        assert caught.value.key == "backup.error.target_in_vault", said.output


def test_no_folder_in_use_is_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locked, open_ = tmp_path.resolve() / "locked", tmp_path.resolve() / "open"
    environments = [
        {"DATACRON_VAULT_ROOT": str(locked / "docs"), "DATACRON_MEMORY_ROOT": "~/notes"},
        {"DATACRON_VAULT_ROOT": str(open_), "DATACRON_MEMORY_ROOT": str(locked / "memory")},
    ]
    monkeypatch.setattr(restoring, "read_client_environments", lambda _vault: (environments, 0))
    real = Path.expanduser

    def no_home(path: Path) -> Path:
        if str(path).startswith("~"):
            raise RuntimeError("Could not determine home directory.")
        return real(path)

    monkeypatch.setattr(Path, "expanduser", no_home)
    _lock_volume(monkeypatch, locked)

    assert restoring.live_roots() == [locked / "docs", open_, locked / "memory"]


@pytest.mark.skipif(sys.platform != "win32", reason="the extended-length prefix")
def test_a_locked_folder_is_kept_without_its_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = tmp_path.resolve() / "locked"
    typed = f"\\\\?\\{locked}"
    environments = [{"DATACRON_VAULT_ROOT": typed}]
    monkeypatch.setattr(restoring, "read_client_environments", lambda _vault: (environments, 0))
    _lock_volume(monkeypatch, Path(typed))

    assert restoring.live_roots() == [locked]


def test_the_panel_proposes_and_restores(
    vaults: Vaults,
    panel: Path,
    copy: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _lock_volume(monkeypatch, vaults.vault.parent)

    proposed = _look(panel)["target"]
    done = _restore(panel, copy, proposed)

    assert proposed == str(Path.home() / "Datacron")
    assert done["status"] == "done", done
    # The restored folder is found again, though a folder in use still does not answer.
    assert _look(panel)["waiting"]["folder"] == proposed


def test_the_panel_refuses_a_folder_inside_a_locked_one(
    vaults: Vaults,
    panel: Path,
    copy: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _unresolvable(monkeypatch, vaults.vault, vaults.base)
    target = vaults.vault / "inside"

    done = _restore(panel, copy, target)

    assert (done["status"], done["reason"]) == ("failed", "target"), done
    assert not os.path.lexists(target)


def test_the_panel_says_when_no_allowed_folder_can_receive(
    vaults: Vaults,
    panel: Path,
    copy: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed = vaults.vault / "allowed"
    policy = tmp_path / "policy.yaml"
    policy.write_text(f"policy_version: 1\nallowed_write_roots: ['{allowed}']\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()
    _unresolvable(monkeypatch, vaults.vault)

    done = _restore(panel, copy, tmp_path / "elsewhere")

    assert (done["status"], done["reason"]) == ("failed", "target"), done
    assert done["params"]["confined"] is True
