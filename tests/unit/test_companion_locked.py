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
"""The routes of the locked copy: places, folder, words, the job and its refusals."""

from __future__ import annotations

import gc
import json
import logging
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from datacron.backup import BackupError, destinations, locked_copy
from datacron.backup import emergency as copying
from datacron.backup.phrase import Phrase
from datacron.backup.words import new_words, read_words, sheet_number
from datacron.companion import api, destination, server
from datacron.companion import emergency as panel_emergency
from datacron.companion import locked as panel_locked
from datacron.companion import restore as panel_restore
from datacron.companion.folders import CompanionRefusalError
from datacron.core import paths
from datacron.core.config import reset_settings_cache
from datacron.core.durability import ReadOnlyModeError
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults
from .emergency_disks import JOB_SECONDS, Disks, call, make_people, pretend
from .test_audit_20261221_companion import _profile
from .test_backup_commands import _private_backup_settings
from .test_companion_destination import _lock_volume

__all__ = ["_private_backup_settings"]


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    make_people(made)
    return made


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    return _profile(
        tmp_path,
        vault_path=str(vaults.vault),
        memory_vault_path=str(vaults.memory or ""),
        ui_language="en",
    )


@pytest.fixture
def stick(tmp_path: Path) -> Path:
    made = tmp_path / "stick"
    made.mkdir()
    return made.resolve()


@pytest.fixture(autouse=True)
def disks(monkeypatch: pytest.MonkeyPatch, stick: Path) -> Disks:
    return pretend(monkeypatch, removable=[stick])


@pytest.fixture
def place(tmp_path: Path) -> Path:
    made = tmp_path / "place"
    made.mkdir()
    return made.resolve()


@pytest.fixture
def held() -> Iterator[threading.Event]:
    released = threading.Event()
    yield released
    released.set()


def _words(panel: Path) -> str:
    return " ".join(call(panel_locked.draw_locked_words, panel)["words"])


def _start(panel: Path, folder: Path | str, words: str) -> dict[str, Any]:
    return call(panel_locked.start_locked_copy, panel, folder=str(folder), words=words)


def _refused(panel: Path, folder: Path | str, words: str) -> CompanionRefusalError:
    with pytest.raises(CompanionRefusalError) as caught:
        _start(panel, folder, words)
    return caught.value


def _finished(panel: Path) -> dict[str, Any]:
    job = panel_emergency._SLOT.locked
    assert isinstance(job, panel_locked._Job)
    job.join(JOB_SECONDS)
    assert not job.is_alive()
    assert job.phrase is None
    assert panel_emergency.busy() == ""
    return call(panel_locked.get_locked_progress, panel)


def _folder(panel: Path, folder: str) -> dict[str, Any]:
    return call(panel_locked.judge_locked_folder, panel, folder=folder)


def _hold(monkeypatch: pytest.MonkeyPatch, released: threading.Event) -> threading.Event:
    reached = threading.Event()
    real = panel_locked._Job._make

    def make(job: panel_locked._Job) -> dict[str, Any]:
        reached.set()
        released.wait(JOB_SECONDS)
        return real(job)

    monkeypatch.setattr(panel_locked._Job, "_make", make)
    return reached


# Places and folder


