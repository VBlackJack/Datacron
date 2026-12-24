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
"""A destination that may be away: the look at it and the disks proposed for it.

No real drive is looked at: the letters, their devices and their failures are stood in for.
"""

from __future__ import annotations

import errno
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from datacron.backup import destinations
from datacron.backup.settings import BackupProfile
from datacron.companion import backups

# What Windows answers for a volume locked by BitLocker, as Python 3.11 shows it.
_LOCKED_WINERROR = -2144272384
_SECONDS = 10.0
# A limit that a look which never answers is given up after.
_SHORT_SECONDS = 0.05


def _locked(path: object) -> OSError:
    return OSError(errno.EINVAL, "This drive is locked", str(path), _LOCKED_WINERROR)


def _lock_volume(monkeypatch: pytest.MonkeyPatch, volume: Path) -> None:
    """Make ``os.stat`` and ``os.path.realpath`` raise for everything on ``volume``."""
    for owner, name in ((os, "stat"), (os.path, "realpath")):
        real = getattr(owner, name)

        def guarded(path: Any, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            if isinstance(path, str | os.PathLike) and str(path).startswith(str(volume)):
                raise _locked(path)
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(owner, name, guarded)


@pytest.fixture
def stuck() -> Iterator[Callable[[], None]]:
    """A call that does not return before the test ends."""
    released = threading.Event()

    def wait() -> None:
        released.wait(_SECONDS)

    yield wait
    released.set()


@pytest.fixture(autouse=True)
def _no_look_left_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(destinations, "_LOOKS", {})


def _look(folder: Path, identifier: str, seconds: float = _SECONDS) -> str:
    """The card's look at its destination, in words."""
    profile = BackupProfile(
        vault_root="v", memory_root=None, destination=str(folder), destination_id=identifier
    )
    prepared = backups.begin_destination_look(profile)(time.monotonic() + seconds).prepared
    if prepared is None:
        return "unknown"
    return "ready" if prepared else "absent"


# The look at a folder


def test_a_prepared_folder_is_ready(tmp_path: Path) -> None:
    identifier = destinations.mark_destination(tmp_path / "dest")

    assert _look(tmp_path / "dest", identifier) == "ready"


@pytest.mark.parametrize("what", ["missing", "file", "unmarked", "other"])
def test_a_folder_that_is_not_the_prepared_one_is_absent(tmp_path: Path, what: str) -> None:
    folder = tmp_path / "dest"
    identifier = "0" * 32
    if what == "file":
        folder.write_text("x", encoding="utf-8")
    elif what == "unmarked":
        folder.mkdir()
    elif what == "other":
        destinations.mark_destination(folder)

    assert _look(folder, identifier) == "absent"
    assert what == "other" or not (folder / destinations.MARKER_NAME).exists()


def test_a_locked_volume_is_absent_and_never_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "disk" / "dest"
    identifier = destinations.mark_destination(folder)
    _lock_volume(monkeypatch, tmp_path / "disk")
    # What the run meets today: both calls raise rather than answer no.
    with pytest.raises(OSError, match="locked"):
        folder.is_dir()
    with pytest.raises(OSError, match="locked"):
        folder.resolve()

    assert _look(folder, identifier) == "absent"


def test_a_look_without_an_answer_is_unknown_and_holds_one_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stuck: Callable[[], None]
) -> None:
    asked: list[Path] = []

    def silent(folder: Path, _identifier: str) -> None:
        asked.append(folder)
        stuck()

    monkeypatch.setattr(backups, "require_marked", silent)

    answers = [_look(tmp_path, "0" * 32, _SHORT_SECONDS) for _ in range(3)]

    assert answers == ["unknown"] * 3
    assert asked == [tmp_path]


def test_a_later_look_asks_again(tmp_path: Path) -> None:
    folder = tmp_path / "dest"
    identifier = destinations.mark_destination(folder)
    marker = folder / destinations.MARKER_NAME
    written = marker.read_bytes()
    marker.unlink()
    assert _look(folder, identifier) == "absent"

    marker.write_bytes(written)

    assert _look(folder, identifier) == "ready"


# The device behind a letter


@pytest.mark.parametrize(
    ("device", "real"),
    [
        (r"\Device\HarddiskVolume3", True),
        (r"\Device\HarddiskVolume12", True),
        (r"\Device\{64D2A1B0-0000-0000-0000-000000000000}", False),
        (r"\Device\LanmanRedirector\;P:0000\server\share", False),
        (r"\??\C:\Users\someone\folder", False),
        (r"\Device\HarddiskVolumeShadowCopy1", False),
        (r"\Device\CdRom0", False),
        (None, False),
    ],
)
def test_only_a_volume_of_a_disk_counts_as_a_disk(
    monkeypatch: pytest.MonkeyPatch, device: str | None, real: bool
) -> None:
    asked: list[str] = []

    def query(letter: str) -> str | None:
        asked.append(letter)
        return device

    monkeypatch.setattr(destinations, "_query_device", query)

    assert destinations.on_disk_volume(Path("p:\\Datacron Backups")) is real
    assert asked == ["P:"]


