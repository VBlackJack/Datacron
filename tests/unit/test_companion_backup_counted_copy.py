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
"""The copies of the Companion are recorded for the reminder, and the card says so."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from datacron.backup.counted_copy import CountedCopy, read_counted_copy
from datacron.backup.settings import (
    BackupProfile,
    backup_config_path,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.companion import api
from datacron.companion import emergency as panel_emergency
from datacron.companion import locked as panel_locked
from datacron.core.paths import extended_length_path

from .backup_vaults import Vaults, make_vaults
from .emergency_disks import Disks, copy_to, make_people, pretend
from .test_backup_commands import _configure, _private_backup_settings
from .test_backup_visibility import _companion_profile
from .test_companion_locked import _finished, _start, _words

__all__ = ["_private_backup_settings"]


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    make_people(made)
    made.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    made.write("_memory/alpha.md", "# Alpha\n\nsecond\n")
    return made


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    return _companion_profile(vaults, tmp_path)


@pytest.fixture
def stick(tmp_path: Path) -> Path:
    made = tmp_path / "stick"
    made.mkdir()
    return made.resolve()


@pytest.fixture(autouse=True)
def disks(monkeypatch: pytest.MonkeyPatch, stick: Path) -> Disks:
    return pretend(monkeypatch, removable=[stick])


def _locked_copy(panel: Path, tmp_path: Path) -> dict[str, Any]:
    place = tmp_path / "place"
    place.mkdir(exist_ok=True)
    _start(panel, place.resolve(), _words(panel))
    return _finished(panel)


def _emergency_copy(panel: Path, stick: Path) -> dict[str, Any]:
    return copy_to(panel, stick)


def _recorded(vaults: Vaults) -> CountedCopy | None:
    return read_counted_copy(profile_key(vaults.base), str(vaults.vault))


def _change(vaults: Vaults, **values: Any) -> None:
    def apply(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        for name, value in values.items():
            setattr(current, name, value)
        return current

    update_profile(profile_key(vaults.base), apply)


def _late_backup(vaults: Vaults, panel: Path, tmp_path: Path) -> None:
    """A backup that ran for real, then dated sixty days ago, with a delay of thirty."""
    _configure(vaults, tmp_path / "dest")
    asyncio.run(api.run_companion_backup({}, profile_path=panel))
    old = (datetime.now(UTC) - timedelta(days=60)).isoformat(timespec="seconds")
    _change(vaults, reminder_days=30, last_success=old, last_complete=old)


def _card(panel: Path) -> dict[str, Any]:
    view: dict[str, Any] = asyncio.run(api.get_companion_state(panel))["backup"]
    return view


@pytest.mark.parametrize("kind", ["emergency", "locked"])
def test_a_complete_copy_of_the_panel_covers_the_late_backup(
    vaults: Vaults, panel: Path, stick: Path, tmp_path: Path, kind: str
) -> None:
    _late_backup(vaults, panel, tmp_path)
    before = _card(panel)
    assert (before["late"], before["due"], before["copies_count"]) == (True, True, True)
    assert "covered" not in before
    settings = backup_config_path().read_bytes()

    job = _emergency_copy(panel, stick) if kind == "emergency" else _locked_copy(panel, tmp_path)

    assert (job["status"], job["missing_total"]) == ("done", 0)
    assert backup_config_path().read_bytes() == settings
    card = _card(panel)
    assert (card["state"], card["late"], card["due"]) == ("ok", False, False)
    assert card["covered"]["kind"] == kind


@pytest.mark.parametrize("kind", ["emergency", "locked"])
def test_a_record_that_cannot_be_written_leaves_the_copy_made(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    def broken(*_args: object, **_facts: object) -> None:
        raise OSError("full")

    module = panel_emergency if kind == "emergency" else panel_locked
    monkeypatch.setattr(module, "count_copy", broken)

    job = _emergency_copy(panel, stick) if kind == "emergency" else _locked_copy(panel, tmp_path)

    assert job["status"] == "done"
    assert _recorded(vaults) is None


def test_a_copy_of_an_emptied_memory_does_not_count(
    vaults: Vaults, panel: Path, stick: Path, tmp_path: Path
) -> None:
    _late_backup(vaults, panel, tmp_path)
    (profile,) = read_profiles()[0].values()
    assert str(vaults.base / "_memory") in profile.held_folders
    for path in (vaults.base / "_memory").rglob("*"):
        if path.is_file():
            path.unlink()

    assert _emergency_copy(panel, stick)["missing_total"] == 0

    assert _recorded(vaults) is None
    assert _card(panel)["late"] is True


def test_a_copy_with_a_damaged_journal_does_not_count(
    vaults: Vaults, panel: Path, stick: Path
) -> None:
    journal = vaults.base / ".datacron" / "oplog" / "operations.jsonl"
    journal.write_bytes(b"".join(journal.read_bytes().splitlines(keepends=True)[1:]))

    job = _emergency_copy(panel, stick)

    assert (job["status"], job["plain"], job["missing_total"]) == ("done", False, 0)
    assert _recorded(vaults) is None


def test_a_plain_copy_does_not_count(vaults: Vaults, panel: Path, stick: Path) -> None:
    (vaults.base / ".datacron" / "VAULT.yaml").unlink()

    assert _emergency_copy(panel, stick)["plain"] is True

    assert _recorded(vaults) is None


@pytest.mark.skipif(sys.platform != "win32", reason="such a name is ordinary elsewhere")
def test_a_file_put_beside_the_copy_is_one_of_its_files(
    vaults: Vaults, panel: Path, stick: Path, tmp_path: Path
) -> None:
    _late_backup(vaults, panel, tmp_path)
    folder = vaults.base / "_runbooks"
    folder.mkdir(exist_ok=True)
    # A name that ends with a space: the usual copy cannot take it.
    odd = extended_length_path(folder) / "note "
    odd.write_text("kept beside", encoding="utf-8")
    try:
        (profile,) = read_profiles()[0].values()
        _change(vaults, held_folders=[*profile.held_folders, str(folder)])

        job = _emergency_copy(panel, stick)
    finally:
        odd.unlink()

    assert (job["aside"], job["missing_total"]) == (1, 0)
    assert _recorded(vaults) is not None


def test_with_the_disk_away_nothing_is_normal(
    vaults: Vaults, panel: Path, stick: Path, tmp_path: Path
) -> None:
    _late_backup(vaults, panel, tmp_path)
    _change(vaults, destination=str(tmp_path / "unplugged" / "dest"))
    assert _card(panel)["away"]["normal"] is False
    _change(vaults, reminder_days=90)
    assert _card(panel)["away"]["normal"] is True
    _change(vaults, reminder_days=30)

    _emergency_copy(panel, stick)
    card = _card(panel)

    assert card["covered"]["kind"] == "emergency"
    assert (card["place"], card["away"]["normal"]) == ("absent", False)


def test_no_delay_chosen_and_the_hint_says_nothing_of_copies(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _late_backup(vaults, panel, tmp_path)
    for days in (None, 0):
        _change(vaults, reminder_days=days)
        assert _card(panel)["copies_count"] is False