def test_the_places_are_the_last_folder_the_disks_and_downloads(
    panel: Path, stick: Path, place: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    drive = tmp_path / "OneDrive"
    drive.mkdir()
    monkeypatch.setenv("OneDriveConsumer", str(drive))

    before = call(panel_locked.look_for_places, panel)

    assert [row["kind"] for row in before["places"]] == ["onedrive_personal", "disk", "computer"]
    assert before["places"][0]["path"] == str(drive.resolve() / panel_locked.SUBFOLDER)
    assert before["places"][1]["path"] == str(stick / panel_locked.SUBFOLDER)
    assert (before["refused"], before["looking"], before["blocked"]) == (None, False, "")
    assert before["example"].endswith(panel_locked.SUBFOLDER)

    _start(panel, place, _words(panel))
    assert _finished(panel)["status"] == "done"
    after = call(panel_locked.look_for_places, panel)

    assert after["places"][0]["kind"] == "last"
    assert after["places"][0]["path"] == str(place)
    assert after["job"]["status"] == "done"


@pytest.mark.parametrize("trouble", ["locked", "silent"])
def test_a_onedrive_that_cannot_be_read_hides_no_other_place(
    panel: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
    trouble: str,
) -> None:
    good, bad = tmp_path / "company", tmp_path / "volume" / "OneDrive"
    good.mkdir()
    bad.mkdir(parents=True)
    monkeypatch.setenv("OneDriveCommercial", str(good))
    monkeypatch.setenv("OneDriveConsumer", str(bad))
    monkeypatch.setattr(panel_locked, "_PLACES_SECONDS", 1.0)
    if trouble == "locked":
        _lock_volume(monkeypatch, bad)
    else:
        real = destinations.onedrive_accounts

        def silent(environ: dict[str, str]) -> list[destinations.Suggestion]:
            if str(bad) in environ.values():
                held.wait(30)
            return real(environ)

        monkeypatch.setattr(destinations, "onedrive_accounts", silent)

    listed = call(panel_locked.look_for_places, panel)

    kinds = [row["kind"] for row in listed["places"]]
    assert kinds == ["onedrive_company", "disk", "computer"]
    assert listed["looking"] is (trouble == "silent")


def test_a_place_that_cannot_be_judged_in_time_is_left_out(
    panel: Path, monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    monkeypatch.setattr(panel_locked, "_PLACES_SECONDS", 1.0)
    downloads = destinations.downloads_folder()
    real = destinations.check_destination

    def judge(path: Path, roots: list[Path]) -> None:
        if path == downloads:
            held.wait(30)
        real(path, roots)

    monkeypatch.setattr(destinations, "check_destination", judge)

    started = time.monotonic()
    listed = call(panel_locked.look_for_places, panel)

    assert time.monotonic() - started < 10
    assert [row["kind"] for row in listed["places"]] == ["disk"]
    assert listed["looking"] is True


@pytest.mark.parametrize("kind", ["onedrive_personal", "onedrive_company", "disk", ""])
def test_the_last_folder_is_said_as_the_place_it_is(
    panel: Path,
    stick: Path,
    place: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    for variable in ("OneDriveConsumer", "OneDriveCommercial"):
        (tmp_path / variable).mkdir()
        monkeypatch.setenv(variable, str(tmp_path / variable))
    before = call(panel_locked.look_for_places, panel)["places"]
    proposed = {row["kind"]: row for row in before}
    folder = Path(proposed[kind]["path"]) if kind else place
    _start(panel, folder, _words(panel))
    assert _finished(panel)["status"] == "done"

    after = call(panel_locked.look_for_places, panel)["places"]

    said = proposed[kind]["label"] if kind else ""
    assert (after[0]["kind"], after[0]["path"], after[0]["same"]) == ("last", str(folder), said)
    assert after[0]["label"] == t(
        "companion.locked.place_last", locale="en", path=said or str(folder)
    )
    assert all("same" not in row for row in after[1:])


def test_places_the_organization_refuses_are_counted(
    panel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_path: Path, _roots: object) -> None:
        raise BackupError("backup.error.outside_allowed_roots", path="", roots="")

    monkeypatch.setattr(destinations, "check_destination", refuse)

    listed = call(panel_locked.look_for_places, panel)

    assert listed["places"] == []
    assert listed["refused"]["count"] == 2  # the disk and Downloads


def test_a_refused_place_that_is_also_the_last_folder_is_counted_once(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposed = call(panel_locked.look_for_places, panel)["places"]
    folder = next(Path(row["path"]) for row in proposed if row["kind"] == "disk")
    _start(panel, folder, _words(panel))
    assert _finished(panel)["status"] == "done"

    def refuse(_path: Path, _roots: object) -> None:
        raise BackupError("backup.error.outside_allowed_roots", path="", roots="")

    monkeypatch.setattr(destinations, "check_destination", refuse)

    listed = call(panel_locked.look_for_places, panel)

    assert listed["places"] == []
    assert listed["refused"]["count"] == 2  # the disk and Downloads


def test_a_slow_disk_says_that_the_look_goes_on(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    monkeypatch.setattr(panel_locked, "_PLACES_SECONDS", 0.3)

    def slow(root: Path) -> tuple[str, str, int]:
        held.wait(30)
        return "", "NTFS", 0

    monkeypatch.setattr(destinations, "volume_name", slow)

    listed = call(panel_locked.look_for_places, panel)

    assert listed["looking"] is True
    assert [row["kind"] for row in listed["places"]] == ["computer"]


@pytest.mark.parametrize("blocked", ["no_vault", "folders_missing", "profile_damaged"])
def test_a_blocked_panel_says_why_everywhere(
    panel: Path, place: Path, tmp_path: Path, blocked: str, vaults: Vaults
) -> None:
    if blocked == "no_vault":
        (tmp_path / "bare").mkdir()
        panel = _profile(tmp_path / "bare", vault_path="", ui_language="en")
    elif blocked == "folders_missing":
        (tmp_path / "gone").mkdir()
        panel = _profile(tmp_path / "gone", vault_path=str(tmp_path / "nowhere"), ui_language="en")
    else:
        panel.write_text("{", encoding="utf-8")

    listed = call(panel_locked.look_for_places, panel)
    folder = _folder(panel, str(place))
    refusal = _refused(panel, place, "amande")
    with pytest.raises(CompanionRefusalError) as measured:
        call(panel_locked.measure_locked_copy, panel, folder=str(place))

    assert (listed["blocked"], listed["places"]) == (blocked, [])
    assert listed["message"]
    assert (folder["state"], folder["code"]) == ("refused", blocked)
    assert (refusal.code, refusal.http_status, measured.value.code) == (blocked, 409, blocked)


def test_read_only_mode_refuses_the_start(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    with pytest.raises(ReadOnlyModeError):
        _start(panel, place, "amande")

    assert call(panel_locked.look_for_places, panel)["blocked"] == "read_only"


def test_a_folder_that_can_receive_is_ready_or_missing(panel: Path, place: Path) -> None:
    ready = _folder(panel, f'"{place}"')
    missing = _folder(panel, str(place / "new"))

    assert (ready["state"], ready["folder"], ready["code"]) == ("ready", str(place), "")
    assert (ready["online"], ready["fat32"], ready["readable"]) == ("maybe", False, [])
    assert (missing["state"], missing["folder"]) == ("missing", str(place / "new"))
    assert not (place / "new").exists()


@pytest.mark.parametrize(
    "code",
    [
        "destination_empty",
        "relative_path",
        "not_folder",
        "parent_missing",
        "not_mounted",
        "inside_vault",
        "outside_allowed_roots",
        "folder_absent",
        "folder_silent",
    ],
)
def test_every_refusal_of_a_folder_has_its_code_and_sentence(
    panel: Path,
    place: Path,
    vaults: Vaults,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
    code: str,
) -> None:
    typed = str(place / code)
    if code == "destination_empty":
        typed = "  "
    elif code == "relative_path":
        typed = "onedrive"
    elif code == "not_folder":
        (place / code).write_text("x", encoding="utf-8")
    elif code == "parent_missing":
        typed = str(place / "a" / "b")
    elif code == "not_mounted":
        monkeypatch.setattr(destination, "off_system_disk", lambda _folder: False)
    elif code == "inside_vault":
        typed = str(vaults.vault / "copies")
    elif code == "outside_allowed_roots":

        def refuse(path: Path, _roots: object) -> None:
            raise BackupError("backup.error.outside_allowed_roots", path=str(path), roots="R")

        monkeypatch.setattr(destination, "check_destination", refuse)
    elif code == "folder_absent":

        def broken(*_args: object) -> None:
            raise OSError("locked volume")

        monkeypatch.setattr(destination, "check_destination", broken)
    else:
        monkeypatch.setattr(destination, "ASKED_LOOK_SECONDS", 0.2)

        def slow(*_args: object) -> None:
            held.wait(30)
            raise ValueError("released")

        monkeypatch.setattr(destination, "judged_folder", slow)

    judged = _folder(panel, typed)
    refusal = _refused(panel, typed, _words(panel))

    assert (judged["state"], judged["code"]) == ("refused", code)
    assert judged["message"] == str(refusal)
    assert "companion." not in judged["message"]
    assert (refusal.code, refusal.http_status) == (code, 400)
    if code == "folder_absent":
        assert judged["message"] == t(
            "companion.errors.locked_folder_absent", locale="en", path=typed
        )
    assert panel_emergency.busy() == ""


def test_what_is_readable_at_the_same_place_is_said(
    panel: Path, stick: Path, vaults: Vaults
) -> None:
    emergency_copy = stick / "Datacron 2026-12-01"
    emergency_copy.mkdir()
    (emergency_copy / "Datacron-copy.zip").write_bytes(b"PK")

    judged = _folder(panel, str(stick / "mine"))

    assert judged["readable"] == [{"path": str(emergency_copy), "what": "backups"}]


def test_notes_in_the_same_online_account_are_said(
    panel: Path, tmp_path: Path, vaults: Vaults, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OneDriveConsumer", str(tmp_path / "source"))

    judged = _folder(panel, str(tmp_path / "source" / "copies"))

    assert judged["online"] == "yes"
    assert {row["what"] for row in judged["readable"]} == {"notes"}
    assert str(vaults.vault) in {row["path"] for row in judged["readable"]}


def _destination(monkeypatch: pytest.MonkeyPatch, folder: str) -> None:
    profiles = {"other": SimpleNamespace(destination=folder)}
    monkeypatch.setattr(panel_locked, "read_profiles", lambda: (profiles, None))


def test_a_backup_folder_that_does_not_answer_never_refuses_the_folder(
    panel: Path,
    stick: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    away = str(tmp_path / "away")
    _destination(monkeypatch, away)
    monkeypatch.setattr(panel_locked, "_READABLE_SECONDS", 0.3)
    monkeypatch.setattr(destination, "ASKED_LOOK_SECONDS", 5.0)
    real = paths.is_within

    def is_within(path: Path, root: Path) -> bool:
        if str(path) == away:
            held.wait(30)
        return real(path, root)

    monkeypatch.setattr(panel_locked, "is_within", is_within)

    judged = _folder(panel, str(stick / "mine"))
    _start(panel, stick / "mine", _words(panel))

    assert (judged["state"], judged["readable"]) == ("missing", [])
    assert _finished(panel)["status"] == "done"


def test_a_backup_folder_on_a_share_is_never_resolved(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _destination(monkeypatch, "//nas/backups")
    real = paths.is_within
    asked: list[str] = []

    def is_within(path: Path, root: Path) -> bool:
        asked.append(str(path))
        return real(path, root)

    monkeypatch.setattr(panel_locked, "is_within", is_within)

    assert _folder(panel, str(stick / "mine"))["readable"] == []
    assert not [path for path in asked if "nas" in path]


def test_downloads_keeps_its_kind_once_a_copy_was_put_there(panel: Path) -> None:
    downloads = destinations.downloads_folder()
    downloads.mkdir(parents=True, exist_ok=True)
    _start(panel, downloads.resolve(), _words(panel))
    assert _finished(panel)["status"] == "done"

    places = call(panel_locked.look_for_places, panel)["places"]

    assert places[0]["kind"] == "computer"
    assert places[0]["path"] == str(downloads.resolve())
    assert [row["kind"] for row in places].count("computer") == 1


# The room


def test_the_measure_on_the_volume_of_the_temporary_folder(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apart = call(panel_locked.measure_locked_copy, panel, folder=str(place))
    monkeypatch.setattr(destinations, "same_volume", lambda _a, _b: True)
    monkeypatch.setattr(destinations, "check_destination", lambda _a, _b: None)
    together = call(panel_locked.measure_locked_copy, panel, folder=str(place))

    assert apart["measured"]
    assert apart["files"] > 0
    assert apart["computer"]["needed"] == 2 * apart["bytes"]
    assert apart["place"]["needed"] == apart["bytes"]
    assert together["computer"]["needed"] == 3 * together["bytes"]
    assert together["place"] is None


def test_a_start_does_not_judge_the_room_from_the_uncompressed_sizes(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def short(_path: Path, needed: int, _measured: bool) -> dict[str, Any]:
        return {"needed": needed, "free": 0, "short": True}

    def never(*_args: object) -> None:
        raise AssertionError("the folders are not walked before the job")

    monkeypatch.setattr(panel_locked, "_room", short)
    monkeypatch.setattr(panel_locked, "measure", never)

    _start(panel, place, _words(panel))

    assert _finished(panel)["status"] == "done"


def test_a_start_on_a_place_with_no_room_at_all_is_refused(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(panel_locked, "_free", lambda _path: 0)

    refusal = _refused(panel, place, _words(panel))

    assert (refusal.code, refusal.http_status, refusal.extra["where"]) == ("full", 409, "place")
    assert str(refusal) == t("companion.errors.locked_fail_full_place", locale="en")
    assert list(place.iterdir()) == []


def test_a_copy_too_large_for_a_fat32_disk_is_said_by_the_job(
    panel: Path, stick: Path, disks: Disks, monkeypatch: pytest.MonkeyPatch
) -> None:
    disks.system = "FAT32"
    monkeypatch.setattr(copying, "_FAT_LIMIT", 10)

    assert _folder(panel, str(stick))["fat32"] is True
    _start(panel, stick, _words(panel))
    failed = _finished(panel)

    assert (failed["status"], failed["reason"]) == ("failed", "fat32")


# Words


def test_new_words_are_eight_and_never_of_the_last_sheet(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = call(panel_locked.draw_locked_words, panel)
    assert len(drawn["words"]) == 8
    assert drawn["sheet"] == sheet_number(read_words(" ".join(drawn["words"])))
    _start(panel, place, " ".join(drawn["words"]))
    assert _finished(panel)["sheet"] == drawn["sheet"]
    again = [Phrase(" ".join(drawn["words"]))]
    monkeypatch.setattr(
        panel_locked, "new_words", lambda lang: again.pop() if again else new_words(lang)
    )

    assert call(panel_locked.draw_locked_words, panel)["sheet"] != drawn["sheet"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda words: "", "empty"),
        (lambda words: f"qqqq {words.split(' ', 1)[1]}", "unknown"),
        (lambda words: words.rsplit(" ", 1)[0], "missing"),
        (lambda words: f"{words} {words.split()[0]}", "extra"),
        (lambda words: None, "order"),
    ],
)
def test_the_check_and_the_start_say_what_is_wrong(
    panel: Path, place: Path, change: Any, problem: str
) -> None:
    words = _words(panel)
    typed = change(words)
    if typed is None:  # two words swapped, until the check byte differs
        parts = words.split()
        for index in range(1, 8):
            swapped = [*parts]
            swapped[0], swapped[index] = swapped[index], swapped[0]
            typed = " ".join(swapped)
            if not call(panel_locked.check_locked_words, panel, words=typed)["ok"]:
                break

    checked = call(panel_locked.check_locked_words, panel, words=typed)
    refusal = _refused(panel, place, typed)

    assert (checked["ok"], checked["problem"]) == (False, problem)
    assert set(checked) == {"ok", "problem", "position", "count", "word", "near"}
    assert (refusal.code, refusal.http_status, refusal.extra["problem"]) == ("words", 400, problem)
    assert panel_emergency._SLOT.locked is None


def test_good_words_give_their_sheet(panel: Path) -> None:
    words = _words(panel)

    checked = call(panel_locked.check_locked_words, panel, words=words.upper())

    assert checked == {"ok": True, "sheet": sheet_number(Phrase(words))}


# The job


def test_a_copy_is_made_and_remembered(panel: Path, place: Path, vaults: Vaults) -> None:
    words = _words(panel)

    started = _start(panel, place / "copies", words)
    done = _finished(panel)

    assert (started["kind"], started["folder"]) == ("locked", str(place / "copies"))
    assert (done["status"], done["online"], done["can_stop"]) == ("done", "maybe", False)
    assert done["sheet"] == sheet_number(Phrase(words))
    assert (place / "copies" / done["name"]).stat().st_size == done["size"]
    assert done["copied_files"] > 0
    assert (done["missing_total"], done["text"]) == (0, True)
    state = panel_locked.state("en", vaults.base)
    assert state["last"]["folder"] == str(place / "copies")
    assert state["last"]["sheet"] == done["sheet"]
    assert call(panel_locked.close_locked_copy, panel) == {"status": "none"}
    assert panel_locked.state("en", vaults.base)["job"] is None


def test_a_done_job_and_the_state_say_the_same_date(
    panel: Path, place: Path, vaults: Vaults
) -> None:
    _start(panel, place, _words(panel))
    done = _finished(panel)

    assert done["date"] == panel_locked.state("en", vaults.base)["last"]["date"]


def test_the_state_of_the_panel_carries_the_locked_copy(panel: Path, place: Path) -> None:
    import asyncio

    _start(panel, place, _words(panel))
    done = _finished(panel)

    state = asyncio.run(api.get_companion_state(panel))

    assert state["locked"]["job"]["name"] == done["name"]
    assert state["locked"]["last"]["sheet"] == done["sheet"]


def test_one_job_at_a_time(
    panel: Path, place: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    reached = _hold(monkeypatch, held)
    words = _words(panel)
    _start(panel, place, words)
    assert reached.wait(30)

    own = _refused(panel, place, words)
    with pytest.raises(CompanionRefusalError) as copy:
        call(panel_emergency.start_emergency_copy, panel, disk=str(stick))
    with pytest.raises(CompanionRefusalError) as restore:
        call(panel_restore.start_restore, panel, archive="x", target="y")
    assert call(panel_locked.close_locked_copy, panel)["status"] == "running"
    held.set()
    _finished(panel)

    assert (own.code, own.http_status) == ("job_running", 409)
    assert (copy.value.code, restore.value.code) == ("locked_running", "locked_running")
    assert str(copy.value) == str(restore.value)


@pytest.mark.parametrize(
    ("running", "code"), [("job", "copy_running"), ("restore", "restore_running")]
)
def test_another_job_is_named(panel: Path, place: Path, running: str, code: str) -> None:
    class Busy:
        status = "running"

    setattr(panel_emergency._SLOT, running, Busy())

    refusal = _refused(panel, place, _words(panel))

    assert (refusal.code, refusal.http_status) == (code, 409)


def test_a_cancel_stops_the_copy_and_frees_the_slot(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    reached = _hold(monkeypatch, held)
    _start(panel, place / "new", _words(panel))
    assert reached.wait(30)

    stopping = call(panel_locked.cancel_locked_copy, panel)
    held.set()
    stopped = _finished(panel)

    assert stopping["stopping"] is True
    assert (stopped["status"], stopped["left"]) == ("stopped", "nothing")
    assert not (place / "new").exists()


def test_a_place_that_stops_answering_is_said_stalled(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    monkeypatch.setattr(panel_emergency, "_STALLED_AFTER_SECONDS", 0.0)
    reached = threading.Event()
    real = panel_locked._Job.step

    def step(job: panel_locked._Job, name: str) -> None:
        real(job, name)
        if name == "writing":
            job.moved -= 60
            reached.set()
            held.wait(JOB_SECONDS)

    monkeypatch.setattr(panel_locked._Job, "step", step)
    _start(panel, place, _words(panel))
    assert reached.wait(30)

    running = call(panel_locked.get_locked_progress, panel)
    held.set()
    _finished(panel)

    assert running["stalled_seconds"] >= 60
    assert running["step"] == "writing"


@pytest.mark.parametrize(
    ("reason", "where"),
    [
        ("protected", ""),
        ("denied", ""),
        ("full", "place"),
        ("full", "computer"),
        ("fat32", "place"),
        ("gone", ""),
        ("differs", ""),
        ("disk", ""),
        ("no_folder", ""),
        ("refused", ""),
        ("other", ""),
    ],
)
def test_every_reason_of_a_failed_job(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch, reason: str, where: str
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise copying.CopyFailedError(
            reason, left="nothing", detail="d", needed=5, free=1, where=where
        )

    monkeypatch.setattr(panel_locked, "make_locked_copy", fail)
    _start(panel, place, _words(panel))

    failed = _finished(panel)

    name = f"{reason}_{where}" if reason == "full" else reason
    assert failed["message"] == t(f"companion.errors.locked_fail_{name}", locale="en")
    assert "companion." not in failed["message"]
    assert (failed["status"], failed["reason"], failed["where"]) == ("failed", reason, where)
    assert (failed["needed"], failed["free"], failed["left"], failed["detail"]) == (
        5,
        1,
        "nothing",
        "d",
    )


def test_an_unforeseen_failure_ends_the_job_and_may_leave_a_part(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(panel_locked, "make_locked_copy", fail)
    _start(panel, place, _words(panel))

    failed = _finished(panel)

    assert (failed["reason"], failed["left"]) == ("other", "partial")


def test_a_copy_that_cannot_be_remembered_is_still_made(
    panel: Path, place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise ValueError("no")

    monkeypatch.setattr(panel_locked, "remember", fail)
    _start(panel, place, _words(panel))

    assert _finished(panel)["status"] == "done"


# Secrecy


def _reachable(start: object) -> str:
    """Every text reachable from ``start`` through containers and instance attributes."""
    seen: set[int] = set()
    texts: list[str] = []
    pending = [start]
    while pending:
        item = pending.pop()
        if id(item) in seen or isinstance(item, type) or callable(item):
            continue
        seen.add(id(item))
        if isinstance(item, str):
            texts.append(item)
        elif isinstance(item, Phrase):
            texts.append(item.text)
        else:
            pending.extend(gc.get_referents(item))
    return "\n".join(texts)


@pytest.mark.parametrize("outcome", ["done", "failed"])
def test_the_words_stay_nowhere(
    panel: Path,
    place: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outcome: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    words = _words(panel)
    if outcome == "failed":

        def fail(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr(locked_copy, "export_archive", fail)
    _start(panel, place, words)
    job = _finished(panel)
    state = panel_locked.state("en", None)

    assert job["status"] == outcome
    said = "\n".join(
        [json.dumps(job), json.dumps(state), caplog.text, _reachable(panel_emergency._SLOT)]
    )
    files = b"".join(
        path.read_bytes() for path in tmp_path.rglob("*") if path.is_file() and path != panel
    )
    for start in range(7):
        pair = " ".join(words.split()[start : start + 2])
        assert pair not in said
        assert pair.encode() not in files
    assert "boom" in said or outcome == "done"


def test_a_request_body_is_never_logged(
    panel: Path, place: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client

    caplog.set_level(logging.DEBUG)
    words = _words(panel)
    made, _url, token = server.create_companion_server(profile_path=panel)
    thread = threading.Thread(target=made.serve_forever, daemon=True)
    thread.start()

    def post(path: str, raw: bytes) -> tuple[int, str]:
        connection = http.client.HTTPConnection("127.0.0.1", made.server_address[1], timeout=60)
        connection.request("POST", path, raw, {server.TOKEN_HEADER_NAME: token})
        answer = connection.getresponse()
        return answer.status, answer.read().decode()

    def crash(*_args: object) -> None:
        raise RuntimeError("boom")

    try:
        body = json.dumps({"folder": str(place), "words": words}).encode()
        broken = post("/api/locked/start", body[:-1])
        monkeypatch.setattr(panel_locked, "_judged", crash)
        crashed = post("/api/locked/start", body)
        monkeypatch.setattr(panel_restore, "_refuse_bad_words", crash)
        crashed_restore = post("/api/restore/start", body)
    finally:
        made.shutdown()
        made.server_close()

    assert (broken[0], crashed[0], crashed_restore[0]) == (400, 500, 500)
    for said in (caplog.text, broken[1], crashed[1], crashed_restore[1]):
        assert words.split()[0] + " " + words.split()[1] not in said


def test_the_look_and_the_done_job_name_the_folders_only_read(
    vaults: Vaults, place: Path, tmp_path: Path
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    panel = _profile(
        tmp_path,
        vault_path=str(vaults.vault),
        memory_vault_path=str(vaults.memory or ""),
        extra_read_vaults={"ref": str(reference)},
        ui_language="en",
    )

    looked = call(panel_locked.look_for_places, panel)
    _start(panel, place, _words(panel))
    done = _finished(panel)

    assert [Path(path) for path in looked["not_copied"]] == [reference.resolve()]
    assert done["not_copied"] == looked["not_copied"]


def test_a_done_job_says_whether_it_is_of_the_notes_folders_in_use(
    panel: Path, place: Path, vaults: Vaults, tmp_path: Path
) -> None:
    _start(panel, place, _words(panel))
    done = _finished(panel)

    assert done["current"] is True
    assert panel_locked.state("en", vaults.base)["job"]["current"] is True
    assert call(panel_locked.look_for_places, panel)["job"]["current"] is True

    other = make_vaults(tmp_path / "other", dual=True)
    _profile(
        tmp_path,
        vault_path=str(other.vault),
        memory_vault_path=str(other.memory or ""),
        ui_language="en",
    )

    assert call(panel_locked.get_locked_progress, panel)["current"] is False
    assert panel_locked.state("en", other.base)["job"]["current"] is False
    assert call(panel_locked.look_for_places, panel)["job"]["current"] is False