@pytest.mark.parametrize("path", [r"\\server\share\backups", "/media/disk", "backups"])
def test_a_path_without_a_letter_is_on_no_disk_volume(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(destinations, "_query_device", lambda _letter: pytest.fail("asked"))

    assert not destinations.on_disk_volume(Path(path))


@pytest.mark.skipif(sys.platform != "win32", reason="drive letters exist on Windows only")
def test_windows_names_the_volume_of_the_system_drive() -> None:
    root = Path(f"{os.environ['SYSTEMDRIVE']}\\")

    assert destinations.on_disk_volume(root)


@pytest.mark.skipif(sys.platform == "win32", reason="elsewhere no drive is listed")
def test_elsewhere_no_disk_is_listed() -> None:
    assert destinations.removable_drives() == []
    assert not destinations.on_disk_volume(Path("/"))


# The proposals of the panel


def _drives(
    monkeypatch: pytest.MonkeyPatch,
    fixed: list[Path],
    removable: list[Path],
    *,
    not_volumes: tuple[Path, ...] = (),
) -> None:
    monkeypatch.setattr(destinations, "fixed_drives", lambda: fixed)
    monkeypatch.setattr(destinations, "removable_drives", lambda: removable)
    monkeypatch.setattr(destinations, "on_disk_volume", lambda drive: drive not in not_volumes)
    # Every stand-in drive is one folder of one disk: none holds the vault by its number.
    monkeypatch.setattr(destinations, "same_volume", lambda drive, root: root == drive / "vault")


def _proposed(
    roots: list[Path], seconds: float = _SECONDS, **environ: str
) -> list[tuple[str, Path]]:
    found = destinations.panel_suggestions(roots, seconds=seconds, environ=environ)
    return [(item.kind, item.path) for item in found]


def _folders(tmp_path: Path, *names: str) -> list[Path]:
    made = [tmp_path / name for name in names]
    for folder in made:
        folder.mkdir()
    return made


def test_a_letter_that_is_not_a_volume_is_never_proposed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk, cloud, stick, mounted, account = _folders(
        tmp_path, "disk", "cloud", "stick", "mounted", "OneDrive"
    )
    _drives(monkeypatch, [disk, cloud], [stick, mounted], not_volumes=(cloud, mounted))

    found = _proposed([], OneDrive=str(account))

    assert found == [
        ("onedrive", account.resolve() / "Datacron Backups"),
        ("drive", disk / "Datacron Backups"),
        ("removable", stick / "Datacron Backups"),
    ]


def test_a_disk_that_is_not_there_or_holds_the_vault_is_not_proposed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder, locked, stick = _folders(tmp_path, "holder", "locked", "stick")
    reader = tmp_path / "empty reader"
    _drives(monkeypatch, [holder, locked], [reader, stick])
    _lock_volume(monkeypatch, locked)

    assert _proposed([holder / "vault"]) == [("removable", stick / "Datacron Backups")]


def test_a_disk_that_does_not_answer_holds_no_other_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stuck: Callable[[], None]
) -> None:
    hung, disk, account = _folders(tmp_path, "hung", "disk", "OneDrive")
    _drives(monkeypatch, [hung, disk], [])

    def is_dir(path: Path) -> bool:
        if path == hung:
            stuck()
        return os.path.isdir(path)

    monkeypatch.setattr(Path, "is_dir", is_dir)

    # Long enough for the disk that answers, and short for the one that does not.
    found = _proposed([], 1.0, OneDrive=str(account))

    assert [kind for kind, _path in found] == ["onedrive", "drive"]


def test_an_account_on_a_locked_disk_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    company, personal = _folders(tmp_path, "company", "personal")
    _drives(monkeypatch, [], [])
    _lock_volume(monkeypatch, company)

    found = _proposed([], OneDriveCommercial=str(company), OneDriveConsumer=str(personal))

    assert found == [("onedrive_personal", personal.resolve() / "Datacron Backups")]


def test_the_list_of_the_command_takes_no_removable_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (stick,) = _folders(tmp_path, "stick")
    _drives(monkeypatch, [], [stick])

    assert destinations.suggestions([], environ={}) == []


# Folders that a sync client uploads


@pytest.mark.parametrize(
    "path",
    [
        "/Users/someone/Library/CloudStorage/Dropbox/backups",
        "/Users/someone/Library/Mobile Documents/com~apple~CloudDocs/backups",
        "/Users/someone/library/cloudstorage",
    ],
)
def test_the_panel_knows_more_synced_folders_than_the_command(path: str) -> None:
    assert destinations.is_synced_for_panel(Path(path), environ={})
    assert not destinations.is_synced(Path(path), environ={})


@pytest.mark.parametrize(
    ("path", "synced"),
    [
        ("/Users/someone/OneDrive - Acme/backups", True),
        ("/Users/someone/Library/backups", False),
        ("/Users/someone/CloudStorage/Library/backups", False),
        ("/Users/someone/Mobile Documents/backups", False),
    ],
)
def test_the_panel_keeps_the_rule_of_the_command(path: str, synced: bool) -> None:
    assert destinations.is_synced_for_panel(Path(path), environ={}) is synced
