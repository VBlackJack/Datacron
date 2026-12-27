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
"""The private files of a backup, what a killed run left, and the macOS instructions."""

from __future__ import annotations

import os
import re
import stat
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from datacron import cli_backup
from datacron.backup import destinations as destinations_module
from datacron.backup import leftovers, locked_copy
from datacron.backup.settings import ENV_BACKUP_CONFIG, backup_config_path
from datacron.cli import app

from .backup_vaults import make_vaults

_PRIVATE_FILE = 0o600
_PRIVATE_FOLDER = 0o700
_CLOUD_TAG = 0x9000601A
_REPARSE_ATTRIBUTE = 0x400
_posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


@pytest.fixture(autouse=True)
def _private_backup_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations_module, "fixed_drives", list)


@pytest.fixture
def chmods(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Record the rights asked for: Windows keeps none of them, so only the call shows."""
    asked: list[tuple[str, int]] = []
    real = os.chmod

    def record(path: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        asked.append((Path(path).name, mode))
        real(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", record)
    return asked


def _run_a_backup(tmp_path: Path) -> Path:
    vaults = make_vaults(tmp_path / "source", dual=True)
    vaults.write("_memory/alpha.md", "# Alpha\n")
    flags = ["--vault", str(vaults.vault), "--memory-vault", str(vaults.base)]
    destination = tmp_path / "destination"
    # A synced destination is what makes the complete copies stay on this computer.
    configure = ["configure", "--destination", str(destination), "--synced"]
    configure.append("--acknowledge-cleartext")
    for command in (configure, ["run"]):
        done = CliRunner().invoke(app, ["backup", *command, *flags])
        assert done.exit_code == 0, done.output
    return destination


def _local_archives() -> list[Path]:
    return list(backup_config_path().parent.rglob("*.zip"))


def _remember(tmp_path: Path) -> Path:
    result: Any = SimpleNamespace(created=datetime.now(UTC), path=tmp_path / "copy.zip", sheet=1)
    locked_copy.remember(tmp_path, result)
    return backup_config_path().with_name("locked-copies.json")


def test_new_private_files_are_asked_to_be_private(
    tmp_path: Path, chmods: list[tuple[str, int]]
) -> None:
    destination = _run_a_backup(tmp_path)
    _remember(tmp_path)

    (archive,) = _local_archives()
    (light,) = destination.glob("*.zip")
    assert (archive.name, _PRIVATE_FILE) in chmods
    # What the person chose keeps the rights of this computer.
    assert (light.name, _PRIVATE_FILE) not in chmods
    assert ("backup.json", _PRIVATE_FILE) in chmods
    assert ("locked-copies.json", _PRIVATE_FILE) in chmods


def test_an_existing_file_keeps_its_rights(tmp_path: Path, chmods: list[tuple[str, int]]) -> None:
    _remember(tmp_path)
    chmods.clear()

    _remember(tmp_path)

    assert ("locked-copies.json", _PRIVATE_FILE) not in chmods


@_posix_only
def test_the_local_backups_and_the_settings_are_private(tmp_path: Path) -> None:
    destination = _run_a_backup(tmp_path)
    remembered = _remember(tmp_path)

    (archive,) = _local_archives()
    assert stat.S_IMODE(archive.stat().st_mode) == _PRIVATE_FILE
    assert stat.S_IMODE(archive.parent.stat().st_mode) == _PRIVATE_FOLDER
    assert stat.S_IMODE(backup_config_path().stat().st_mode) == _PRIVATE_FILE
    assert stat.S_IMODE(remembered.stat().st_mode) == _PRIVATE_FILE
    # What the person chose keeps the rights of this computer.
    (light,) = destination.glob("*.zip")
    assert stat.S_IMODE(light.stat().st_mode) != _PRIVATE_FILE


def test_the_last_locked_copy_is_flushed_before_it_replaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flushed: list[int] = []
    real = os.fsync

    def record(descriptor: int) -> None:
        flushed.append(descriptor)
        real(descriptor)

    monkeypatch.setattr(os, "fsync", record)

    assert _remember(tmp_path).is_file()
    assert flushed


class _Cloud:
    """An entry as OneDrive tags one: a reparse point that redirects nowhere."""

    def __init__(self, entry: os.DirEntry[str]) -> None:
        self.name, self.path = entry.name, entry.path
        self._entry = entry

    def stat(self, *, follow_symlinks: bool = True) -> Any:
        real = self._entry.stat(follow_symlinks=follow_symlinks)
        return SimpleNamespace(
            st_mode=real.st_mode,
            st_mtime=real.st_mtime,
            st_file_attributes=_REPARSE_ATTRIBUTE,
            st_reparse_tag=_CLOUD_TAG,
        )


def test_a_leftover_that_the_cloud_tagged_is_still_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = tmp_path / "left.partial"
    left.write_bytes(b"half")
    real = os.scandir

    @contextmanager
    def tagged(folder: Any) -> Iterator[list[_Cloud]]:
        with real(folder) as entries:
            yield [_Cloud(entry) for entry in entries]

    monkeypatch.setattr(os, "scandir", tagged)
    later = time.time() + 2 * leftovers.STALE_AFTER_SECONDS

    leftovers.remove_leftovers(tmp_path, re.compile(r"left\.partial"), now=later)

    monkeypatch.setattr(os, "scandir", real)
    assert not left.exists()


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_the_macos_message_gives_the_whole_load_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    _run_a_backup(tmp_path)
    monkeypatch.setattr(cli_backup, "_platform", lambda: "darwin")

    monkeypatch.setenv("DATACRON_LANG", locale)

    done = CliRunner().invoke(app, ["backup", "schedule"], env={"COLUMNS": "200"})

    assert done.exit_code == 0, done.output
    assert "launchctl load ~/Library/LaunchAgents/datacron.backup.plist" in done.output
