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
"""Getting the notes back: what a worn stick, a managed computer and a second use need."""

from __future__ import annotations

import asyncio
import ctypes
import dataclasses
import errno
import os
import sys
import threading
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from datacron.backup import archive as archiving
from datacron.backup import destinations
from datacron.backup import restore as restoring
from datacron.companion import emergency as panel_emergency
from datacron.companion import restore as panel_restore
from datacron.core.config import reset_settings_cache
from datacron.core.durability import replace_with_windows_retry
from datacron.core.policy import ENV_POLICY_FILE

from .backup_vaults import Vaults
from .emergency_disks import JOB_SECONDS, Disks, call, copy_to, windows_error
from .test_backup_commands import _private_backup_settings
from .test_companion_restore import (
    _failed,
    _look,
    _restore,
    _vaults,
    disks,
    held,
    stick,
    target,
)

__all__ = ["_private_backup_settings", "disks", "held", "stick", "target"]

_WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="a lock of Windows")
_BIG_BYTES = 256 * 1024


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = _vaults(tmp_path, dual=True)
    # Far larger than what is read ahead: a place inside it can be refused alone.
    (made.vault / "walk.bin").write_bytes(os.urandom(_BIG_BYTES))
    return made


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    from .test_companion_restore import _panel

    return _panel(vaults, tmp_path)


@pytest.fixture
def copy(panel: Path, stick: Path) -> Path:
    job = copy_to(panel, stick)
    assert job["status"] == "done"
    call(panel_emergency.close_emergency_copy, panel)
    (found,) = stick.glob("Datacron */Datacron-copy.zip")
    return found


@contextmanager
def _refused_read(path: Path, offset: int, length: int) -> Iterator[None]:
    """Make Windows refuse to read a place of ``path``, as a bad sector does."""
    if sys.platform == "win32":
        import msvcrt

        with path.open("r+b") as stream:
            stream.seek(offset)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, length)
            try:
                yield
            finally:
                stream.seek(offset)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, length)
    else:
        yield


def _middle_of_the_big_file(copy: Path) -> int:
    with zipfile.ZipFile(copy) as opened:
        info = opened.getinfo("docs/walk.bin")
        return info.header_offset + info.compress_size // 2


def _directory_start(copy: Path) -> int:
    with zipfile.ZipFile(copy) as opened:
        return int(vars(opened)["start_dir"])


# A worn stick


@_WINDOWS_ONLY
def test_a_place_that_cannot_be_read_is_told_as_damage(
    panel: Path, copy: Path, target: Path
) -> None:
    with _refused_read(copy, _middle_of_the_big_file(copy), 1):
        assert _look(panel)["chosen"] == str(copy)
        params = _failed(_restore(panel, copy, target), "damaged")

    assert (params["path"], params["unreadable"]) == (str(copy), True)
    assert params["explorer_opens"] is True
    assert not target.parent.exists()


@_WINDOWS_ONLY
def test_a_copy_whose_list_cannot_be_read_stays_listed(
    panel: Path, copy: Path, target: Path
) -> None:
    with _refused_read(copy, _directory_start(copy), 8):
        listed = _look(panel)
        typed = _look(panel, str(copy))
        params = _failed(_restore(panel, copy, target), "damaged")

    (row,) = listed["copies"]
    assert (row["state"], row["unreadable"], row["explorer_opens"]) == ("damaged", True, False)
    assert typed["also"]["kind"] == "file"
    assert params["unreadable"] is True


@pytest.mark.parametrize(
    "failure",
    [
        windows_error(23, errno.EACCES),
        windows_error(27),
        windows_error(1392),
        OSError(errno.EIO, "I/O error"),
        OSError(errno.EINVAL, "Invalid argument"),
    ],
    ids=["23", "27", "1392", "EIO", "EINVAL"],
)
def test_every_read_error_of_a_worn_disk_is_damage(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch, failure: OSError
) -> None:
    def read(*_arguments: object) -> bytes:
        raise failure

    monkeypatch.setattr(archiving, "_copy_member", read)

    assert _failed(_restore(panel, copy, target), "damaged")["unreadable"] is True


def test_a_file_that_is_no_zip_is_not_a_damaged_copy(
    panel: Path, copy: Path, target: Path, tmp_path: Path
) -> None:
    beside = [copy.with_name("LISEZ-MOI - READ ME.txt"), copy.with_name("Datacron-Setup.exe")]
    beside[1].write_bytes(b"MZ not really a program")
    for path in beside:
        assert path.is_file()
        rows = {row["path"]: row["state"] for row in _look(panel, str(path))["copies"]}
        assert rows[str(path)] == "foreign", path
        assert _failed(_restore(panel, path, target), "foreign") == {"path": str(path)}
    cut = tmp_path / "club.dat"
    cut.write_bytes(copy.read_bytes()[:200])

    assert _failed(_restore(panel, cut, target), "damaged")["unreadable"] is False


