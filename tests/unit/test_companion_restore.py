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
"""Getting the notes back from a copy: the look, the job, its failures and its cancel.

Every failure is checked against the same promise: the folders in use and the copy are
byte for byte what they were, and nothing is left in the new folder.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import shutil
import sys
import threading
import zipfile
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from datacron import __version__
from datacron.backup import archive as archiving
from datacron.backup import destinations
from datacron.backup import restore as restoring
from datacron.companion import api
from datacron.companion import emergency as panel_emergency
from datacron.companion import restore as panel_restore
from datacron.companion.folders import CompanionRefusalError
from datacron.core.config import reset_settings_cache
from datacron.core.durability import ReadOnlyModeError, replace_with_windows_retry
from datacron.core.policy import ENV_POLICY_FILE
from datacron.setup_wizard import SetupPlan, run_setup

from .backup_vaults import Vaults, make_vaults
from .emergency_disks import JOB_SECONDS, Disks, call, copy_to, make_people, pretend
from .test_audit_20261221_companion import _profile
from .test_backup_commands import _private_backup_settings

__all__ = ["_private_backup_settings"]

_WORD = "quetzalcoatl"


def _vaults(tmp_path: Path, *, dual: bool) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=dual)
    make_people(made)
    made.write("_memory/lesson.md", f"# Lesson\n\n{_WORD}\n")
    return made


def _panel(vaults: Vaults, tmp_path: Path) -> Path:
    return _profile(
        tmp_path,
        vault_path=str(vaults.vault),
        memory_vault_path=str(vaults.memory or ""),
        ui_language="en",
    )


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    return _vaults(tmp_path, dual=True)


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    return _panel(vaults, tmp_path)


@pytest.fixture
def stick(tmp_path: Path) -> Path:
    made = tmp_path / "stick"
    made.mkdir()
    return made.resolve()


@pytest.fixture(autouse=True)
def disks(monkeypatch: pytest.MonkeyPatch, stick: Path) -> Disks:
    found = pretend(monkeypatch, removable=[stick])
    monkeypatch.setattr(panel_restore, "on_disk_volume", lambda _path: True)
    return found


@pytest.fixture
def copy(panel: Path, stick: Path) -> Path:
    """The emergency copy of the two vaults, made by the panel itself on the stick."""
    job = copy_to(panel, stick)
    assert job["status"] == "done"
    call(panel_emergency.close_emergency_copy, panel)
    (found,) = stick.glob("Datacron */Datacron-copy.zip")
    return found


@pytest.fixture
def target(tmp_path: Path) -> Path:
    return tmp_path.resolve() / "new" / "Datacron"


@pytest.fixture
def held() -> Iterator[threading.Event]:
    released = threading.Event()
    yield released
    released.set()


def _files(*roots: Path) -> dict[str, bytes]:
    return {
        str(path): path.read_bytes()
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def unchanged(vaults: Vaults, stick: Path, copy: Path) -> Callable[[], None]:
    """Prove that the folders in use and the disk of the copy are as they were."""
    roots = [vaults.vault, vaults.base, stick]
    before = _files(*roots)

    def check() -> None:
        assert _files(*roots) == before

    return check


def _look(panel: Path, also: str = "") -> dict[str, Any]:
    return call(panel_restore.look_for_copies, panel, also=also)


def _wait(panel: Path) -> dict[str, Any]:
    job = panel_emergency._SLOT.restore
    assert isinstance(job, panel_restore._Job)
    job.join(JOB_SECONDS)
    assert not job.is_alive()
    return call(panel_restore.get_restore_progress, panel)


def _restore(panel: Path, archive: object, target: object) -> dict[str, Any]:
    call(panel_restore.start_restore, panel, archive=str(archive), target=str(target))
    return _wait(panel)


def _failed(job: dict[str, Any], reason: str) -> dict[str, Any]:
    assert (job["status"], job.get("reason")) == ("failed", reason), job
    params: dict[str, Any] = job["params"]
    return params


def _rewrite(
    archive: Path,
    target: Path,
    *,
    content: dict[str, bytes] | None = None,
    listed: bool = False,
    **head: object,
) -> Path:
    """Copy ``archive`` with other bytes for some members, or other words in its manifest.

    ``listed`` also writes the size and hash of the new bytes, as if it were made so.
    """
    changed = content or {}
    with zipfile.ZipFile(archive) as source:
        manifest = json.loads(source.read("manifest.json"))
        manifest.update(head)
        if listed:
            for row in manifest["files"]:
                data = changed.get(f"{row['role']}/{row['path']}")
                if data is not None:
                    row["size"], row["sha256"] = len(data), hashlib.sha256(data).hexdigest()
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as made:
            for info in source.infolist():
                if info.filename != "manifest.json":
                    made.writestr(info, changed.get(info.filename, source.read(info)))
            made.writestr("manifest.json", (json.dumps(manifest, indent=1) + "\n").encode("ascii"))
    return target


# The whole way


@pytest.mark.parametrize("dual", [False, True], ids=["one vault", "two vaults"])
def test_the_whole_way_from_the_stick_to_a_search_result(
    tmp_path: Path, stick: Path, target: Path, dual: bool
) -> None:
    vaults = _vaults(tmp_path, dual=dual)
    panel = _panel(vaults, tmp_path)
    assert copy_to(panel, stick)["status"] == "done"
    before = _files(vaults.vault, vaults.base, stick)

    listed = _look(panel)
    done = _restore(panel, listed["chosen"], target)

    assert done["status"] == "done", done
    result = done["result"]
    assert result["vault"] == str(target / "notes")
    assert result["memory"] == (str(target / "memory") if dual else None)
    assert (result["missing"]["count"], result["too_long"]) == (0, 0)
    assert done["done"] == done["total"] == 2 * result["files"]
    assert _files(vaults.vault, vaults.base, stick) == before

    state = asyncio.run(api.get_companion_state(panel))
    assert state["restore"]["job"]["result"] == result
    memory = result["memory"] or ""
    asyncio.run(
        api.save_companion_topology(
            {
                "expected_hash": state["profile_snapshot"]["content_hash"],
                "profile": {"vault_path": result["vault"], "memory_vault_path": memory},
                "accept_settings": [result["vault"], memory],
            },
            profile_path=panel,
        )
    )
    asyncio.run(api.run_companion_sync({}, profile_path=panel))
    found = asyncio.run(api.run_companion_search({"query": _WORD}, profile_path=panel))
    assert "lesson.md" in json.dumps(found)
    assert _look(panel)["waiting"] is None


def test_the_routes_are_served_and_need_the_token(panel: Path) -> None:
    from datacron.companion import server

    assert {"/api/restore/look", "/api/restore/start"} <= set(server._POST_ROUTES)
    assert {"/api/restore/cancel", "/api/restore/close"} <= set(server._POST_ROUTES)
    assert "/api/restore/progress" in server._GET_ROUTES
    assert not any("restore" in route for route in server._EXCLUSIVE_ROUTES)


def test_a_computer_just_installed_has_no_note_file(tmp_path: Path) -> None:
    vault = tmp_path / "Documents" / "Datacron-Vault"
    asyncio.run(run_setup(SetupPlan(vault_path=vault, client="none", build_index=False)))
    panel = _profile(tmp_path, vault_path=str(vault), ui_language="en")

    assert asyncio.run(api.get_companion_state(panel))["readiness"]["note_files"] is False
    (vault / "walks").mkdir()
    (vault / "walks" / "may.MD").write_text("# May\n", encoding="utf-8")
    assert asyncio.run(api.get_companion_state(panel))["readiness"]["note_files"] is True
    shutil.rmtree(vault)
    assert asyncio.run(api.get_companion_state(panel))["readiness"]["note_files"] is None


def test_a_disk_that_sleeps_does_not_hold_the_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    monkeypatch.setattr(panel_restore, "_NOTES_SECONDS", 0.2)
    monkeypatch.setattr(panel_restore, "_find_note", lambda _roots: (held.wait(30), False)[1:])

    assert panel_restore.note_files(tmp_path / "asleep", None) is None


# The look


def test_the_copy_of_the_stick_is_listed_with_what_it_holds(
    panel: Path, stick: Path, copy: Path, disks: Disks
) -> None:
    disks.names[stick] = "CLUB"

    listed = _look(panel)

    (row,) = listed["copies"]
    assert (row["path"], row["kind"], row["state"]) == (str(copy), "copy", "ok")
    assert (row["own_notes"], row["incomplete"], row["missing"]) == (True, False, 0)
    assert (row["layout"], row["version"]) == ("dual", __version__)
    assert row["disk"].startswith("CLUB")
    assert (listed["chosen"], listed["looking"], listed["blocked"]) == (str(copy), False, "")
    assert listed["target"] == str(Path.home() / "Datacron")


def _dated(copy: Path, stick: Path, name: str, date: str, **head: Any) -> Path:
    place = stick / "Datacron Backups" / f"datacron-0000000a-{date}T100000Z-{name}.zip"
    stamp = f"{date[:4]}-{date[4:6]}-{date[6:]}T10:00:00+00:00"
    return _rewrite(copy, place, created=stamp, **head)


def test_a_newer_copy_without_the_person_s_notes_is_not_chosen(
    panel: Path, stick: Path, copy: Path
) -> None:
    newer = stick / "Datacron Backups" / "datacron-0000000a-20990101T100000Z-0000000a-light.zip"
    newer.parent.mkdir()
    with zipfile.ZipFile(copy) as source:
        manifest = json.loads(source.read("manifest.json"))
        manifest["files"] = [row for row in manifest["files"] if row["role"] == "memory"]
        manifest["created"] = "2099-01-01T10:00:00+00:00"
        with zipfile.ZipFile(newer, "w") as made:
            for row in manifest["files"]:
                name = row.get("stored") or f"{row['role']}/{row['path']}"
                made.writestr(name, source.read(name))
            made.writestr("manifest.json", json.dumps(manifest, indent=1) + "\n")

    listed = _look(panel)

    assert [row["path"] for row in listed["copies"]] == [str(newer), str(copy)]
    assert listed["copies"][0]["own_notes"] is False
    assert listed["chosen"] == str(copy)


def test_a_copy_that_cannot_be_put_back_is_listed_and_never_chosen(
    panel: Path, stick: Path, copy: Path
) -> None:
    newer = _dated(copy, stick, "0000000a-full", "20990101", format_version=99)
    cut = newer.with_name("datacron-0000000a-20990102T100000Z-0000000a-full.zip")
    cut.write_bytes(copy.read_bytes()[:200])

    listed = _look(panel)

    states = {row["path"]: row["state"] for row in listed["copies"]}
    assert states == {str(newer): "newer", str(cut): "damaged", str(copy): "ok"}
    assert listed["chosen"] == str(copy)
    assert _look(panel, str(newer))["chosen"] is None


def test_the_newest_copy_is_chosen_even_incomplete_and_full_before_light(
    panel: Path, stick: Path, copy: Path
) -> None:
    missing = [{"role": "docs", "path": "walk.md", "reason": "unreadable"}]
    light = _dated(
        copy,
        stick,
        "0000000a-light",
        "20990101",
        history_included=False,
        incomplete=True,
        problems=missing,
    )
    full = _dated(
        copy,
        stick,
        "0000000a-full",
        "20990101",
        history_included=True,
        incomplete=True,
        problems=missing,
    )

    listed = _look(panel)

    assert listed["chosen"] == str(full)
    assert {row["path"] for row in listed["copies"]} == {str(copy), str(light), str(full)}
    assert [row["missing"] for row in listed["copies"]] == [1, 1, 0]
    assert listed["copies"][0]["kind"] == "backup"


def test_a_letter_that_is_no_disk_and_a_file_kept_online_are_never_opened(
    panel: Path,
    stick: Path,
    copy: Path,
    disks: Disks,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud = tmp_path / "cloud"
    elsewhere = cloud / "Datacron Backups" / "datacron-0000000a-20990101T100000Z-0000000a-full.zip"
    elsewhere.parent.mkdir(parents=True)
    shutil.copy(copy, elsewhere)
    disks.removable.append(cloud)
    monkeypatch.setattr(destinations, "on_disk_volume", lambda drive: drive != cloud)
    assert [row["path"] for row in _look(panel)["copies"]] == [str(copy)]

    opened: list[object] = []
    monkeypatch.setattr(panel_restore, "cloud_only", lambda _status: True)
    monkeypatch.setattr(zipfile, "ZipFile", lambda *a, **k: opened.append(a))

    assert _look(panel)["copies"] == []
    assert _look(panel, str(copy))["copies"][0]["state"] == "online"
    assert opened == []


def test_a_disk_that_does_not_answer_holds_back_no_other(
    panel: Path,
    stick: Path,
    copy: Path,
    disks: Disks,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    asleep = tmp_path / "asleep"
    asleep.mkdir()
    disks.removable.append(asleep)
    real = panel_restore._under

    def under(root: Path) -> list[dict[str, Any]]:
        if root == asleep:
            held.wait(30)
        return real(root)

    monkeypatch.setattr(panel_restore, "_under", under)
    monkeypatch.setattr(panel_restore, "_LOOK_SECONDS", 2.0)

    listed = _look(panel)

    assert listed["looking"] is True
    assert [row["path"] for row in listed["copies"]] == [str(copy)]


def test_a_copy_moved_elsewhere_is_found_by_its_file_or_its_folder(
    panel: Path, copy: Path, tmp_path: Path
) -> None:
    folder = tmp_path.resolve() / "kept"
    folder.mkdir()
    shutil.copy(copy, folder / "datacron-0000000a-20990101T100000Z-0000000a-full.zip")
    renamed = folder / "club.zip"
    shutil.copy(copy, renamed)

    by_folder = _look(panel, f'"{folder}"')
    by_file = _look(panel, f'"{renamed}"')

    assert by_folder["also"] == {"path": str(folder), "kind": "folder"}
    # The two of that folder, the renamed one too, and the copy of the stick.
    assert len(by_folder["copies"]) == 3
    assert str(renamed) in [row["path"] for row in by_folder["copies"]]
    assert (by_file["also"]["kind"], by_file["chosen"]) == ("file", str(renamed))
    assert _look(panel, str(folder / "no"))["also"]["kind"] == "missing"


def test_the_look_works_with_a_damaged_profile_and_with_no_vault(
    tmp_path: Path, copy: Path
) -> None:
    damaged = tmp_path / "damaged.json"
    damaged.write_text("{", encoding="utf-8")

    assert _look(damaged)["chosen"] == str(copy)
    assert _look(tmp_path / "absent.json")["chosen"] == str(copy)


def test_a_finished_restore_never_used_is_found_again(
    panel: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = _restore(panel, copy, _look(panel)["target"])
    assert done["status"] == "done", done
    monkeypatch.setattr(panel_emergency, "_SLOT", panel_emergency._Slot())

    listed = _look(panel)

    assert listed["waiting"] == {key: done["result"][key] for key in ("folder", "vault", "memory")}
    assert listed["target"] == str(Path.home() / "Datacron 2")


def test_a_folder_left_by_a_stopped_computer_counts_as_taken(panel: Path, copy: Path) -> None:
    (Path.home() / "Datacron" / ".dc-import-0a1b2c3d").mkdir(parents=True)

    listed = _look(panel)

    assert (listed["target"], listed["waiting"]) == (str(Path.home() / "Datacron 2"), None)


# The failures


@pytest.mark.parametrize("given", ["absent", "relative", "empty"])
def test_a_copy_that_is_not_there_is_gone(
    panel: Path, copy: Path, target: Path, unchanged: Callable[[], None], given: str
) -> None:
    archive = {"absent": str(copy.with_name("no.zip")), "relative": "no.zip", "empty": ""}[given]

    assert _failed(_restore(panel, archive, target), "gone") == {"path": archive}
    assert not target.parent.exists()
    unchanged()


@pytest.mark.parametrize("passed", ["check", "write"])
def test_a_disk_pulled_out_is_never_read_as_damage(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    passed: str,
) -> None:
    real = archiving._copy_member
    there = panel_restore._there
    pulled = threading.Event()

    def read(source: Any, entry: Any, stream: Any, *check: Any) -> bytes:
        if (stream is None) == (passed == "check"):
            pulled.set()
            raise zipfile.BadZipFile("Bad CRC-32 for file 'docs/x'")
        return real(source, entry, stream, *check)

    monkeypatch.setattr(archiving, "_copy_member", read)
    monkeypatch.setattr(panel_restore, "_there", lambda path: not pulled.is_set() and there(path))

    assert _failed(_restore(panel, copy, target), "gone") == {"path": str(copy)}
    assert not target.parent.exists()
    unchanged()


def test_too_little_room_is_said_before_anything_is_written(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usage = SimpleNamespace(disk_usage=lambda _path: SimpleNamespace(free=4096))
    monkeypatch.setattr(panel_restore, "shutil", usage)

    params = _failed(_restore(panel, copy, target), "room")

    with zipfile.ZipFile(copy) as archive:
        count = len(archive.infolist()) - 1
    assert params["free"] == 4096
    assert params["needed"] >= count * 4096
    assert params["needed"] % 4096 == 0
    assert not target.parent.exists()
    unchanged()


class _FullDisk:
    def __enter__(self) -> _FullDisk:
        return self

    def __exit__(self, *_error: object) -> None:
        return None

    def write(self, _data: bytes) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")


def test_a_disk_filled_on_the_way_gives_the_same_reason(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = archiving._create

    def create(*arguments: Any) -> tuple[Path, Any]:
        path, stream = real(*arguments)
        stream.close()
        return path, _FullDisk()

    monkeypatch.setattr(archiving, "_create", create)

    assert _failed(_restore(panel, copy, target), "room")["folder"] == str(target)
    assert not target.parent.exists()
    unchanged()


@pytest.mark.parametrize("how", ["format", "settings"])
def test_a_copy_of_a_newer_datacron_is_good_and_says_how_to_open_it(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    tmp_path: Path,
    how: str,
) -> None:
    made = tmp_path / "newer" / "Datacron-copy.zip"
    if how == "format":
        _rewrite(copy, made, format_version=99, datacron_version="9999.0.0")
    else:
        _rewrite(
            copy,
            made,
            content={"memory/.datacron/VAULT.yaml": b"[unreadable"},
            listed=True,
            datacron_version="9999.0.0",
        )
    installer = made.with_name("Datacron-Setup.exe")
    installer.write_bytes(b"setup")

    params = _failed(_restore(panel, made, target), "newer")

    assert (params["version"], params["current"]) == ("9999.0.0", __version__)
    assert (params["installer"], params["path"]) == (str(installer), str(made))
    assert params["url"].startswith("https://")
    assert params["date"]
    assert not target.parent.exists()
    unchanged()


@pytest.mark.parametrize("how", ["content", "settings", "cut"])
def test_a_damaged_copy_names_what_cannot_be_read(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    tmp_path: Path,
    how: str,
) -> None:
    made = tmp_path / "damaged" / "Datacron-copy.zip"
    name = "memory/_memory/lesson.md"
    if how == "content":
        _rewrite(copy, made, content={name: b"other"}, datacron_version="9999.0.0")
    elif how == "settings":
        _rewrite(copy, made, content={"memory/.datacron/VAULT.yaml": b"[unreadable"}, listed=True)
    else:
        made.parent.mkdir()
        made.write_bytes(copy.read_bytes()[:200])

    params = _failed(_restore(panel, made, target), "damaged")

    assert params["path"] == str(made)
    assert params["file"] == (name if how == "content" else "")
    assert params["explorer_opens"] is (how != "cut")
    assert not target.parent.exists()
    unchanged()


def test_a_plain_zip_of_files_gives_the_folders_to_choose(
    panel: Path, target: Path, unchanged: Callable[[], None], tmp_path: Path
) -> None:
    made = tmp_path / "plain" / "Datacron-files.zip"
    made.parent.mkdir()
    with zipfile.ZipFile(made, "w") as archive:
        archive.writestr("docs/a.md", "a")
        archive.writestr("memory/_memory/b.md", "b")

    params = _failed(_restore(panel, made, target), "plain")

    assert params["target"] == str(target)
    assert params["folders"] == [str(target / "docs"), str(target / "memory")]
    assert not target.parent.exists()
    unchanged()


@pytest.mark.parametrize("name", ["photos.zip", "other.zip"])
def test_another_zip_is_not_a_copy(
    panel: Path, target: Path, unchanged: Callable[[], None], tmp_path: Path, name: str
) -> None:
    made = tmp_path / name
    with zipfile.ZipFile(made, "w") as archive:
        archive.writestr("manifest.json" if name == "other.zip" else "walk.jpg", "{}")

    assert _failed(_restore(panel, made, target), "foreign") == {"path": str(made)}
    assert not target.parent.exists()
    unchanged()


def test_a_copy_kept_online_only_is_not_downloaded(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(panel_restore, "cloud_only", lambda _status: True)

    assert _failed(_restore(panel, copy, target), "online") == {"path": str(copy)}
    assert not target.parent.exists()
    unchanged()


@pytest.mark.parametrize(
    "case",
    [
        "relative",
        "empty",
        "not empty",
        "inside panel",
        "inside assistant",
        "around",
        "synced",
        "letter",
        "policy",
    ],
)
def test_a_folder_that_cannot_receive_the_notes_is_refused(
    panel: Path,
    vaults: Vaults,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    given: str = str(target)
    if case == "relative":
        given = "Datacron"
    elif case == "empty":
        given = ""
    elif case == "not empty":
        target.mkdir(parents=True)
        (target / "mine.txt").write_text("mine", encoding="utf-8")
    elif case == "inside panel":
        given = str(vaults.vault / "inside")
    elif case == "inside assistant":
        monkeypatch.setattr(panel_restore, "live_roots", lambda: [target.parent])
    elif case == "around":
        # A folder of the panel that is unplugged: empty, and about to be taken.
        monkeypatch.setattr(panel_restore, "live_roots", lambda: [target / "walks"])
    elif case == "synced":
        given = str(tmp_path / "OneDrive" / "Datacron")
    elif case == "letter":
        monkeypatch.setattr(panel_restore, "sys", SimpleNamespace(platform="win32"))
        monkeypatch.setattr(panel_restore, "on_disk_volume", lambda _path: False)
    else:
        policy = tmp_path / "policy.yaml"
        policy.write_text(
            f"policy_version: 1\nallowed_write_roots: ['{vaults.vault.parent}']\n",
            encoding="utf-8",
        )
        monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
        reset_settings_cache()

    expected: dict[str, Any] = {"path": given}
    if case == "policy":
        expected["allowed"] = [str(vaults.vault.parent)]
    if case == "synced":
        expected["online"] = str(tmp_path / "OneDrive")
    assert _failed(_restore(panel, copy, given), "target") == expected
    assert not (target / "notes").exists()
    assert not (vaults.vault / "inside").exists()
    unchanged()


def test_another_failure_says_its_detail(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_memory: Path, **_options: object) -> None:
        raise PermissionError(errno.EACCES, "Access is denied")

    monkeypatch.setattr(restoring, "initialize_vault", refuse)

    assert "denied" in _failed(_restore(panel, copy, target), "other")["detail"]
    assert not target.parent.exists()
    unchanged()


def test_read_only_mode_starts_nothing(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    assert _look(panel)["blocked"] == "read_only"
    with pytest.raises(ReadOnlyModeError):
        call(panel_restore.start_restore, panel, archive=str(copy), target=str(target))
    assert panel_emergency._SLOT.restore is None
    unchanged()


# Cancel, the shared slot, the final move


def _at_file(
    monkeypatch: pytest.MonkeyPatch, number: Callable[[int], int], released: threading.Event
) -> threading.Event:
    """Keep the job before one file of its two passes."""
    reached = threading.Event()
    real = panel_restore._Job.file
    calls: list[int] = []

    def check(job: Any) -> None:
        calls.append(1)
        if len(calls) == number(job.total):
            reached.set()
            released.wait(JOB_SECONDS)
        real(job)

    monkeypatch.setattr(panel_restore._Job, "file", check)
    return reached


@pytest.mark.parametrize("passed", ["check", "write"])
def test_cancel_leaves_nothing(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
    passed: str,
) -> None:
    number = (lambda _total: 2) if passed == "check" else (lambda total: total - 1)
    reached = _at_file(monkeypatch, number, held)
    call(panel_restore.start_restore, panel, archive=str(copy), target=str(target))
    assert reached.wait(JOB_SECONDS)

    asked = call(panel_restore.cancel_restore, panel)
    assert (asked["stopping"], asked["can_stop"]) == (True, True)
    held.set()

    stopped = _wait(panel)
    assert stopped["status"] == "stopped"
    # It stopped at that file: the rest of the pass was not read.
    assert stopped["done"] == number(stopped["total"]) - 1
    assert not target.parent.exists()
    unchanged()
    assert call(panel_restore.close_restore, panel) == {"status": "none"}


def test_a_copy_and_a_restore_never_run_together(
    panel: Path,
    stick: Path,
    copy: Path,
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    reached = _at_file(monkeypatch, lambda _total: 1, held)
    call(panel_restore.start_restore, panel, archive=str(copy), target=str(target))
    assert reached.wait(JOB_SECONDS)

    with pytest.raises(CompanionRefusalError) as second:
        call(panel_restore.start_restore, panel, archive=str(copy), target=str(target))
    with pytest.raises(CompanionRefusalError) as other:
        call(panel_emergency.start_emergency_copy, panel, disk=str(stick))

    assert (second.value.code, other.value.code) == ("job_running", "restore_running")
    assert call(panel_restore.close_restore, panel)["status"] == "running"
    held.set()
    assert _wait(panel)["status"] == "done"
    assert copy_to(panel, stick)["status"] == "done"
    ended = panel_emergency._SLOT.job
    assert ended is not None
    ended.status = "running"
    with pytest.raises(CompanionRefusalError) as while_copying:
        call(panel_restore.start_restore, panel, archive=str(copy), target=str(target))
    assert while_copying.value.code == "job_running"


def test_a_second_datacron_cannot_take_the_same_folder(
    panel: Path,
    copy: Path,
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    reached = _at_file(monkeypatch, lambda _total: 1, held)
    call(panel_restore.start_restore, panel, archive=str(copy), target=str(target))
    assert reached.wait(JOB_SECONDS)

    # The other process knows nothing of this job: only the folder.
    second = panel_restore._Job(panel_restore._context(panel), str(copy), str(target))
    second.run()
    assert (second.answer()["reason"], second.answer()["status"]) == ("target", "failed")

    held.set()
    assert _wait(panel)["status"] == "done"


def test_a_folder_taken_between_the_check_and_the_start_is_left_alone(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = panel_restore._checked_folder

    def taken(text: str, in_use: list[Path]) -> Path:
        base = real(text, in_use)
        (base / "notes").mkdir(parents=True)
        return base

    monkeypatch.setattr(panel_restore, "_checked_folder", taken)

    assert _failed(_restore(panel, copy, target), "target") == {"path": str(target)}
    assert _files(target) == {}
    assert (target / "notes").is_dir()
    unchanged()


def _busy_move(monkeypatch: pytest.MonkeyPatch, times: int) -> list[Path]:
    """Refuse the move of a restored folder ``times`` times, as a scanner does."""
    real = replace_with_windows_retry
    refused: list[Path] = []

    def move(source: Path, target: Path) -> None:
        if ".dc-import-" in source.name and len(refused) < times:
            refused.append(source)
            raise PermissionError(errno.EACCES, "Access is denied")
        real(source, target)

    monkeypatch.setattr(restoring, "replace_with_windows_retry", move)
    monkeypatch.setattr(restoring, "_MOVE_PAUSE_SECONDS", 0.01)
    return refused


def test_a_file_held_at_the_end_is_waited_for(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = _busy_move(monkeypatch, 5)

    done = _restore(panel, copy, target)

    assert (done["status"], len(refused)) == ("done", 5)
    assert not list(target.glob(".dc-import-*"))


def test_cancel_works_while_the_folders_are_held(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = _busy_move(monkeypatch, 10**6)
    call(panel_restore.start_restore, panel, archive=str(copy), target=str(target))
    for _ in range(int(JOB_SECONDS * 100)):
        if len(refused) > 2:
            break
        threading.Event().wait(0.01)

    call(panel_restore.cancel_restore, panel)

    assert _wait(panel)["status"] == "stopped"
    assert not target.parent.exists()
    unchanged()


def test_a_stop_after_the_first_folder_is_in_place_moves_it_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "t1", tmp_path / "t2"
    for folder in (first, second):
        folder.mkdir()
        (folder / "f").write_text(folder.name, encoding="utf-8")
    real = replace_with_windows_retry

    def move(source: Path, target: Path) -> None:
        if source == second:
            raise PermissionError(errno.EACCES, "held")
        real(source, target)

    def stop() -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(restoring, "replace_with_windows_retry", move)
    with pytest.raises(KeyboardInterrupt):
        restoring._commit([(first, tmp_path / "a"), (second, tmp_path / "b")], 60.0, stop)

    assert (first / "f").is_file()
    assert not (tmp_path / "a").exists()


def test_without_patience_the_move_is_tried_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / ".dc-import-00000000"
    source.mkdir()
    refused = _busy_move(monkeypatch, 5)

    with pytest.raises(PermissionError):
        restoring._commit([(source, tmp_path / "a")], 0.0, restoring._go_on)

    assert len(refused) == 1


def test_the_zip_of_files_left_out_of_the_copy_is_named(
    panel: Path, copy: Path, target: Path
) -> None:
    beside = copy.with_name("Datacron-files.zip")
    beside.write_bytes(b"files the copy could not take")

    assert _restore(panel, copy, target)["result"]["aside"] == str(beside)


def test_a_copy_with_nothing_left_out_names_no_other_zip(
    panel: Path, copy: Path, target: Path
) -> None:
    assert _restore(panel, copy, target)["result"]["aside"] is None


def test_a_finished_restore_never_used_is_given_with_its_date(
    panel: Path, copy: Path, target: Path
) -> None:
    before = _look(panel)
    assert (before["waiting"], before["waiting_date"]) == (None, None)
    place = Path.home() / "Datacron"

    assert _restore(panel, copy, place)["status"] == "done"
    after = _look(panel)

    assert after["waiting"]["folder"] == str(place)
    moment = datetime.fromisoformat(after["waiting_date"])
    assert abs(moment.timestamp() - place.stat().st_mtime) < 2


# A folder that a drive uploads

_DRIVES = (
    "Proton Drive",
    "Google Drive",
    "Dropbox",
    "iCloudDrive",
    "Nextcloud",
    "pCloudDrive",
    "kDrive",
    "My Drive",
    "Mon Drive",
    "pCloud Drive",
    "Nextcloud2",
    "PROTON DRIVE",
    "my drive",
)


def _link(link: Path, folder: Path) -> None:
    """Make ``link`` lead to ``folder``; a junction needs no privilege on Windows."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(folder), str(link))
    else:
        link.symlink_to(folder, target_is_directory=True)


