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
"""Choosing from the panel where the backups go, and backing up to a disk that may be away."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest

from datacron import doctor
from datacron.backup import BackupError, destinations, runner
from datacron.backup.archive import write_archive
from datacron.backup.settings import (
    ArchiveRecord,
    BackupProfile,
    backup_config_path,
    hold_run_lock,
    local_backups_dir,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.companion import api, backups, destination
from datacron.companion import server as server_module
from datacron.companion.folders import CompanionRefusalError
from datacron.core.config import reset_settings_cache
from datacron.core.durability import ReadOnlyModeError
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults
from .test_backup_commands import _configure, _private_backup_settings, _profile, vaults
from .test_backup_visibility import _companion_profile

__all__ = ["_private_backup_settings", "vaults"]

# What Windows answers for a volume locked by BitLocker, as Python 3.11 shows it.
_LOCKED_WINERROR = -2144272384
_SECONDS = 10.0


@pytest.fixture(autouse=True)
def _no_real_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(destinations, "_LOOKS", {})
    monkeypatch.setattr(destinations, "fixed_drives", list)
    monkeypatch.setattr(destinations, "removable_drives", list)


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    return _companion_profile(vaults, tmp_path)


@pytest.fixture
def stuck() -> Iterator[Callable[..., None]]:
    """A call that does not return before the test ends."""
    released = threading.Event()

    def wait(*_args: object) -> None:
        released.wait(_SECONDS)

    yield wait
    released.set()


def _lock_volume(monkeypatch: pytest.MonkeyPatch, volume: Path) -> None:
    """Make ``os.stat`` and ``os.path.realpath`` raise for everything on ``volume``."""
    for owner, name in ((os, "stat"), (os.path, "realpath")):
        real = getattr(owner, name)

        def guarded(path: Any, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            if isinstance(path, str | os.PathLike) and str(path).startswith(str(volume)):
                raise OSError(errno.EINVAL, "This drive is locked", str(path), _LOCKED_WINERROR)
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(owner, name, guarded)


def _check(panel: Path, folder: object, **answers: object) -> dict[str, Any]:
    payload = {"destination": str(folder), **answers}
    return asyncio.run(destination.check_backup_destination(payload, profile_path=panel))


def _save(panel: Path, review: dict[str, Any], **answers: object) -> dict[str, Any]:
    payload = {
        "destination": review["folder"],
        "answered_for": review["folder"],
        "uploads": review["uploads"],
        "settings_hash": review["settings_hash"],
        "review": review["review"],
        **answers,
    }
    return asyncio.run(destination.save_backup_destination(payload, profile_path=panel))


def _answered(panel: Path, folder: Path, *, uploads: bool) -> dict[str, Any]:
    return _check(panel, folder, answered_for=str(folder), uploads=uploads)


def _refused(call: Callable[[], object]) -> CompanionRefusalError:
    with pytest.raises(CompanionRefusalError) as caught:
        call()
    return caught.value


def _back_up(panel: Path) -> dict[str, Any]:
    return asyncio.run(api.run_companion_backup({}, profile_path=panel))


def _card(panel: Path) -> dict[str, Any]:
    view: dict[str, Any] = asyncio.run(api.get_companion_state(panel))["backup"]
    return view


def _join_looks() -> None:
    """Wait for the looks of a page load, however late each one reached its folder."""
    going = [held[0] for held in destinations._LOOKS.values()]
    going += [held[0] for held in backups._LOOKING.values()]
    for thread in going:
        thread.join(_SECONDS)


def _without_times(profile: BackupProfile) -> BackupProfile:
    return replace(profile, configured_at=None, destination_id="")


# The check


def test_the_check_says_what_would_be_saved_and_writes_nothing(panel: Path, tmp_path: Path) -> None:
    folder = tmp_path / "new"

    review = _check(panel, folder)

    assert review["folder"] == str(folder.resolve())
    assert (review["exists"], review["question"], review["uploads"]) == (False, True, None)
    assert (review["synced"], review["git"], review["secrets"]) == (False, None, None)
    assert review["files"] > 0
    assert review["bytes"] > 0
    assert not folder.exists()
    assert not backup_config_path().exists()


@pytest.mark.parametrize(
    ("typed", "code"),
    [("", "destination_empty"), ("onedrive", "relative_path"), ("some/folder", "relative_path")],
)
def test_a_folder_that_is_not_a_full_path_is_refused(panel: Path, typed: str, code: str) -> None:
    refusal = _refused(lambda: _check(panel, typed))

    assert (refusal.code, refusal.field) == (code, "destination")


def test_a_folder_that_cannot_receive_backups_is_refused(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    (tmp_path / "file").write_text("x", encoding="utf-8")

    inside = _refused(lambda: _check(panel, vaults.vault / "backups"))
    a_file = _refused(lambda: _check(panel, tmp_path / "file"))
    deep = _refused(lambda: _check(panel, tmp_path / "mistyped" / "2026" / "backups"))

    assert (inside.code, inside.field) == ("inside_vault", "destination")
    assert a_file.code == "not_folder"
    assert deep.code == "parent_missing"
    assert deep.path == str((tmp_path / "mistyped").resolve())
    assert not (tmp_path / "mistyped").exists()


def test_an_empty_mount_point_is_refused(
    panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destination, "off_system_disk", lambda _folder: False)

    refusal = _refused(lambda: _check(panel, tmp_path / "mount"))

    assert refusal.code == "not_mounted"


def test_the_enterprise_policy_refuses_a_folder_in_words(
    panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: Path, _roots: object) -> None:
        raise BackupError("backup.error.outside_allowed_roots", path=str(path), roots="R:\\allowed")

    monkeypatch.setattr(destination, "check_destination", refuse)

    refusal = _refused(lambda: _check(panel, tmp_path / "out"))

    assert refusal.code == "outside_allowed_roots"
    assert "R:\\allowed" in str(refusal)
    assert "allowed_write_roots" not in str(refusal)


def test_a_folder_that_never_answers_is_said_silent(
    panel: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stuck: Callable[..., None],
) -> None:
    monkeypatch.setattr(destination, "_examine", stuck)
    monkeypatch.setattr(destination, "ASKED_LOOK_SECONDS", 0.05)

    refusal = _refused(lambda: _check(panel, tmp_path / "slow"))

    assert refusal.code == "folder_silent"


def test_a_locked_volume_is_a_folder_that_is_not_there_for_the_check(
    panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = tmp_path / "disk"
    disk.mkdir()
    _lock_volume(monkeypatch, disk)

    refusal = _refused(lambda: _check(panel, disk / "backups"))

    assert (refusal.code, refusal.field) == ("folder_absent", "destination")


def test_an_answer_counts_for_its_own_folder_only(panel: Path, tmp_path: Path) -> None:
    first, second = (tmp_path / "first").resolve(), (tmp_path / "second").resolve()
    _answered(panel, first, uploads=True)

    # Two proposals pressed in a row: the answer of the first comes with the second.
    review = _check(panel, second, answered_for=str(first), uploads=True)
    refusal = _refused(
        lambda: _save(panel, review, answered_for=str(first), uploads=True, accept=True)
    )

    assert (review["uploads"], review["synced"]) == (None, False)
    assert refusal.code == "answer_required"
    assert not second.exists()


def test_a_synced_folder_is_never_reviewed_without_the_git_fact(
    panel: Path, tmp_path: Path
) -> None:
    review = _answered(panel, (tmp_path / "cloud").resolve(), uploads=True)

    assert review["synced"] is True
    assert review["git"] is False
    assert isinstance(review["secrets"], int)
    assert review["needs_yes"] is True
    assert review["light"] is True
    assert review["local_folder"]


# The save


def test_the_save_stores_what_the_command_stores(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "chosen").resolve()
    _configure(vaults, folder, "--yes")
    by_command = _profile()
    backup_config_path().unlink()
    shutil.rmtree(folder)

    saved = _save(panel, _answered(panel, folder, uploads=False))

    assert saved["status"] == "saved"
    # The panel adds one thing: the reminder of a first choice, said in its review.
    assert (by_command.reminder_days, _profile().reminder_days) == (None, 30)
    assert _without_times(replace(_profile(), reminder_days=None)) == _without_times(by_command)
    assert _back_up(panel)["status"] == "done"


def test_a_synced_folder_needs_the_yes_and_gets_it_for_the_git_histories(
    panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "cloud").resolve()
    review = _answered(panel, folder, uploads=True)

    refusal = _refused(lambda: _save(panel, review))

    assert (refusal.code, refusal.field) == ("yes_required", "accept")
    assert not folder.exists()
    assert not backup_config_path().exists()

    _save(panel, review, accept=True)
    stored = _profile()

    assert (stored.synced, stored.cleartext_acknowledged, stored.git_acknowledged) == (
        True,
        True,
        True,
    )


def test_a_folder_declared_synced_is_not_lowered_without_an_answer_for_it(
    panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "cloud").resolve()
    _save(panel, _answered(panel, folder, uploads=True), accept=True)

    silent = _check(panel, folder, answered_for=str(tmp_path / "other"), uploads=False)
    said = _answered(panel, folder, uploads=False)

    assert silent["synced"] is True
    assert said["synced"] is False


def test_a_save_after_another_change_of_the_settings_is_refused(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "chosen").resolve()
    review = _answered(panel, folder, uploads=False)
    _configure(vaults, tmp_path / "elsewhere")

    refusal = _refused(lambda: _save(panel, review))

    assert (refusal.code, refusal.http_status) == ("backup_settings_changed", 409)
    assert not folder.exists()


def test_a_save_of_other_facts_than_the_reviewed_ones_is_refused(
    panel: Path, tmp_path: Path
) -> None:
    review = _answered(panel, (tmp_path / "chosen").resolve(), uploads=False)

    refusal = _refused(lambda: _save(panel, review, uploads=True, accept=True))

    assert refusal.code == "choice_changed"


def test_a_save_whose_folder_is_refused_leaves_the_settings_as_they_were(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "former")
    before = backup_config_path().read_bytes()
    review = _answered(panel, (tmp_path / "chosen").resolve(), uploads=False)

    def refuse(folder: Path) -> str:
        raise PermissionError(errno.EACCES, "refused", str(folder))

    monkeypatch.setattr(destination, "mark_destination", refuse)

    refusal = _refused(lambda: _save(panel, review))

    assert (refusal.code, refusal.field) == ("folder_refused", "destination")
    assert backup_config_path().read_bytes() == before


def test_a_change_of_folder_waits_for_the_running_backup(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "former")
    review = _answered(panel, (tmp_path / "chosen").resolve(), uploads=False)

    with hold_run_lock(profile_key(vaults.base)):
        refusal = _refused(lambda: _save(panel, review))

    assert (refusal.code, refusal.http_status) == ("busy", 409)
    assert not (tmp_path / "chosen").exists()


def test_the_former_archives_are_named_and_kept(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    former = (tmp_path / "former").resolve()
    _configure(vaults, former)
    _back_up(panel)

    review = _answered(panel, (tmp_path / "chosen").resolve(), uploads=False)
    saved = _save(panel, review)

    assert review["left_behind"] == {"count": 1, "folder": str(former)}
    assert saved["left_behind"] == review["left_behind"]
    assert list(former.glob("datacron-*.zip"))


def test_the_same_folder_under_another_path_is_said_to_be_the_same(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    former = (tmp_path / "former").resolve()
    _configure(vaults, former)
    _back_up(panel)
    moved = former.rename(tmp_path / "letter").resolve()

    review = _answered(panel, moved, uploads=False)

    assert (review["moved"], review["left_behind"]) == (True, None)


@pytest.mark.parametrize("handler", ["check_backup_destination", "save_backup_destination"])
def test_read_only_mode_refuses_a_choice(
    panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    with pytest.raises(ReadOnlyModeError):
        asyncio.run(
            getattr(destination, handler)({"destination": str(tmp_path)}, profile_path=panel)
        )


# The proposals


def test_only_a_volume_of_a_disk_is_proposed(
    panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, cloud = tmp_path / "real", tmp_path / "cloud-drive"
    for folder in (real, cloud):
        folder.mkdir()
    monkeypatch.setattr(destination, "_platform", lambda: "win32")
    monkeypatch.setattr(destinations, "removable_drives", lambda: [real, cloud])
    monkeypatch.setattr(destinations, "on_disk_volume", lambda drive: drive == real)
    monkeypatch.setattr(destinations, "same_volume", lambda _path, _other: False)

    listed = asyncio.run(destination.list_backup_destinations(profile_path=panel))

    assert [row["path"] for row in listed["rows"]] == [str(real / "Datacron Backups")]
    assert listed["rows"][0]["kind"] == "removable"
    assert (listed["look_again"], listed["current"]) == (True, None)


def test_outside_windows_only_the_field_is_offered(
    panel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destination, "_platform", lambda: "linux")

    listed = asyncio.run(destination.list_backup_destinations(profile_path=panel))

    assert (listed["rows"], listed["look_again"]) == ([], False)
    assert listed["example"] == "/media/backup/Datacron Backups"


# The run


def test_a_locked_disk_stops_the_run_before_it_starts(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = (tmp_path / "disk").resolve()
    _configure(vaults, disk / "backups")
    before = backup_config_path().read_bytes()
    _lock_volume(monkeypatch, disk)

    refusal = _refused(lambda: _back_up(panel))

    assert (refusal.code, refusal.http_status) == ("destination_absent", 409)
    assert str(disk / "backups") in str(refusal)
    assert backup_config_path().read_bytes() == before


def test_a_look_without_an_answer_lets_the_run_go(
    vaults: Vaults,
    panel: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stuck: Callable[..., None],
) -> None:
    _configure(vaults, tmp_path / "dest")
    monkeypatch.setattr(destinations, "_is_unreachable", stuck)
    monkeypatch.setattr(api, "ASKED_LOOK_SECONDS", 0.05)

    assert _back_up(panel)["status"] == "done"


def test_the_run_says_that_another_disk_can_be_ejected(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    assert _back_up(panel)["eject"] is False

    monkeypatch.setattr(api, "on_other_disk", lambda _folder, _roots: True)

    assert _back_up(panel)["eject"] is True


# The card


def test_the_card_says_where_the_backups_go(vaults: Vaults, panel: Path, tmp_path: Path) -> None:
    folder = (tmp_path / "dest").resolve()
    _configure(vaults, folder)

    view = _card(panel)

    assert view["destination"] == {
        "path": str(folder),
        "synced": False,
        "light": False,
        "local_folder": None,
    }
    assert (view["place"], view["away"], view["way_out"]) == ("ready", None, None)
    assert view["can_choose"] is True


def test_a_card_without_a_backup_offers_the_choice(panel: Path) -> None:
    view = _card(panel)

    assert (view["state"], view["can_choose"]) == ("none", True)


def test_a_locked_disk_is_a_quiet_state_of_the_card(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = (tmp_path / "disk").resolve()
    _configure(vaults, disk / "backups")
    _back_up(panel)
    _lock_volume(monkeypatch, disk)

    view = _card(panel)

    assert (view["place"], view["away"]) == ("absent", {"normal": True, "tried_at": None})
    assert view["last_known"]["folder"] == str(disk / "backups")


def test_a_run_that_did_not_find_the_folder_is_told_as_a_fact(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "dest"
    _configure(vaults, folder)
    _back_up(panel)
    folder.rename(tmp_path / "gone")
    with pytest.raises(ValueError, match="dest") as caught:
        _back_up(panel)

    view = _card(panel)

    assert view["away"] == {"normal": False, "tried_at": view["last_error_at"]}
    # The words of the panel, not of the command.
    expected = t("companion.errors.backup_unavailable", locale="en", path=str(folder.resolve()))
    assert view["reason"] == expected
    assert str(caught.value).startswith(expected)


def test_a_network_folder_is_not_looked_at_when_the_page_loads(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    monkeypatch.setattr(api, "is_network_path", lambda _path: True)

    assert (_card(panel)["place"], _card(panel)["away"]) == ("unknown", None)


def test_the_refusal_of_an_older_yes_is_lifted_by_a_new_choice(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "cloud").resolve()
    _save(panel, _answered(panel, folder, uploads=True), accept=True)

    def refused_before(held: BackupProfile | None) -> BackupProfile:
        assert held is not None
        held.last_error = "backup.error.scope_not_acknowledged"
        held.git_acknowledged = False
        return held

    update_profile(profile_key(vaults.base), refused_before)
    view = _card(panel)

    assert view["way_out"] == "accept"
    assert view["reason"] == t("companion.errors.backup_scope", locale="en")
    assert "datacron" not in view["reason"]

    _save(panel, _answered(panel, folder, uploads=True), accept=True)

    assert _card(panel)["state"] != "failed"
    assert _profile().git_acknowledged is True


# Over HTTP


def test_the_routes_answer_behind_the_token(panel: Path, tmp_path: Path) -> None:
    server, _url, token = server_module.create_companion_server(profile_path=panel)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(method: str, path: str, body: object = None) -> tuple[int, dict[str, Any]]:
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=_SECONDS)
        headers = {server_module.TOKEN_HEADER_NAME: token, "Content-Type": "application/json"}
        connection.request(
            method, path, None if body is None else json.dumps(body), headers=headers
        )
        response = connection.getresponse()
        answer = response.status, json.loads(response.read())
        connection.close()
        return answer

    try:
        listed = request("GET", "/api/backup/destinations")
        checked = request(
            "POST", "/api/backup/destination/check", {"destination": str(tmp_path / "a")}
        )
        refused = request("POST", "/api/backup/destination", {"destination": ""})
    finally:
        server.shutdown()
        server.server_close()

    assert listed[0] == 200
    assert checked[0] == 200
    assert (refused[0], refused[1]["code"]) == (400, "destination_empty")
    assert "/api/backup/destination" in server_module._EXCLUSIVE_ROUTES
    assert not read_profiles()[0]


def test_a_folder_gone_from_a_disk_that_answers_is_left_to_the_run(tmp_path: Path) -> None:
    assert destinations.unreachable_folder(tmp_path / "gone", seconds=_SECONDS) is False


def test_an_empty_mount_point_is_the_system_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destinations, "_MOUNT_ROOTS", (tmp_path,))
    monkeypatch.setattr(destinations, "_SYSTEM_ROOT", tmp_path)

    # Windows has no mount points to look for.
    assert destinations.off_system_disk(tmp_path / "usb") is (sys.platform == "win32")


# What a review must not let through


def _cloud(panel: Path, folder: Path) -> None:
    """Save ``folder`` as a synced folder, with its yes."""
    _save(panel, _answered(panel, folder, uploads=True), accept=True)


def test_a_yes_does_not_survive_a_change_of_vault(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    review = _answered(panel, (tmp_path / "cloud").resolve(), uploads=True)
    other = make_vaults(tmp_path / "other", dual=True)
    other.write("_memory/beta.md", "# Beta\n")
    switched = _companion_profile(other, tmp_path)

    refusal = _refused(lambda: _save(switched, review, accept=True))

    assert refusal.code == "choice_changed"
    assert not backup_config_path().exists()


def _swap(folder: Path, away: Path, back: Path | None = None) -> None:
    """Take the disk mounted at ``folder`` away and, maybe, plug another one in."""
    folder.rename(away)
    if back is not None:
        back.rename(folder)


@pytest.mark.parametrize("stamped", [True, False])
def test_another_disk_under_the_same_path_is_another_folder(
    vaults: Vaults, panel: Path, tmp_path: Path, stamped: bool
) -> None:
    folder = (tmp_path / "disk").resolve()
    _configure(vaults, folder)
    _back_up(panel)
    first = _profile().archives[0].name
    if not stamped:  # what an earlier version recorded says nothing of the disk
        _strip_marks()
    _swap(folder, tmp_path / "first-disk")

    review = _answered(panel, folder, uploads=False)

    assert review["other_disk"] == {"count": 1}
    assert review["moved"] is False

    _save(panel, review)

    assert (_profile().last_success, _profile().last_complete) == (None, None)
    assert _card(panel)["new_destination"] is True
    _back_up(panel)
    assert first in [record.name for record in _profile().archives]

    # The first disk is back: what the second one holds is remembered too.
    _swap(folder, tmp_path / "second-disk", tmp_path / "first-disk")
    second = _profile().archives[-1].name
    _save(panel, _answered(panel, folder, uploads=False))
    _back_up(panel)

    # The newer archive of the first disk replaces its older one, as retention does.
    names = [record.name for record in _profile().archives]
    assert (second in names, len(names)) == (True, 2)


def _strip_marks() -> None:
    def strip(held: BackupProfile | None) -> BackupProfile:
        assert held is not None
        for record in held.archives:
            record.destination_id = ""
        return held

    ((key, _held),) = read_profiles()[0].items()
    update_profile(key, strip)


def test_a_folder_that_only_lost_its_mark_is_still_the_same(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "disk").resolve()
    _configure(vaults, folder)
    _back_up(panel)
    (folder / destinations.MARKER_NAME).unlink()

    review = _answered(panel, folder, uploads=False)
    _save(panel, review)

    assert review["other_disk"] is None
    assert _profile().last_success is not None


def test_the_other_files_are_said_even_when_there_are_none_today(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "former", "--include-docs")
    folder = (tmp_path / "cloud").resolve()

    review = _answered(panel, folder, uploads=True)
    unticked = _check(panel, folder, answered_for=str(folder), uploads=True, documents=False)

    assert review["documents"] == {"count": 0, "bytes": 0, "chosen": True}
    assert review["git"] is False
    assert unticked["documents"] == {"count": 0, "bytes": 0, "chosen": False}


def test_the_count_for_a_light_folder_leaves_the_history_out(panel: Path, tmp_path: Path) -> None:
    folder = (tmp_path / "chosen").resolve()

    light = _answered(panel, folder, uploads=True)
    whole = _answered(panel, folder, uploads=False)

    assert light["light"] is True
    assert light["files"] < whole["files"]
    assert light["bytes"] < whole["bytes"]


def test_every_former_folder_is_named_with_its_own_count(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    older, former = (tmp_path / "older").resolve(), (tmp_path / "former").resolve()
    for folder in (older, former):
        _configure(vaults, folder)
        _back_up(panel)

    review = _answered(panel, (tmp_path / "chosen").resolve(), uploads=False)

    assert review["left_behind"] == {
        "count": 1,
        "folder": str(former),
        "others": [{"count": 1, "folder": str(older)}],
    }


def test_the_complete_copies_of_an_earlier_folder_are_said_to_stay(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _cloud(panel, (tmp_path / "cloud").resolve())
    _back_up(panel)
    _save(panel, _answered(panel, (tmp_path / "disk").resolve(), uploads=False))

    review = _answered(panel, (tmp_path / "next").resolve(), uploads=False)

    assert review["local_stay"] == str(backups_local_dir(vaults))


def backups_local_dir(vaults: Vaults) -> Path:
    return local_backups_dir(profile_key(vaults.base))


def test_a_quoted_path_is_read_without_its_quotes(panel: Path, tmp_path: Path) -> None:
    folder = (tmp_path / "new folder").resolve()

    assert _check(panel, f' "{folder}" ')["folder"] == str(folder)


def test_back_up_now_sends_nothing_to_a_synced_folder_never_accepted(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "Library" / "CloudStorage" / "Dropbox" / "Backups").resolve()
    _configure(vaults, folder)  # the command takes it for an ordinary folder
    before = backup_config_path().read_bytes()

    refusal = _refused(lambda: _back_up(panel))

    assert (refusal.code, refusal.http_status) == ("acknowledge_required", 409)
    assert not list(folder.glob("*.zip"))
    assert backup_config_path().read_bytes() == before
    assert _card(panel)["unaccepted"] is True

    _cloud(panel, folder)

    assert _card(panel)["unaccepted"] is False
    assert _back_up(panel)["status"] == "done"


def test_the_card_of_a_moved_disk_offers_what_is_in_it(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    former = (tmp_path / "former").resolve()
    _configure(vaults, former)
    _back_up(panel)
    moved = former.rename(tmp_path / "letter").resolve()
    _save(panel, _answered(panel, moved, uploads=False))

    view = _card(panel)

    assert (view["state"], view["new_destination"]) == ("ok", False)
    assert view["last_copy"]["folder"] == str(moved)
    assert "why" not in view["last_copy"]
    assert view["last_known"]["folder"] == str(moved)
    # Stored with the choice: nothing has to follow the disk afterwards.
    assert _profile().archives[0].directory == str(moved)


def test_a_page_load_looks_at_the_destination_once(
    vaults: Vaults,
    panel: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk = (tmp_path / "disk").resolve()
    _configure(vaults, disk)
    _back_up(panel)
    released = threading.Event()
    threads: set[int] = set()
    real = os.stat

    def stuck_stat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(path, str | os.PathLike) and str(path).startswith(str(disk)):
            threads.add(threading.get_ident())
            released.wait(_SECONDS)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stuck_stat)
    monkeypatch.setattr(backups, "_PRESENCE_SECONDS", 0.3)
    monkeypatch.setattr(backups, "_LOOKING", {})
    try:
        view = _card(panel)
    finally:
        released.set()
    _join_looks()
    looking = len(threads)

    assert looking == 1
    assert (view["place"], view["away"]) == ("unknown", None)


def test_a_refused_access_is_a_failed_run_and_not_an_absent_disk(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = (tmp_path / "share").resolve()
    _configure(vaults, share)
    real = os.stat

    def refuse(path: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(path, str | os.PathLike) and str(path).startswith(str(share)):
            raise PermissionError(errno.EACCES, "Access is denied", str(path), 5)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", refuse)

    with pytest.raises(ValueError, match="share"):
        _back_up(panel)

    assert _profile().last_error == "backup.error.io"


def test_a_folder_back_after_a_failed_run_is_said_in_the_past(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "dest"
    _configure(vaults, folder)
    folder.rename(tmp_path / "gone")
    with pytest.raises(ValueError, match="dest"):
        _back_up(panel)
    assert _card(panel)["back"] is None

    (tmp_path / "gone").rename(folder)
    view = _card(panel)

    assert view["back"] == {"tried_at": view["last_error_at"]}


# A disk that changed its letter


def _moved_disk(vaults: Vaults, panel: Path, tmp_path: Path, runs: int = 1) -> tuple[Path, Path]:
    """Back up to a folder, give its disk another path and choose that path."""
    former = (tmp_path / "former").resolve()
    _configure(vaults, former)
    for _ in range(runs):
        _back_up(panel)
    moved = former.rename(tmp_path / "letter").resolve()
    _save(panel, _answered(panel, moved, uploads=False))
    return former, moved


def _listed(panel: Path) -> dict[str, Any]:
    return asyncio.run(backups.list_companion_backups(profile_path=panel))


def test_a_moved_disk_is_stored_under_its_new_path(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    former, moved = _moved_disk(vaults, panel, tmp_path)

    again = _answered(panel, moved, uploads=False)
    third = _answered(panel, (tmp_path / "third").resolve(), uploads=False)

    assert again["left_behind"] is None
    assert third["left_behind"] == {"count": 1, "folder": str(moved)}
    assert str(former) not in backup_config_path().read_text(encoding="utf-8")


@pytest.mark.parametrize("altered", [False, True])
def test_an_archive_not_found_on_the_moved_disk_keeps_its_folder(
    vaults: Vaults, panel: Path, tmp_path: Path, altered: bool
) -> None:
    former = (tmp_path / "former").resolve()
    _configure(vaults, former)
    _back_up(panel)
    if altered:  # a file of another size under this name is not the archive
        (former / "older.zip").write_bytes(b"not it")

    def add_older(held: BackupProfile | None) -> BackupProfile:
        assert held is not None
        held.archives.insert(0, replace(held.archives[0], name="older.zip", set_id="older"))
        return held

    ((key, _held),) = read_profiles()[0].items()
    update_profile(key, add_older)
    moved = former.rename(tmp_path / "letter").resolve()

    review = _answered(panel, moved, uploads=False)
    saved = _save(panel, review)

    left = {"count": 1, "folder": str(former)}
    assert review["left_behind"] == saved["left_behind"] == left
    assert [record.directory for record in _profile().archives] == [str(former), str(moved)]
    assert _answered(panel, moved, uploads=False)["left_behind"] == left


def test_the_card_keeps_the_new_path_after_the_list(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _former, moved = _moved_disk(vaults, panel, tmp_path)

    card = _listed(panel)["card"]

    assert card["folder"] == str(moved)
    assert "why" not in card


def test_a_moved_disk_that_is_away_is_named_by_its_new_path(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _former, moved = _moved_disk(vaults, panel, tmp_path)
    _swap(moved, tmp_path / "drawer")

    view = _card(panel)

    assert view["last_known"]["folder"] == str(moved)
    assert view["last_copy"]["folder"] == str(moved)


def test_rotation_after_a_moved_disk_counts_and_removes_its_own_files(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    # Several archives of one day: the next run keeps the newest of them only.
    former = (tmp_path / "former").resolve()
    _configure(vaults, former)
    _back_up(panel)
    _back_up(panel)
    foreign = former / "datacron-00000000-20000101T000000Z-00000000-full.zip"
    foreign.write_bytes(b"someone else's")
    moved = former.rename(tmp_path / "letter").resolve()
    _save(panel, _answered(panel, moved, uploads=False))

    _back_up(panel)

    (kept,) = _profile().archives
    assert kept.directory == str(moved)
    assert sorted(path.name for path in moved.glob("*.zip")) == sorted([kept.name, foreign.name])


# One deadline, every folder at once


def test_a_silent_destination_takes_no_time_from_the_other_folders(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = (tmp_path / "cloud").resolve()
    _cloud(panel, cloud)
    _back_up(panel)
    released = threading.Event()
    threads: set[int] = set()
    real = os.stat

    def stuck_stat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(path, str | os.PathLike) and str(path).startswith(str(cloud)):
            threads.add(threading.get_ident())
            released.wait(_SECONDS)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stuck_stat)
    # The local folder has to answer within it, and the whole load within the bound below.
    monkeypatch.setattr(backups, "_PRESENCE_SECONDS", 2.0)
    monkeypatch.setattr(backups, "_LOOKING", {})
    try:
        started = time.monotonic()
        view = _card(panel)
        took = time.monotonic() - started
    finally:
        released.set()
    _join_looks()
    looking = len(threads)

    assert view["last_copy"]["folder"] == str(backups_local_dir(vaults))
    assert "why" not in view["last_copy"]
    assert looking == 1
    assert took < _SECONDS / 2


def test_a_look_still_running_gives_nothing_of_what_was_recorded_before(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = (tmp_path / "disk").resolve()
    _configure(vaults, disk)
    _back_up(panel)
    released = threading.Event()
    real = destinations.require_marked

    def stuck_mark(folder: Path, identifier: str) -> None:
        released.wait(_SECONDS)
        real(folder, identifier)

    monkeypatch.setattr(backups, "require_marked", stuck_mark)
    monkeypatch.setattr(backups, "_PRESENCE_SECONDS", 0.2)
    monkeypatch.setattr(backups, "_LOOKING", {})
    _card(panel)  # gives up, and leaves its look running

    def another(held: BackupProfile | None) -> BackupProfile:
        assert held is not None
        for record in held.archives:  # as another vault sharing the folder records its own
            record.name = f"other-{record.name}"
            record.created = "2030-01-01T00:00:00+00:00"
        return held

    ((key, _held),) = read_profiles()[0].items()
    update_profile(key, another)
    releases: list[threading.Timer] = []

    def release_during_the_wait() -> float:
        releases.append(threading.Timer(0.3, released.set))
        releases[-1].start()
        return time.monotonic() + _SECONDS

    monkeypatch.setattr(backups, "card_deadline", release_during_the_wait)
    try:
        view = _card(panel)
    finally:
        released.set()

    assert view["last_copy"]["date"] == "2030-01-01T00:00:00+00:00"


# Two disks under one letter


def test_a_newer_copy_on_the_other_disk_is_not_called_missing(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "disk").resolve()
    _configure(vaults, folder)
    _back_up(panel)
    _swap(folder, tmp_path / "first-disk")
    folder.mkdir()
    _save(panel, _answered(panel, folder, uploads=False))
    _back_up(panel)
    _swap(folder, tmp_path / "second-disk", tmp_path / "first-disk")
    _save(panel, _answered(panel, folder, uploads=False))

    view = _card(panel)
    listed = _listed(panel)

    assert (view["state"], view["new_destination"]) == ("waiting", False)
    for copy in (view["last_copy"], listed["card"]):
        assert "why" not in copy
        assert copy["newer"]["why"] == "other_disk"
    assert listed["newer"]["why"] == "other_disk"
    assert [row["presence"] for row in listed["rows"]] == ["other_disk", "present"]


# What an older version reads

_FIRST_BACKUP_PROFILE_KEYS = frozenset(
    {
        "vault_root", "memory_root", "destination", "with_history", "synced",
        "cleartext_acknowledged", "interval_hours", "write_folders", "runbook_vault",
        "last_success", "last_complete", "last_error", "last_error_params", "last_error_at",
        "configured_at", "destination_id", "held_folders", "held_mounts", "held_files",
        "held_since", "emptied", "archives",
    }
)  # fmt: skip
_FIRST_BACKUP_RECORD_KEYS = frozenset(
    {
        "name", "directory", "size", "created", "set_id", "kind", "history", "pending",
        "verified", "sequence", "complete", "problems",
    }
)  # fmt: skip


def test_the_first_version_with_backups_still_reads_the_settings_after_a_backup(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "dest")

    _back_up(panel)

    (stored,) = json.loads(backup_config_path().read_text(encoding="utf-8"))["vaults"].values()
    assert set(stored) <= _FIRST_BACKUP_PROFILE_KEYS
    assert [set(row) - _FIRST_BACKUP_RECORD_KEYS for row in stored["archives"]] == [set()]
    # The mark of the folder each archive was written in is kept all the same.
    assert _profile().archives[0].destination_id == _profile().destination_id != ""


def test_the_complete_copies_of_a_replaced_backup_are_named_where_they_are(
    panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    former = local_backups_dir("former")
    record = ArchiveRecord(
        name="former.zip",
        directory=str(former),
        size=1,
        created="2026-12-01T10:00:00+00:00",
        set_id="1",
        kind="local",
        history=True,
        pending=False,
    )
    held = BackupProfile(
        vault_root="v", memory_root=None, destination=str(tmp_path / "cloud"), archives=[record]
    )
    monkeypatch.setattr(destination, "migrated_backups", lambda *_args: [("former", held)])

    review = _answered(panel, (tmp_path / "next").resolve(), uploads=False)

    assert review["local_stay"] == str(former)


# A disk is known by its mark, whichever folder was used in between


def _choose_folder(panel: Path, folder: Path) -> dict[str, Any]:
    """Check a folder that no program sends away, then save it."""
    review = _answered(panel, folder, uploads=False)
    _save(panel, review)
    return review


def _folders(tmp_path: Path, *names: str) -> list[Path]:
    return [(tmp_path / name).resolve() for name in names]


def _directories() -> list[str]:
    return [record.directory for record in _profile().archives]


def test_a_disk_back_under_a_new_letter_after_another_folder_keeps_its_archives(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    former, between, moved = _folders(tmp_path, "e", "between", "f")
    _configure(vaults, former)
    _back_up(panel)
    _choose_folder(panel, between)
    former.rename(moved)

    review = _answered(panel, moved, uploads=False)
    saved = _save(panel, review)

    assert review["left_behind"] is saved["left_behind"] is None
    assert review["moved"] is False
    assert _directories() == [str(moved)]
    assert _card(panel)["last_copy"]["folder"] == str(moved)
    assert _card(panel)["new_destination"] is False


def test_a_disk_back_under_another_letter_while_the_second_disk_holds_its_letter(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    letter, drawer, moved = _folders(tmp_path, "h", "drawer", "i")
    _configure(vaults, letter)
    _back_up(panel)
    letter.rename(drawer)  # disk A leaves, disk B takes its letter
    letter.mkdir()
    _choose_folder(panel, letter)
    _back_up(panel)
    drawer.rename(moved)  # disk A comes back beside it

    review = _answered(panel, moved, uploads=False)
    _save(panel, review)

    assert review["left_behind"] == {"count": 1, "folder": str(letter)}
    assert _directories() == [str(moved), str(letter)]
    assert _answered(panel, moved, uploads=False)["left_behind"] == review["left_behind"]
    assert [row["presence"] for row in _listed(panel)["rows"]] == ["present", "present"]
    _back_up(panel)  # one rotation again for disk A
    assert _directories().count(str(moved)) == 1
    assert len(list(moved.glob("*.zip"))) == 1


def test_a_folder_that_got_a_new_mark_gives_it_to_its_archives(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder, moved = _folders(tmp_path, "disk", "letter")
    _configure(vaults, folder)
    _back_up(panel)
    (folder / destinations.MARKER_NAME).unlink()
    _choose_folder(panel, folder)
    folder.rename(moved)

    review = _choose_folder(panel, moved)

    assert review["left_behind"] is None
    assert _directories() == [str(moved)]


def test_archives_without_a_mark_get_it_before_the_destination_changes(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder, between = _folders(tmp_path, "disk", "between")
    _configure(vaults, folder)
    _back_up(panel)
    _strip_marks()  # as an earlier version recorded them
    first = _profile().archives[0].name
    _choose_folder(panel, between)
    _swap(folder, tmp_path / "first-disk")
    folder.mkdir()
    _choose_folder(panel, folder)

    _back_up(panel)

    assert first in [record.name for record in _profile().archives]
    presences = {row["name"]: row["presence"] for row in _listed(panel)["rows"]}
    assert presences[first] == "other_disk"


def test_a_copy_of_the_folder_is_not_taken_for_the_moved_folder(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    former, copy = _folders(tmp_path, "disk", "bigger")
    _configure(vaults, former)
    _back_up(panel)
    shutil.copytree(former, copy)

    review = _answered(panel, copy, uploads=False)
    saved = _save(panel, review)

    assert review["moved"] is saved["moved"] is False
    assert review["left_behind"] == saved["left_behind"] == {"count": 1, "folder": str(former)}
    assert _directories() == [str(former)]


def test_a_record_carries_the_mark_of_the_folder_the_run_wrote_in(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "disk")
    written = _profile().destination_id
    real = write_archive

    def configured_meanwhile(*args: Any, **kwargs: Any) -> Any:
        manifest = real(*args, **kwargs)

        def change(held: BackupProfile | None) -> BackupProfile:
            assert held is not None
            held.destination_id = "f" * 32
            return held

        ((key, _held),) = read_profiles()[0].items()
        update_profile(key, change)
        return manifest

    monkeypatch.setattr(runner, "write_archive", configured_meanwhile)

    with pytest.raises(BackupError):
        _back_up_directly(vaults)

    assert [record.destination_id for record in _profile().archives] == [written]


def _back_up_directly(vaults: Vaults) -> None:
    ((key, _held),) = read_profiles()[0].items()
    runner.run_backup(key, api._settings_bound_to(vaults.vault, vaults.memory))


# What is said of a copy that is not in the folder


def test_an_emptied_folder_chosen_again_is_not_said_to_hold_backups(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder, other = _folders(tmp_path, "disk", "other")
    _configure(vaults, folder)
    _back_up(panel)
    _choose_folder(panel, other)
    _back_up(panel)
    for archive in folder.glob("*.zip"):  # deleted by hand, the mark stays
        archive.unlink()
    _choose_folder(panel, folder)

    view = _card(panel)

    assert (view["state"], view["new_destination"]) == ("waiting", False)
    assert view["holds_here"] is False


def test_a_folder_chosen_again_with_its_archives_is_said_to_hold_them(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder, other = _folders(tmp_path, "disk", "other")
    _configure(vaults, folder)
    _back_up(panel)
    _choose_folder(panel, other)
    _choose_folder(panel, folder)

    assert _card(panel)["holds_here"] is True


def test_the_words_of_another_disk_keep_the_doubt_of_an_emptied_folder(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "disk").resolve()
    _configure(vaults, folder)
    _back_up(panel)
    shutil.rmtree(folder)
    folder.mkdir()
    _choose_folder(panel, folder)

    listed = _listed(panel)

    assert [row["presence"] for row in listed["rows"]] == ["other_disk"]
    assert listed["card"]["why"] == _card(panel)["last_copy"]["why"] == "other_disk"
    assert "emptied" in t("companion.backups.why_other_disk", locale="en")
    assert "vidé" in t("companion.backups.why_other_disk", locale="fr")


def test_the_list_says_another_disk_before_any_save(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "disk").resolve()
    _configure(vaults, folder)
    _back_up(panel)
    _swap(folder, tmp_path / "first-disk")
    folder.mkdir()
    _choose_folder(panel, folder)
    _back_up(panel)
    _swap(folder, tmp_path / "second-disk", tmp_path / "first-disk")

    listed = _listed(panel)

    assert [row["presence"] for row in listed["rows"]] == ["other_disk", "present"]
    assert listed["newer"]["why"] == "other_disk"


def test_the_last_copy_of_a_folder_that_is_away_is_not_placed_in_another_disk(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder = (tmp_path / "disk").resolve()
    _configure(vaults, folder)
    _back_up(panel)
    _swap(folder, tmp_path / "first-disk")
    folder.mkdir()
    _choose_folder(panel, folder)
    _back_up(panel)
    _swap(folder, tmp_path / "second-disk", tmp_path / "first-disk")
    _choose_folder(panel, folder)
    _swap(folder, tmp_path / "first-disk")

    assert _card(panel)["last_known"]["other_disk"] is True


# The proposals, and the diagnosis


def test_the_proposals_refused_by_the_policy_are_counted(
    panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: Path, _roots: object) -> None:
        raise BackupError("backup.error.outside_allowed_roots", path=str(path), roots="R:\\allowed")

    items = [destinations.Suggestion("onedrive", tmp_path / "cloud")]
    monkeypatch.setattr(destination, "panel_suggestions", lambda *_args, **_kwargs: items)
    monkeypatch.setattr(destination, "check_destination", refuse)
    monkeypatch.setattr(destination, "_platform", lambda: "win32")

    out = asyncio.run(destination.list_backup_destinations(profile_path=panel))

    assert out["rows"] == []
    assert out["refused"] == {"count": 1, "roots": "R:\\allowed"}


def test_the_diagnosis_does_not_say_that_a_backup_with_archives_saved_nothing(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    folder, other = _folders(tmp_path, "disk", "other")
    _configure(vaults, folder)
    _back_up(panel)
    _choose_folder(panel, other)

    for locale in ("en", "fr"):
        check = doctor._check_backup(vaults.vault, vaults.memory, locale=locale)
        assert check.summary == t("doctor_check.backup_waiting_again_summary", locale=locale)
    assert _card(panel)["has_archives"] is True


# What the command line, the page load and the save say of the same disk


@pytest.mark.parametrize("stamped", [True, False])
def test_the_command_keeps_the_archives_of_a_folder_that_lost_its_mark(
    vaults: Vaults, panel: Path, tmp_path: Path, stamped: bool
) -> None:
    folder, moved = _folders(tmp_path, "disk", "letter")
    _configure(vaults, folder)
    _back_up(panel)
    if not stamped:
        _strip_marks()
    (folder / destinations.MARKER_NAME).unlink()

    _configure(vaults, folder)
    _swap(folder, tmp_path / "drawer")

    assert _card(panel)["last_known"]["other_disk"] is False

    _swap(tmp_path / "drawer", moved)
    assert _answered(panel, moved, uploads=False)["left_behind"] is None


def test_the_card_knows_the_other_disk_after_a_run_that_failed_otherwise(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = (tmp_path / "disk").resolve()
    _configure(vaults, folder)
    _back_up(panel)
    _swap(folder, tmp_path / "first-disk")
    folder.mkdir()
    _choose_folder(panel, folder)
    _back_up(panel)

    def full(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(runner, "write_archive", full)
    with pytest.raises(BackupError):
        _back_up_directly(vaults)
    _swap(folder, tmp_path / "second-disk", tmp_path / "first-disk")

    view = _card(panel)

    assert view["state"] == "failed"
    assert view["last_copy"]["newer"]["why"] == "other_disk"


def test_a_save_after_the_original_left_is_not_the_reviewed_one(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    former, copy = _folders(tmp_path, "disk", "bigger")
    _configure(vaults, former)
    _back_up(panel)
    shutil.copytree(former, copy)
    review = _answered(panel, copy, uploads=False)
    _swap(former, tmp_path / "drawer")

    refusal = _refused(lambda: _save(panel, review))

    assert refusal.code == "choice_changed"
    assert _directories() == [str(former)]


@pytest.mark.parametrize("original", [False, True])
def test_archives_without_a_mark_follow_a_disk_left_before(
    vaults: Vaults, panel: Path, tmp_path: Path, original: bool
) -> None:
    former, between, moved = _folders(tmp_path, "e", "between", "f")
    _configure(vaults, former)
    _back_up(panel)
    _choose_folder(panel, between)
    _strip_marks()  # as an earlier version left them
    if original:  # the former folder still holds it: the chosen one is a copy
        shutil.copytree(former, moved)
    else:
        former.rename(moved)

    review = _answered(panel, moved, uploads=False)
    saved = _save(panel, review)

    left = {"count": 1, "folder": str(former)} if original else None
    assert review["left_behind"] == saved["left_behind"] == left
    assert _directories() == [str(former if original else moved)]
    assert _card(panel)["new_destination"] is original