def test_a_damaged_list_of_files_leaves_windows_able_to_open_it(
    panel: Path, copy: Path, target: Path
) -> None:
    with zipfile.ZipFile(copy) as opened:
        info = opened.getinfo("manifest.json")
    content = bytearray(copy.read_bytes())
    start = info.header_offset + 30 + len("manifest.json")
    content[start : start + 8] = b"\xff" * 8
    copy.write_bytes(bytes(content))

    (row,) = _look(panel)["copies"]
    params = _failed(_restore(panel, copy, target), "damaged")

    assert (row["state"], row["explorer_opens"]) == ("damaged", True)
    assert params["explorer_opens"] is True


@pytest.mark.parametrize("name", ["docs/walk.md", "docs/l'Alpe.md", 'docs/l\'"Alpe".md'])
def test_the_damaged_file_is_named_whatever_its_quotes(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    def read(*_arguments: object) -> bytes:
        raise zipfile.BadZipFile(f"Bad CRC-32 for file {name!r}")

    monkeypatch.setattr(archiving, "_copy_member", read)

    assert _failed(_restore(panel, copy, target), "damaged")["file"] == name


# The look


def test_a_renamed_copy_is_found_on_the_stick_and_in_its_folder(panel: Path, copy: Path) -> None:
    renamed = copy.rename(copy.with_name("Notes du club 2026.zip"))
    with zipfile.ZipFile(renamed.with_name("photos.zip"), "w") as other:
        other.writestr("walk.jpg", "x")

    for listed in (_look(panel), _look(panel, str(renamed.parent))):
        assert [row["path"] for row in listed["copies"]] == [str(renamed)]
        assert listed["chosen"] == str(renamed)


def test_a_typed_folder_says_that_its_copies_are_kept_online(
    panel: Path, copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path.resolve() / "Datacron Backups"
    folder.mkdir()
    kept = folder / "datacron-0000000a-20990101T100000Z-0000000a-full.zip"
    kept.write_bytes(copy.read_bytes())
    monkeypatch.setattr(panel_restore, "cloud_only", lambda _status: True)

    listed = _look(panel, str(folder))

    assert [(row["path"], row["state"]) for row in listed["copies"]] == [(str(kept), "online")]
    assert listed["chosen"] is None


def test_a_silent_disk_hides_no_copy_of_another(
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
    real = destinations.volume_name

    def volume(root: Path) -> tuple[str, str, int] | None:
        if root == asleep:
            held.wait(30)
        return real(root)

    monkeypatch.setattr(destinations, "volume_name", volume)
    monkeypatch.setattr(panel_restore, "_LOOK_SECONDS", 4.0)

    for _press in range(2):
        listed = _look(panel)
        assert listed["looking"] is True
        assert [row["path"] for row in listed["copies"]] == [str(copy)]


def test_the_folder_of_the_backups_on_a_listed_disk_is_read_once(
    panel: Path, stick: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups = stick / "Datacron Backups"
    backups.mkdir()
    (backups / "datacron-0000000a-20990101T100000Z-0000000a-full.zip").write_bytes(
        copy.read_bytes()
    )
    monkeypatch.setattr(panel_restore, "_known_folders", lambda: [backups])
    real = panel_restore._in_folder
    read: list[Path] = []

    def counted(folder: Path, **options: Any) -> list[dict[str, Any]]:
        read.append(folder)
        return real(folder, **options)

    monkeypatch.setattr(panel_restore, "_in_folder", counted)

    assert len(_look(panel)["copies"]) == 2
    assert read.count(backups) == 1


def test_a_slow_proposal_does_not_hold_the_look(
    panel: Path, copy: Path, monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    def slow(_context: object) -> str:
        held.wait(30)
        return ""

    monkeypatch.setattr(panel_restore, "_proposal", slow)
    monkeypatch.setattr(panel_restore, "_LOOK_SECONDS", 2.0)

    listed = _look(panel)

    assert (listed["target"], listed["looking"], listed["chosen"]) == ("", True, str(copy))


# A restore found again


def _used(folder: str) -> None:
    index = Path(folder) / "memory" / ".datacron" / "index"
    index.mkdir(parents=True, exist_ok=True)
    (index / "datacron.db").write_bytes(b"")


def _restored(panel: Path, copy: Path) -> dict[str, Any]:
    done = _restore(panel, copy, _look(panel)["target"])
    assert done["status"] == "done", done
    call(panel_restore.close_restore, panel)
    result: dict[str, Any] = done["result"]
    return result


def test_the_restore_offered_again_is_the_last_one_never_used(panel: Path, copy: Path) -> None:
    first = _restored(panel, copy)
    second = _restored(panel, copy)

    waiting = _look(panel)["waiting"]
    assert waiting["folder"] == second["folder"]
    _used(second["folder"])
    assert _look(panel)["waiting"]["folder"] == first["folder"]
    _used(first["folder"])
    assert _look(panel)["waiting"] is None


def test_a_restore_older_than_the_one_in_use_is_not_offered(
    panel: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _restored(panel, copy)
    second = _restored(panel, copy)
    os.utime(first["folder"], (1, 1))
    monkeypatch.setattr(panel_restore, "live_roots", lambda: [Path(second["vault"])])
    monkeypatch.setattr(
        panel_restore,
        "_context",
        _using(panel_restore._context, Path(second["vault"])),
    )

    assert _look(panel)["waiting"] is None


def _using(real: Callable[..., Any], folder: Path) -> Callable[..., Any]:
    def context(profile_path: Path | None) -> Any:
        return dataclasses.replace(real(profile_path), current=(folder,))

    return context


# A managed computer


def _policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *roots: Path) -> None:
    policy = tmp_path / "policy.yaml"
    listed = ", ".join(f"'{root}'" for root in roots)
    policy.write_text(f"policy_version: 1\nallowed_write_roots: [{listed}]\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()


def test_the_folder_proposed_is_one_the_organization_allows(
    panel: Path, copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = tmp_path.resolve() / "Data"
    allowed.mkdir()
    _policy(tmp_path, monkeypatch, allowed)

    proposed = _look(panel)["target"]
    assert proposed == str(allowed / "Datacron")
    refused = str(Path.home() / "Datacron")
    params = _failed(_restore(panel, copy, refused), "target")
    assert params == {"path": refused, "allowed": [str(allowed)]}
    call(panel_restore.close_restore, panel)

    done = _restore(panel, copy, proposed)
    assert done["status"] == "done", done
    assert _look(panel)["waiting"]["folder"] == proposed


@pytest.mark.parametrize(
    "failure",
    [PermissionError(errno.EACCES, "Access is denied"), windows_error(206)],
    ids=["no right", "too long"],
)
def test_a_folder_that_cannot_be_made_is_the_target(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch, failure: OSError
) -> None:
    real = Path.mkdir

    def mkdir(path: Path, *arguments: Any, **options: Any) -> None:
        if path.name == "notes" and path.parent == target:
            raise failure
        real(path, *arguments, **options)

    monkeypatch.setattr(Path, "mkdir", mkdir)

    assert _failed(_restore(panel, copy, target), "target") == {"path": str(target)}
    assert not target.parent.exists()


def test_nothing_is_written_on_a_stick_that_holds_the_copy(
    panel: Path, copy: Path, stick: Path
) -> None:
    for given in (stick / "Mes notes", copy.parent / "Datacron"):
        assert _failed(_restore(panel, copy, given), "target") == {"path": str(given)}
        assert not given.exists()
        call(panel_restore.close_restore, panel)


def test_a_damaged_profile_still_protects_the_notes_beside_the_target(
    tmp_path: Path, copy: Path
) -> None:
    damaged = tmp_path / "damaged.json"
    damaged.write_text("{", encoding="utf-8")
    documents = tmp_path.resolve() / "documents"
    (documents / "walks").mkdir(parents=True)
    (documents / "walks" / "may.md").write_text("# May\n", encoding="utf-8")

    given = documents / "Retour"
    assert _failed(_restore(damaged, copy, given), "target") == {"path": str(given)}
    assert not given.exists()


# The job


def test_a_disk_that_sleeps_is_waited_for(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = panel_restore._is_file
    slept: list[Path] = []

    def asleep(path: Path) -> bool:
        if path == copy and not slept:
            slept.append(path)
            threading.Event().wait(1.0)
        return real(path)

    monkeypatch.setattr(panel_restore, "_THERE_SECONDS", 0.2)
    monkeypatch.setattr(panel_restore, "_is_file", asleep)

    assert _restore(panel, copy, target)["status"] == "done"


def test_the_wait_for_a_sleeping_disk_can_be_cancelled(
    panel: Path,
    copy: Path,
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    reached = threading.Event()

    def asleep(_path: Path) -> bool:
        reached.set()
        held.wait(30)
        return True

    monkeypatch.setattr(panel_restore, "_is_file", asleep)
    call(panel_restore.start_restore, panel, archive=str(copy), target=str(target))
    assert reached.wait(JOB_SECONDS)

    call(panel_restore.cancel_restore, panel)
    job = panel_emergency._SLOT.restore
    assert isinstance(job, panel_restore._Job)
    job.join(5.0)

    assert job.status == "stopped"


def test_a_disk_filled_and_emptied_again_gives_no_figures(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(*_arguments: object) -> bytes:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(archiving, "_copy_member", read)

    params = _failed(_restore(panel, copy, target), "room")

    assert params["free"] >= params["needed"]
    assert params["filled"] is True


def _handle(folder: Path) -> list[Callable[[], object]]:
    """Hold a folder as another program does; return what lets it go."""
    releases: list[Callable[[], object]] = []
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        handle = kernel32.CreateFileW(str(folder), 0x80000000, 3, None, 3, 0x02000000, None)
        assert handle != ctypes.c_void_p(-1).value
        releases.append(partial(kernel32.CloseHandle, ctypes.c_void_p(handle)))
    return releases


@_WINDOWS_ONLY
def test_a_held_notes_folder_is_waited_for(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = restoring._commit
    timers: list[threading.Timer] = []

    def commit(*arguments: Any) -> None:
        (release,) = _handle(target / "notes")
        timers.append(threading.Timer(2.0, release))
        timers[-1].start()
        real(*arguments)

    monkeypatch.setattr(restoring, "_commit", commit)

    job = _restore(panel, copy, target)
    timers[0].join()

    assert job["status"] == "done", job


def _held_during_the_move(monkeypatch: pytest.MonkeyPatch, seconds: float | None) -> list[Any]:
    """Refuse the move while a restored file is open; let it go after ``seconds``."""
    real = replace_with_windows_retry
    streams: list[Any] = []

    def move(source: Path, destination: Path) -> None:
        if ".dc-import-" not in source.name:
            real(source, destination)
            return
        if not streams:
            found = next(path for path in source.rglob("*") if path.is_file())
            streams.append(found.open("rb"))
            if seconds is not None:
                threading.Timer(seconds, streams[0].close).start()
        raise PermissionError(errno.EACCES, "Access is denied")

    monkeypatch.setattr(restoring, "replace_with_windows_retry", move)
    monkeypatch.setattr(panel_restore, "_MOVE_SECONDS", 0.1)
    return streams


@_WINDOWS_ONLY
@pytest.mark.parametrize("released", [False, True], ids=["held", "released"])
def test_what_stays_behind_is_said(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch, released: bool
) -> None:
    monkeypatch.setattr(panel_restore, "_CLEAN_SECONDS", 3.0)
    streams = _held_during_the_move(monkeypatch, 1.0 if released else None)
    try:
        job = _restore(panel, copy, target)
    finally:
        for stream in streams:
            stream.close()

    assert job["status"] == "failed", job
    if released:
        assert "left" not in job
        assert not target.parent.exists()
    else:
        assert job["left"] == str(target)


def test_a_refused_job_leaves_alone_what_another_is_writing(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = panel_restore._checked_folder
    theirs = target / ".dc-import-0a1b2c3d"

    def taken(text: str, in_use: list[Path]) -> Path:
        base = real(text, in_use)
        (base / "notes").mkdir(parents=True)
        theirs.mkdir()
        return base

    monkeypatch.setattr(panel_restore, "_checked_folder", taken)
    monkeypatch.setattr(panel_restore, "_CLEAN_SECONDS", 0.5)

    job = _restore(panel, copy, target)

    assert _failed(job, "target") == {"path": str(target)}
    assert theirs.is_dir()
    assert "left" not in job


def test_files_restored_under_another_name_are_said(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = restoring.import_archive

    def renaming(*arguments: Any, **options: Any) -> Any:
        result = real(*arguments, **options)
        return dataclasses.replace(result, renamed=(("docs/mai.md", "docs/mai (2).md"),))

    monkeypatch.setattr(panel_restore, "import_archive", renaming)

    done = _restore(panel, copy, target)

    assert done["result"]["renamed"] == {"count": 1, "names": ["docs/mai (2).md"]}


def test_a_path_that_cannot_be_expanded_is_still_told(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.expanduser

    def expanduser(path: Path) -> Path:
        if str(path).startswith("~nobody"):
            raise RuntimeError("Could not determine home directory")
        return real(path)

    monkeypatch.setattr(Path, "expanduser", expanduser)

    assert _failed(_restore(panel, "~nobody/a.zip", target), "gone") == {"path": "~nobody/a.zip"}
    call(panel_restore.close_restore, panel)
    assert _failed(_restore(panel, copy, "~nobody"), "target") == {"path": "~nobody"}
    assert _look(panel, "~nobody")["also"]["kind"] == "missing"


def test_a_thread_that_cannot_start_takes_no_slot(
    panel: Path, copy: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_job: object) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(panel_restore._Job, "start", refuse)

    with pytest.raises(RuntimeError):
        asyncio.run(
            panel_restore.start_restore(
                {"archive": str(copy), "target": str(target)}, profile_path=panel
            )
        )

    assert panel_emergency._SLOT.restore is None