def _refusal(given: Path) -> dict[str, object]:
    with pytest.raises(panel_restore._FailedError) as caught:
        panel_restore._checked_folder(str(given), [])
    assert caught.value.reason == "target"
    return caught.value.params


@pytest.mark.parametrize("name", _DRIVES)
def test_a_folder_that_a_drive_uploads_is_refused_and_one_is_still_proposed(
    panel: Path,
    copy: Path,
    unchanged: Callable[[], None],
    tmp_path: Path,
    name: str,
) -> None:
    drive = tmp_path.resolve() / name
    drive.mkdir()
    given = drive / "mine" / "Datacron"

    params = _failed(_restore(panel, copy, given), "target")

    assert params == {"path": str(given), "online": str(drive)}
    assert list(drive.iterdir()) == []
    look = _look(panel)
    assert look["target"]
    assert not look["confined"]
    assert drive not in Path(look["target"]).parents
    unchanged()


@pytest.mark.parametrize("name", ["Dropbox receipts", "My Drive backup", "Notes"])
def test_a_folder_that_only_looks_like_a_drive_is_taken(tmp_path: Path, name: str) -> None:
    given = tmp_path.resolve() / name / "Datacron"

    assert panel_restore._checked_folder(str(given), []) == given


@pytest.mark.parametrize("name", ["Dropbox", "My Drive"])
def test_a_link_that_leads_into_a_drive_is_refused(tmp_path: Path, name: str) -> None:
    drive = tmp_path.resolve() / name
    drive.mkdir()
    link = tmp_path.resolve() / "shortcut"
    _link(link, drive)

    params = _refusal(link / "Datacron")

    assert params == {"path": str(link / "Datacron"), "online": str(drive)}
    assert list(drive.iterdir()) == []


