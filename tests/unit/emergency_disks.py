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
"""Pretended disks and the routes of the emergency copy, shared by its tests."""

from __future__ import annotations

import asyncio
import errno
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from datacron.backup import destinations
from datacron.backup import emergency as copying
from datacron.companion import emergency as panel_emergency

from .backup_vaults import Vaults

JOB_SECONDS = 60.0


@dataclass
class Disks:
    """What the pretended system answers about its disks."""

    removable: list[Path] = field(default_factory=list)
    fixed: list[Path] = field(default_factory=list)
    names: dict[Path, str] = field(default_factory=dict)
    system: str = "NTFS"
    flags: int = 0
    bus: dict[Path, int] = field(default_factory=dict)


def pretend(monkeypatch: pytest.MonkeyPatch, *, removable: list[Path]) -> Disks:
    """Make folders stand for disks: no real disk of the computer is listed."""
    disks = Disks(removable=list(removable))
    monkeypatch.setattr(destinations, "_LOOKS", {})
    monkeypatch.setattr(destinations, "_platform", lambda: "win32")
    monkeypatch.setattr(destinations, "removable_drives", lambda: list(disks.removable))
    monkeypatch.setattr(destinations, "fixed_drives", lambda: list(disks.fixed))
    monkeypatch.setattr(destinations, "on_disk_volume", lambda _drive: True)
    monkeypatch.setattr(destinations, "same_volume", lambda _first, _second: False)
    monkeypatch.setattr(
        destinations,
        "volume_name",
        lambda root: (disks.names.get(root, ""), disks.system, disks.flags),
    )
    monkeypatch.setattr(destinations, "_bus_type", lambda root: disks.bus.get(root, 0))
    monkeypatch.setattr(panel_emergency, "_SLOT", panel_emergency._Slot())
    monkeypatch.setattr(panel_emergency, "_keep_awake", lambda _awake: None)
    return disks


def call(route: Callable[..., Any], panel: Path, **payload: object) -> dict[str, Any]:
    answer: dict[str, Any] = asyncio.run(route(payload, profile_path=panel))
    return answer


def finished(panel: Path) -> dict[str, Any]:
    """Wait for the job of the panel and return its answer."""
    job = panel_emergency._SLOT.job
    assert job is not None
    job.join(JOB_SECONDS)
    assert not job.is_alive()
    return call(panel_emergency.get_emergency_progress, panel)


def copy_to(panel: Path, disk: Path) -> dict[str, Any]:
    call(panel_emergency.start_emergency_copy, panel, disk=str(disk))
    return finished(panel)


def readable(folder: Path, name: str) -> dict[str, bytes]:
    """Return every entry of a ZIP of the disk, each read in full."""
    with zipfile.ZipFile(folder / name) as archive:
        return {entry: archive.read(entry) for entry in archive.namelist()}


def only_folder(disk: Path) -> Path:
    (folder,) = [path for path in disk.iterdir() if path.name.startswith("Datacron 2")]
    return folder


def windows_error(number: int, code: int = errno.EINVAL) -> OSError:
    """What Windows answers, on any system."""
    error = OSError(code, "refused by the pretended disk")
    object.__setattr__(error, "winerror", number)  # the attribute is declared for Windows only
    return error


def fail_writes(monkeypatch: pytest.MonkeyPatch, disk: Path, failure: Callable[[], None]) -> None:
    """Run ``failure`` where a file of the archive or plain ZIP is created on ``disk``."""
    real = Path.open

    def guarded(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        ours = path.name.startswith(".Datacron-") and copying.INSTALLER_NAME not in path.name
        if mode == "xb" and ours and str(disk) in str(path):
            failure()
        return real(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)


def wait_until(condition: Callable[[], bool], seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def make_people(vaults: Vaults) -> None:
    """Notes of a club: accents, a photo, a git history, a file of the documents."""
    vaults.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    vaults.write("_memory/alpha.md", "# Alpha\n\nsecond\n")
    (vaults.vault / "Adhérents.md").write_text("Élodie, 06 00 00 00 00\n", encoding="utf-8")
    (vaults.vault / "photo.jpg").write_bytes(b"\xff\xd8not really a photo")
    repository = vaults.vault / "projet" / ".git"
    (repository / "objects").mkdir(parents=True)
    (repository / "refs").mkdir()
    (repository / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repository / "config").write_text("[core]\n", encoding="utf-8")
