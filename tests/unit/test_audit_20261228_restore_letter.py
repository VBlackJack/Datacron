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
"""The letter of a restore target is judged before anything touches the drive."""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path, PureWindowsPath

import pytest

from datacron.backup import BackupError, destinations
from datacron.backup import restore as restoring
from datacron.core.config import Settings

from .test_backup_commands import _private_backup_settings
from .test_online_folders import _CLOUD_DEVICE, _DISK_DEVICE, _letters

__all__ = ["_private_backup_settings"]

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="drive letters")

_IO_DEVICE_ERROR = 1117
# Nothing is ever read on it: every look at it is replaced.
_CLOUD_LETTER = "Q:"


class _AcceptedError(Exception):
    """The targets passed the first look: the archive is about to be read."""


@pytest.fixture(autouse=True)
def _archive_never_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(*_args: object, **_kwargs: object) -> None:
        raise _AcceptedError

    monkeypatch.setattr(destinations, "_LOOKS", {})
    monkeypatch.setattr(restoring, "verify_archive", read)


def _cloud(monkeypatch: pytest.MonkeyPatch, letter: str) -> list[str]:
    """Make only ``letter`` a cloud drive that answers no look, and return the looks."""
    _letters(monkeypatch, _CLOUD_DEVICE)
    monkeypatch.setattr(
        destinations,
        "_query_device",
        lambda asked: _CLOUD_DEVICE if asked == letter.upper() else _DISK_DEVICE,
    )
    looks: list[str] = []
    real = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        full = os.path.abspath(path).removeprefix("\\\\?\\")
        if PureWindowsPath(full).drive.upper() == letter.upper():
            looks.append(str(path))
            raise OSError(errno.EIO, "I/O device error", str(path), _IO_DEVICE_ERROR)
        return real(path, strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    return looks


def _import(tmp_path: Path, vault: Path, memory: Path | None = None) -> None:
    restoring.import_archive(tmp_path / "copy.zip", vault, memory, Settings())


def _refused(tmp_path: Path, vault: Path, memory: Path | None = None) -> BackupError:
    with pytest.raises(BackupError) as caught:
        _import(tmp_path, vault, memory)
    return caught.value


@pytest.mark.parametrize("which", ["vault", "memory"])
@pytest.mark.parametrize(
    "typed",
    [
        f"{_CLOUD_LETTER}\\new",
        f"{_CLOUD_LETTER}\\plain\\..\\new",
        f"{_CLOUD_LETTER}new",
        f"\\\\?\\{_CLOUD_LETTER}\\new",
    ],
    ids=["plain", "two dots", "drive relative", "extended prefix"],
)
def test_the_letter_is_refused_before_the_drive_is_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: str, which: str
) -> None:
    looks = _cloud(monkeypatch, _CLOUD_LETTER)
    target, other = Path(typed), tmp_path / "stays"
    vault, memory = (target, other) if which == "vault" else (other, target)

    error = _refused(tmp_path, vault, memory)

    assert error.key == "backup.error.target_unknown_drive"
    assert error.params == {
        "path": str(target).removeprefix("\\\\?\\"),
        "drive": f"{_CLOUD_LETTER}\\",
    }
    assert looks == []


def test_a_relative_path_on_the_letter_of_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    looks = _cloud(monkeypatch, tmp_path.drive)

    error = _refused(tmp_path, Path("new"))

    assert error.key == "backup.error.target_unknown_drive"
    assert error.params["path"] == "new"
    assert looks == []


def test_a_cloud_letter_with_a_known_folder_names_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = _cloud(monkeypatch, _CLOUD_LETTER)

    error = _refused(tmp_path, Path(f"{_CLOUD_LETTER}\\My Drive\\new"))

    assert error.key == "backup.error.target_online"
    assert error.params["online"] == f"{_CLOUD_LETTER}\\My Drive"
    assert looks == []


def test_a_share_letter_that_resolves_to_its_server_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _letters(monkeypatch, r"\Device\LanmanRedirector\;Q:0\server\share")
    shared = [Path(f"{_CLOUD_LETTER}\\")]
    monkeypatch.setattr(destinations, "_drives_of_type", lambda _kind: shared)
    real = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        if path.drive.upper() == _CLOUD_LETTER:
            return Path(r"\\server\share\new")
        return real(path, strict)

    monkeypatch.setattr(Path, "resolve", resolve)

    with pytest.raises(_AcceptedError):
        _import(tmp_path, Path(f"{_CLOUD_LETTER}\\new"))


def test_a_link_to_the_cloud_letter_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cloud(monkeypatch, _CLOUD_LETTER)
    link = tmp_path.resolve() / "shortcut"
    failing = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        if path == link:
            return Path(f"{_CLOUD_LETTER}\\new")
        return failing(path, strict)

    monkeypatch.setattr(Path, "resolve", resolve)

    error = _refused(tmp_path, link)

    assert error.key == "backup.error.target_unknown_drive"
    assert error.params["path"] == str(link)
