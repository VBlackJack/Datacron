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
"""The routes of the emergency copy: the disks, the job, its refusals and its cancel."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from datacron.backup import BackupError, destinations
from datacron.backup import emergency as copying
from datacron.backup.settings import (
    ArchiveRecord,
    BackupProfile,
    backup_config_path,
    hold_run_lock,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.companion import api, backups, destination, server
from datacron.companion import emergency as panel_emergency
from datacron.companion.folders import CompanionRefusalError
from datacron.core.config import reset_settings_cache
from datacron.core.durability import ReadOnlyModeError
from datacron.core.paths import extended_length_path
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults
from .emergency_disks import (
    JOB_SECONDS,
    Disks,
    call,
    copy_to,
    finished,
    make_people,
    only_folder,
    pretend,
)
from .test_backup_commands import _configure, _private_backup_settings
from .test_backup_visibility import _companion_profile

__all__ = ["_private_backup_settings"]


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    make_people(made)
    return made


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    return _companion_profile(vaults, tmp_path)


@pytest.fixture
def stick(tmp_path: Path) -> Path:
    made = tmp_path / "stick"
    made.mkdir()
    return made.resolve()


@pytest.fixture
def disks(monkeypatch: pytest.MonkeyPatch, stick: Path) -> Disks:
    return pretend(monkeypatch, removable=[stick])


@pytest.fixture
def held() -> Iterator[threading.Event]:
    released = threading.Event()
    yield released
    released.set()


def _disks(panel: Path) -> dict[str, Any]:
    return call(panel_emergency.list_emergency_disks, panel)


def _measure(panel: Path) -> dict[str, Any]:
    return call(panel_emergency.measure_emergency_copy, panel)


def _refused(panel: Path, disk: Path) -> CompanionRefusalError:
    with pytest.raises(CompanionRefusalError) as caught:
        call(panel_emergency.start_emergency_copy, panel, disk=str(disk))
    return caught.value


def _hold_the_copy(
    monkeypatch: pytest.MonkeyPatch, released: threading.Event, step: str = "preparing"
) -> threading.Event:
    """Keep the job where it is, after it entered ``step``; a job already running is not."""
    reached = threading.Event()
    real = panel_emergency._Job.step
    earlier = set(threading.enumerate())

    def stepped(job: Any, name: str) -> None:
        real(job, name)
        if name == step and job not in earlier and not reached.is_set():
            reached.set()
            released.wait(JOB_SECONDS * 2)

    monkeypatch.setattr(panel_emergency._Job, "step", stepped)
    return reached


# The disks


def test_the_hold_of_a_copy_ignores_a_job_of_an_earlier_case(
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    gate = threading.Event()
    earlier = _hold_the_copy(monkeypatch, gate)
    call(panel_emergency.start_emergency_copy, panel, disk=str(stick))
    assert earlier.wait(30)

    reached = _hold_the_copy(monkeypatch, held, "packing")
    held.set()
    gate.set()
    finished(panel)

    assert not reached.is_set()


def test_the_one_removable_disk_is_listed_by_its_name_and_already_chosen(
    panel: Path, stick: Path, disks: Disks
) -> None:
    disks.names[stick] = "SAUVEGARDE"

    listed = _disks(panel)

    (row,) = listed["disks"]
    assert row["label"].startswith("SAUVEGARDE")
    assert row["label"].endswith(f"({stick.drive})" if stick.drive else "SAUVEGARDE")
    assert row["free"] > 0
    assert (row["removable"], row["refused"]) == (True, "")
    assert (listed["chosen"], listed["looking"], listed["blocked"]) == (str(stick), False, "")
    assert len(listed["folders"]) == 2


@pytest.mark.parametrize(("locale", "word"), [("en", "USB stick"), ("fr", "Clé USB")])
def test_a_stick_without_a_name_is_called_a_stick(locale: str, word: str) -> None:
    assert destinations.disk_label("", "E:", removable=True, locale=locale) == f"{word} (E:)"


def test_two_sticks_are_not_chosen_for_the_person(
    panel: Path, stick: Path, disks: Disks, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    disks.removable.append(other)

    listed = _disks(panel)

    assert len(listed["disks"]) == 2
    assert listed["chosen"] is None


def test_an_inner_disk_is_listed_but_never_chosen_and_a_usb_one_can_be_taken(
    panel: Path, stick: Path, disks: Disks, tmp_path: Path
) -> None:
    inner = tmp_path / "inner"
    inner.mkdir()
    disks.removable.clear()
    disks.fixed.extend([inner, stick])
    disks.bus[stick] = 7  # USB
    disks.bus[inner] = 13  # MMC is the inner disk of small tablets

    listed = _disks(panel)

    assert [(row["id"], row["removable"]) for row in listed["disks"]] == [
        (str(stick), True),
        (str(inner), False),
    ]
    assert listed["chosen"] == str(stick)


def test_a_letter_that_is_not_a_disk_is_never_listed(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cloud = tmp_path / "cloud"
    cloud.mkdir()
    disks.removable.append(cloud)
    monkeypatch.setattr(destinations, "on_disk_volume", lambda drive: drive != cloud)

    assert [row["id"] for row in _disks(panel)["disks"]] == [str(stick)]


@pytest.mark.parametrize("reason", ["vault", "read_only", "policy"])
def test_a_disk_that_cannot_receive_says_why_and_is_refused_at_the_start(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    if reason == "vault":
        monkeypatch.setattr(destinations, "same_volume", lambda _first, _second: True)
    elif reason == "read_only":
        disks.flags = 0x00080000
    else:

        def refuse(_path: Path, _roots: object) -> None:
            raise BackupError("backup.error.outside_allowed_roots", path="", roots="")

        monkeypatch.setattr(destinations, "check_destination", refuse)

    listed = _disks(panel)
    refusal = _refused(panel, stick)

    assert (listed["disks"][0]["refused"], listed["chosen"]) == (reason, None)
    assert refusal.code == "disk_left"
    assert list(stick.iterdir()) == []


def test_a_slow_disk_does_not_hold_the_list_and_comes_with_the_next_look(
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
    tmp_path: Path,
) -> None:
    slow = tmp_path / "slow"
    slow.mkdir()
    disks.removable.append(slow)
    monkeypatch.setattr(panel_emergency, "_DISKS_SECONDS", 0.5)

    def name(root: Path) -> tuple[str, str, int]:
        if root == slow:
            held.wait(30)
        return "", "NTFS", 0

    monkeypatch.setattr(destinations, "volume_name", name)

    first = _disks(panel)
    held.set()
    second = _disks(panel)

    assert ([row["id"] for row in first["disks"]], first["looking"]) == ([str(stick)], True)
    assert (len(second["disks"]), second["looking"]) == (2, False)


def test_a_silent_disk_elsewhere_does_not_delay_the_start(
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
    tmp_path: Path,
) -> None:
    silent = tmp_path / "silent"
    silent.mkdir()
    disks.removable.append(silent)
    asked: list[Path] = []

    def name(root: Path) -> tuple[str, str, int]:
        asked.append(root)
        if root == silent:
            held.wait(30)
        return "", "NTFS", 0

    monkeypatch.setattr(destinations, "volume_name", name)

    assert copy_to(panel, stick)["status"] == "done"
    assert asked == [stick]


def test_outside_windows_the_mounted_disks_are_listed_and_no_network_folder(
    panel: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    for name in ("KEY", "share", "cloud", "empty"):
        (media / "anna" / name).mkdir(parents=True)
    person = media / "anna"
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")
    monkeypatch.setattr(destinations, "_MEDIA_ROOTS", (media,))
    monkeypatch.setattr(destinations, "_MANUAL_ROOT", tmp_path / "mnt")
    monkeypatch.setattr(
        destinations,
        "_mount_table",
        lambda: {
            str(person / "KEY"): ("vfat", False),
            str(person / "share"): ("cifs", False),
            str(person / "cloud"): ("fuse.rclone", False),
            str(person / "empty"): ("vfat", False),
        },
    )
    monkeypatch.setattr("os.path.ismount", lambda folder: Path(folder).name != "empty")

    listed = _disks(panel)

    assert [(row["label"], row["id"]) for row in listed["disks"]] == [("KEY", str(person / "KEY"))]
    assert listed["chosen"] == str(person / "KEY")


def test_the_proposals_of_the_regular_backup_name_the_disk_the_same_way(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destination, "_platform", lambda: "win32")
    monkeypatch.setattr(destination, "volume_name", lambda _root: ("SAUVEGARDE", "NTFS", 0))

    listed = asyncio.run(destination.list_backup_destinations({}, profile_path=panel))

    (row,) = [row for row in listed["rows"] if row["kind"] == "removable"]
    assert row["label"].startswith("SAUVEGARDE")


# What stops the copy before the start


def test_read_only_mode_refuses_the_copy_and_says_how_to_lift_it(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    listed = _disks(panel)
    with pytest.raises(ReadOnlyModeError):
        call(panel_emergency.start_emergency_copy, panel, disk=str(stick))

    assert (listed["blocked"], listed["disks"]) == ("read_only", [])
    assert listed["message"] == t("companion.errors.read_only_policy", locale="en")
    assert list(stick.iterdir()) == []


def test_a_damaged_profile_is_said_and_copies_nothing(
    panel: Path, stick: Path, disks: Disks
) -> None:
    panel.write_text("{not json", encoding="utf-8")

    listed = _disks(panel)

    assert listed["blocked"] == "profile_damaged"
    assert listed["message"]
    assert _refused(panel, stick).code == "profile_damaged"


def test_both_folders_missing_leaves_nothing_to_copy(
    vaults: Vaults, panel: Path, stick: Path, disks: Disks
) -> None:
    vaults.vault.rename(vaults.vault.with_name("elsewhere"))
    vaults.base.rename(vaults.base.with_name("elsewhere-too"))

    assert _disks(panel)["blocked"] == "folders_missing"
    assert _refused(panel, stick).code == "folders_missing"
    assert list(stick.iterdir()) == []


# The measure, a courtesy


def test_the_measure_counts_both_folders_and_says_no_duration_for_a_small_copy(
    panel: Path, stick: Path, disks: Disks
) -> None:
    measured = _measure(panel)

    assert measured["measured"] is True
    assert measured["files"] > 5
    assert measured["bytes"] > 0
    assert measured["minutes"] is None
    assert measured["temp"]["short"] is False
    assert measured["disks"] == [{"id": str(stick), "may_not_fit": "", "usual": None}]


def test_a_duration_is_said_only_above_a_minute() -> None:
    assert copying.minutes(100 * 1024**2) is None
    low, high = copying.minutes(2 * 1024**3) or (0, 0)
    assert 1 < low < high


def test_the_measure_says_when_the_copy_may_not_fit(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    disks.system = "FAT32"
    monkeypatch.setattr(panel_emergency, "_FAT_LIMIT", 10)
    fat = _measure(panel)["disks"][0]["may_not_fit"]
    monkeypatch.setattr(destinations, "_LOOKS", {})
    monkeypatch.setattr(panel_emergency, "measure", lambda *_folders: (3, 10**18))

    full = _measure(panel)

    assert (fat, full["disks"][0]["may_not_fit"]) == ("fat32", "space")
    assert full["temp"]["short"] is True


def test_a_measure_that_fails_blocks_nothing(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_folders: object) -> tuple[int, int]:
        raise OSError("bad sector")

    monkeypatch.setattr(panel_emergency, "measure", fail)

    measured = _measure(panel)

    assert (measured["measured"], measured["minutes"]) == (False, None)
    assert copy_to(panel, stick)["status"] == "done"


def _regular_backup(vaults: Vaults, panel: Path, stick: Path, *extra: str) -> ArchiveRecord:
    """Run one regular backup on the disk; return the record of its archive."""
    _configure(vaults, stick / "Datacron Backups", *extra)
    asyncio.run(api.run_companion_backup({}, profile_path=panel))
    (profile,) = read_profiles()[0].values()
    (record,) = profile.archives
    return record


def test_a_backup_whose_check_failed_is_not_offered(
    vaults: Vaults, panel: Path, stick: Path, disks: Disks
) -> None:
    _regular_backup(vaults, panel, stick, "--include-docs")
    (key,) = read_profiles()[0]

    def fail(profile: BackupProfile | None) -> BackupProfile:
        assert profile is not None
        for record in profile.archives:
            record.verified = False
        return profile

    update_profile(key, fail)

    assert _measure(panel)["disks"][0]["usual"] is None


def test_a_backup_this_panel_found_bad_is_not_offered(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _regular_backup(vaults, panel, stick, "--include-docs")
    monkeypatch.setattr(backups, "_FAILED", {record.path})

    assert _measure(panel)["disks"][0]["usual"] is None


def test_a_backup_without_the_notes_is_not_offered_once_the_settings_take_them(
    vaults: Vaults, panel: Path, stick: Path, disks: Disks
) -> None:
    record = _regular_backup(vaults, panel, stick)
    assert record.complete
    _configure(vaults, stick / "Datacron Backups", "--include-docs")

    assert _measure(panel)["disks"][0]["usual"] is None


@pytest.mark.parametrize(("limit", "opens"), [(259, True), (20, False)])
def test_a_regular_backup_already_on_the_disk_is_said_with_its_age(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    opens: bool,
) -> None:
    _configure(vaults, stick / "Datacron Backups", "--include-docs")
    asyncio.run(api.run_companion_backup({}, profile_path=panel))
    monkeypatch.setattr(copying, "MAX_ENTRY_NAME_BYTES", limit)

    usual = _measure(panel)["disks"][0]["usual"]

    assert usual["age_days"] == 0
    assert usual["opens_in_explorer"] is opens
    assert usual["name"].endswith("-full.zip")


# The job


def test_a_cancel_too_late_for_the_copy_does_not_stop_the_files_beside_it(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "\u00e9" * 130 + ".md" if sys.platform == "win32" else "Pourquoi ?.md"
    (vaults.vault / name).write_text("why\n", encoding="utf-8")
    answers: list[dict[str, Any]] = []
    real = panel_emergency._Job.sealed

    def sealed(job: Any) -> None:
        answers.append(call(panel_emergency.cancel_emergency_copy, panel))
        real(job)
        answers.append(call(panel_emergency.get_emergency_progress, panel))

    monkeypatch.setattr(panel_emergency._Job, "sealed", sealed)
    try:
        done = copy_to(panel, stick)
        folder = only_folder(stick)

        assert [row["stopping"] for row in answers] == [True, False]
        assert (done["status"], done["aside"], done["aside_stopped"]) == ("done", 1, False)
        assert (folder / copying.PLAIN_NAME).is_file()
    finally:
        os.unlink(extended_length_path(vaults.vault / name))


def test_a_cancel_that_races_the_seal_leaves_nothing_to_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = panel_emergency._Job(cast("Any", None))
    monkeypatch.setattr(panel_emergency, "_SLOT", panel_emergency._Slot(job=job))
    monkeypatch.setattr(job, "answer", lambda _locale: {})
    sealer = threading.Thread(target=job.sealed)
    real_set = job.stop.set

    def late_set() -> None:
        # The copy gets its final name between the decision and the event.
        sealer.start()
        sealer.join(0.5)
        real_set()

    monkeypatch.setattr(job.stop, "set", late_set)

    call(panel_emergency.cancel_emergency_copy, Path("no-profile.yaml"))
    sealer.join(JOB_SECONDS)

    assert job.final
    assert not job.stop.is_set()


def test_a_copy_is_done_and_changes_nothing_of_the_regular_backup(
    vaults: Vaults, panel: Path, stick: Path, disks: Disks, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "usual", "--include-docs")
    before = backup_config_path().read_bytes()
    (stick / "holiday.txt").write_text("mine", encoding="utf-8")

    done = copy_to(panel, stick)

    assert (done["status"], done["plain"], done["missing_total"]) == ("done", False, 0)
    assert done["text"] is True
    assert done["copied_files"] > 5
    assert done["size"] == (only_folder(stick) / done["archive"]).stat().st_size
    assert backup_config_path().read_bytes() == before
    assert (stick / "holiday.txt").read_text(encoding="utf-8") == "mine"
    assert not list(stick.rglob(destinations.MARKER_NAME))
    assert not list(stick.rglob("*.partial"))


def test_a_regular_backup_that_is_running_does_not_hold_the_copy(
    vaults: Vaults, panel: Path, stick: Path, disks: Disks
) -> None:
    with hold_run_lock(profile_key(vaults.base)):
        done = copy_to(panel, stick)

    assert (done["status"], done["plain"]) == ("done", False)


def test_a_second_start_is_refused_and_the_state_carries_the_job(
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    reached = _hold_the_copy(monkeypatch, held)
    started = call(panel_emergency.start_emergency_copy, panel, disk=str(stick))
    assert reached.wait(30)

    refusal = _refused(panel, stick)
    state = asyncio.run(api.get_companion_state(panel))
    closed = call(panel_emergency.close_emergency_copy, panel)
    held.set()
    done = finished(panel)
    gone = call(panel_emergency.close_emergency_copy, panel)

    assert (started["status"], started["can_stop"]) == ("running", True)
    assert refusal.code == "job_running"
    assert state["emergency"]["job"]["status"] == "running"
    assert closed["status"] == "running"
    assert done["status"] == "done"
    assert gone == {"status": "none"}
    assert asyncio.run(api.get_companion_state(panel))["emergency"] == {"job": None}


@pytest.mark.parametrize("step", ["preparing", "packing", "writing", "checking"])
def test_a_cancel_stops_the_copy_and_leaves_nothing(
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
    step: str,
) -> None:
    reached = _hold_the_copy(monkeypatch, held, step)
    call(panel_emergency.start_emergency_copy, panel, disk=str(stick))
    assert reached.wait(30)

    asked = call(panel_emergency.cancel_emergency_copy, panel)
    held.set()
    stopped = finished(panel)

    assert asked["stopping"] is True
    assert (stopped["status"], stopped["left"]) == ("stopped", "nothing")
    assert list(stick.iterdir()) == []


def test_a_cancel_stops_the_gathering_before_the_next_file(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    gathered: list[int] = []

    def first_file(job: Any, count: int) -> None:
        gathered.append(count)
        job.stop.set()

    monkeypatch.setattr(panel_emergency._Job, "files", first_file)

    stopped = copy_to(panel, stick)

    assert (stopped["status"], gathered) == ("stopped", [1])


def test_a_copy_that_has_its_final_name_is_not_stopped(
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    reached = _hold_the_copy(monkeypatch, held, "finishing")
    call(panel_emergency.start_emergency_copy, panel, disk=str(stick))
    assert reached.wait(30)

    asked = call(panel_emergency.cancel_emergency_copy, panel)
    held.set()

    assert (asked["can_stop"], asked["stopping"]) == (False, False)
    assert finished(panel)["status"] == "done"


@pytest.mark.parametrize(
    ("step", "stalled"),
    [("preparing", False), ("packing", False), ("writing", True), ("checking", True)],
)
def test_the_silence_of_the_disk_is_counted_only_while_it_is_used(
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
    step: str,
    stalled: bool,
) -> None:
    reached = _hold_the_copy(monkeypatch, held, step)
    call(panel_emergency.start_emergency_copy, panel, disk=str(stick))
    assert reached.wait(30)
    job = panel_emergency._SLOT.job
    assert job is not None
    job.moved -= 120

    answer = call(panel_emergency.get_emergency_progress, panel)

    assert (answer["status"], job.current) == ("running", step), answer
    # One second under what was taken off: the difference of two clock readings is not exact.
    assert (answer["stalled_seconds"] >= 119) is stalled, answer
    assert (answer["stalled_seconds"] == 0) is not stalled, answer


def test_the_computer_is_kept_awake_for_the_time_of_the_copy(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []
    monkeypatch.setattr(panel_emergency, "_keep_awake", asked.append)

    copy_to(panel, stick)

    assert asked == [True, False]


def test_the_progress_looks_at_no_disk(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_to(panel, stick)

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a disk was looked at")

    monkeypatch.setattr(panel_emergency, "disks_in_reach", forbidden)

    assert call(panel_emergency.get_emergency_progress, panel)["status"] == "done"
    assert asyncio.run(api.get_companion_state(panel))["emergency"]["job"]["status"] == "done"


def test_an_unforeseen_failure_is_never_read_as_done(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise KeyError("unforeseen")

    monkeypatch.setattr(panel_emergency, "make_copy", fail)

    failed = copy_to(panel, stick)

    assert (failed["status"], failed["reason"]) == ("failed", "other")
    assert failed["message"]


def test_no_route_of_the_copy_waits_for_another_action() -> None:
    routes = {*server._POST_ROUTES, *server._GET_ROUTES}
    emergency = {route for route in routes if route.startswith("/api/emergency/")}

    assert len(emergency) == 6
    assert not emergency & server._EXCLUSIVE_ROUTES


# What the page is told


def test_a_damaged_profile_is_said_in_plain_words_with_the_rest_apart(
    panel: Path, stick: Path, disks: Disks
) -> None:
    panel.write_text("{not json", encoding="utf-8")

    listed = _disks(panel)

    locale = api.companion_locale(panel)
    assert listed["message"] == t("companion.errors.emergency_profile_damaged", locale=locale)
    assert str(panel) not in listed["message"]
    assert str(panel) in listed["detail"]


@pytest.mark.parametrize(("number", "reason"), [(1117, "disk"), (0, "other")])
def test_a_failure_says_what_to_do_and_keeps_the_raw_error_apart(
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    reason: str,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        if number:
            raise copying.CopyFailedError("disk", left="nothing", detail="RAW ERROR TEXT")
        raise RuntimeError("RAW ERROR TEXT")

    monkeypatch.setattr(panel_emergency, "make_copy", fail)

    failed = copy_to(panel, stick)

    assert failed["reason"] == reason
    assert failed["message"] == t(f"companion.errors.emergency_fail_{reason}", locale="en")
    assert "RAW" not in failed["message"]
    assert "RAW ERROR TEXT" in failed["detail"]


def test_a_done_job_says_what_was_not_copied_and_what_the_system_can_check(
    vaults: Vaults, panel: Path, stick: Path, disks: Disks, tmp_path: Path
) -> None:
    done = copy_to(panel, stick)

    assert done["not_copied"] == []
    assert done["removable"] is True
    assert done["can_check"] is (sys.platform == "win32")


# Outside Windows, only what the system calls removable


def _linux(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mounted: dict[str, tuple[str, str]]
) -> None:
    """Pretend ``{folder: (device, "usb1" or "ata1")}`` are mounted, with their ``/sys``."""
    block = tmp_path / "sys-class-block"
    lines = []
    for folder, (name, bus) in mounted.items():
        disk = tmp_path / "devices" / bus / name
        (disk / f"{name}1").mkdir(parents=True)
        (disk / "removable").write_text("0\n", encoding="ascii")
        (disk / f"{name}1" / "partition").write_text("1\n", encoding="ascii")
        block.mkdir(exist_ok=True)
        lines.append(f"{tmp_path / 'dev' / (name + '1')} {folder} ext4 rw 0 0")
    mounts = tmp_path / "mounts"
    mounts.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")
    monkeypatch.setattr(destinations, "_PROC_MOUNTS", mounts)
    monkeypatch.setattr(
        destinations,
        "_sys_block",
        lambda name: tmp_path / "devices" / mounted_bus(name) / name[:-1] / name,
    )

    def mounted_bus(name: str) -> str:
        return next(bus for device, bus in mounted.values() if f"{device}1" == name)


@pytest.mark.parametrize(("bus", "removable"), [("usb1", True), ("ata1", False)])
def test_a_mounted_partition_is_removable_only_when_the_system_says_so(
    panel: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bus: str,
    removable: bool,
) -> None:
    mnt = tmp_path / "mnt"
    (mnt / "data").mkdir(parents=True)
    monkeypatch.setattr(destinations, "_MEDIA_ROOTS", (tmp_path / "media",))
    monkeypatch.setattr(destinations, "_MANUAL_ROOT", mnt)
    monkeypatch.setattr("os.path.ismount", lambda _folder: True)
    _linux(monkeypatch, tmp_path, {str(mnt / "data"): ("sda", bus)})

    listed = _disks(panel)

    assert [row["removable"] for row in listed["disks"]] == [removable]
    assert (listed["chosen"] is not None) is removable


def test_a_partition_the_system_says_nothing_of_is_not_chosen(
    panel: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mnt = tmp_path / "mnt"
    (mnt / "data").mkdir(parents=True)
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")
    monkeypatch.setattr(destinations, "_MEDIA_ROOTS", (tmp_path / "media",))
    monkeypatch.setattr(destinations, "_MANUAL_ROOT", mnt)
    monkeypatch.setattr(destinations, "_mount_table", lambda: {str(mnt / "data"): ("ext4", False)})
    monkeypatch.setattr(destinations, "_PROC_MOUNTS", tmp_path / "no-mounts")
    monkeypatch.setattr("os.path.ismount", lambda _folder: True)

    listed = _disks(panel)

    assert [row["removable"] for row in listed["disks"]] == [False]
    assert listed["chosen"] is None


@pytest.mark.parametrize(
    ("answer", "removable"),
    [
        ("   Protocol:   USB\n   Removable Media:   Removable\n", True),
        ("   Protocol:   SATA\n   Device Location:   Internal\n", False),
        ("   Protocol:   Disk Image\n   Device Location:   External\n", False),
        ("", None),
    ],
)
def test_what_diskutil_says_of_a_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: str, removable: bool | None
) -> None:
    async def run(*_command: str) -> str:
        return answer

    monkeypatch.setattr(destinations, "_platform", lambda: "darwin")
    monkeypatch.setattr(destinations, "_run_command", run)

    assert destinations._system_says_portable(tmp_path) is removable