@pytest.mark.parametrize("linked", [True, False], ids=["through a link", "typed"])
@pytest.mark.parametrize("place", ["share", "letter"])
def test_what_is_no_disk_of_this_computer_is_never_said_to_be_online(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str, linked: bool
) -> None:
    far = tmp_path.resolve() / "Dropbox" / "elsewhere"
    far.mkdir(parents=True)
    link = tmp_path.resolve() / "shortcut"
    _link(link, far)
    given = (link if linked else far) / "Datacron"
    monkeypatch.setattr(panel_restore, "sys", SimpleNamespace(platform="win32"))
    if place == "share":
        monkeypatch.setattr(
            panel_restore, "is_network_path", lambda path: "elsewhere" in Path(path).parts
        )
    else:
        monkeypatch.setattr(panel_restore, "on_disk_volume", lambda p: "elsewhere" not in p.parts)

    assert _refusal(given) == {"path": str(given)}


def _allow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *folders: Path) -> None:
    for folder in folders:
        folder.mkdir()
    listed = ", ".join(f"'{folder}'" for folder in folders)
    policy = tmp_path / "policy.yaml"
    policy.write_text(f"policy_version: 1\nallowed_write_roots: [{listed}]\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()


def test_an_allowed_folder_in_a_drive_cannot_receive_the_notes(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = tmp_path.resolve() / "Dropbox"
    _allow(tmp_path, monkeypatch, drive)

    look = _look(panel)
    assert (look["target"], look["confined"]) == ("", True)
    inside = drive / "Datacron"
    assert _failed(_restore(panel, copy, inside), "target") == {
        "path": str(inside),
        "online": str(drive),
        "confined": True,
    }
    assert _failed(_restore(panel, copy, target), "target") == {
        "path": str(target),
        "allowed": [],
        "confined": True,
    }
    assert list(drive.iterdir()) == []
    unchanged()


def test_the_folder_is_proposed_in_the_allowed_one_that_is_no_drive(
    panel: Path, copy: Path, target: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive, plain = tmp_path.resolve() / "Dropbox", tmp_path.resolve() / "kept"
    _allow(tmp_path, monkeypatch, drive, plain)

    look = _look(panel)

    assert (look["target"], look["confined"]) == (str(plain / "Datacron"), False)
    assert _failed(_restore(panel, copy, target), "target") == {
        "path": str(target),
        "allowed": [str(plain)],
    }


@pytest.mark.parametrize("linked", [False, True], ids=["listed", "through a link"])
def test_an_allowed_folder_on_a_share_cannot_receive_the_notes(
    panel: Path,
    copy: Path,
    target: Path,
    unchanged: Callable[[], None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    linked: bool,
) -> None:
    share = tmp_path.resolve() / "share"
    share.mkdir()
    listed = share
    if linked:
        listed = tmp_path.resolve() / "shortcut"
        _link(listed, share)
    policy = tmp_path / "policy.yaml"
    policy.write_text(f"policy_version: 1\nallowed_write_roots: ['{listed}']\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()
    monkeypatch.setattr(panel_restore, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(panel_restore, "is_network_path", lambda path: "share" in Path(path).parts)

    look = _look(panel)

    assert (look["target"], look["confined"]) == ("", True)
    assert _failed(_restore(panel, copy, target), "target") == {
        "path": str(target),
        "allowed": [],
        "confined": True,
    }
    assert list(share.iterdir()) == []
    unchanged()
