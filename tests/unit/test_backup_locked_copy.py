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
"""Making a locked copy: what it holds, what it leaves behind, what it never shows."""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any, cast

import pytest

from datacron.backup import BackupError, destinations, layout, locked, locked_copy, runner
from datacron.backup import archive as archiving
from datacron.backup import emergency as copying
from datacron.backup.archive import verify_archive
from datacron.backup.device import CHUNK_BYTES
from datacron.backup.phrase import Phrase
from datacron.backup.words import new_words, sheet_number
from datacron.core.durability import VaultLockBusyError
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults
from .emergency_disks import windows_error

_CREATED = datetime(2026, 12, 25, 15, 6).astimezone()
_INNER = "your-notes-open-next.zip"
_PUBLISHED_NOTE = Path(__file__).parents[1] / "fixtures" / "locked" / "note-2026.1226.00.txt"


@pytest.fixture(autouse=True)
def temporary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The temporary folder of the copy, where the readable archive is: it ends empty."""
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    yield folder
    assert [path.name for path in folder.iterdir()] == []


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    made.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    made.write("_memory/alpha.md", "# Alpha\n\nsecond\n")
    (made.vault / "Adhérents é \U0001f600.md").write_text("Élodie\n", encoding="utf-8")
    (made.vault / f"{'long' * 45}.md").write_text("long\n", encoding="utf-8")
    (made.vault / "photo.jpg").write_bytes(os.urandom(3000))
    repository = made.vault / "projet" / ".git"
    (repository / "objects").mkdir(parents=True)
    (repository / "refs").mkdir()
    (repository / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repository / "config").write_text("[core]\n", encoding="utf-8")
    return made


@pytest.fixture
def place(tmp_path: Path) -> Path:
    made = tmp_path / "place"
    made.mkdir()
    return made.resolve()


@pytest.fixture
def phrase() -> Phrase:
    return new_words("fr")


class Followed:
    """Record what a copy says, and stop it at one step."""

    def __init__(self, stop_at: str = "", amounts: int = 0) -> None:
        self.stop_at = stop_at
        self.skip = amounts
        self.steps: list[str] = []
        self.amounts: list[tuple[str, int, int]] = []
        self.counted = 0
        self.is_sealed = False

    def check(self) -> None:
        if self.stop_at and self.steps and self.steps[-1] == self.stop_at:
            assert not self.is_sealed
            here = sum(1 for step, _done, _total in self.amounts if step == self.stop_at)
            if here >= self.skip:
                raise copying.CopyStoppedError

    def step(self, name: str) -> None:
        if not self.steps or self.steps[-1] != name:
            self.steps.append(name)

    def amount(self, done: int, total: int) -> None:
        self.amounts.append((self.steps[-1], done, total))

    def files(self, count: int) -> None:
        self.counted = count

    def sealed(self) -> None:
        self.is_sealed = True


def _make(
    vaults: Vaults,
    folder: Path,
    phrase: Phrase,
    *,
    progress: Followed | None = None,
    system: str = "NTFS",
    locale: str = "en",
) -> locked_copy.LockedResult:
    return locked_copy.make_locked_copy(
        folder,
        vaults.vault,
        vaults.memory,
        vaults.settings,
        phrase=phrase,
        system=system,
        locale=locale,
        progress=progress or Followed(),
        created=_CREATED,
    )


def _failed(vaults: Vaults, folder: Path, phrase: Phrase, **options: Any) -> Any:
    with pytest.raises(copying.CopyFailedError) as caught:
        _make(vaults, folder, phrase, **options)
    return caught.value


def _inner(path: Path, phrase: Phrase, target: Path) -> Path:
    with locked.opened(path, phrase) as view:
        view.prove()
        view.seek(0)
        target.write_bytes(view.read())
    return target


def _names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def test_the_copy_holds_everything_and_opens_with_the_words(
    vaults: Vaults, place: Path, phrase: Phrase, tmp_path: Path
) -> None:
    progress = Followed()

    result = _make(vaults, place, phrase, progress=progress)

    assert result.sheet == sheet_number(phrase)
    assert result.path.name == f"Datacron-locked-copy-2026-12-25-15h06-sheet-{result.sheet}.zip"
    assert locked.is_locked_name(result.path.name) == result.sheet
    assert _names(place) == sorted([result.path.name, locked_copy.NOTE_NAME])
    assert result.size == result.path.stat().st_size
    assert (result.text, result.in_use, result.missing, result.outside) == (True, False, [], [])
    assert result.checked is (os.name == "nt")
    with zipfile.ZipFile(result.path) as outer:
        assert outer.namelist() == [_INNER]
    built = _inner(result.path, phrase, tmp_path / "inner.zip")
    manifest = verify_archive(built)
    held = {entry.name for entry in manifest.files}
    assert {"docs/Adhérents é \U0001f600.md", "docs/photo.jpg", "docs/projet/.git/HEAD"} <= held
    assert any(name.startswith("memory/.datacron/history/") for name in held)
    assert result.files == len(manifest.files) == progress.counted
    assert progress.is_sealed
    assert progress.steps == ["preparing", "packing", "writing", "checking", "finishing"]
    last = [row for row in progress.amounts if row[0] == "checking"]
    assert last[-1][1] == last[-1][2]


def test_a_foreign_program_opens_it(
    vaults: Vaults, place: Path, phrase: Phrase, tmp_path: Path
) -> None:
    program = shutil.which("7z") or shutil.which("7zz")
    if program is None and Path("C:/Program Files/7-Zip/7z.exe").is_file():
        program = "C:/Program Files/7-Zip/7z.exe"
    if program is None:
        pytest.skip("7-Zip is not on this computer")
    result = _make(vaults, place, phrase)
    out = tmp_path / "out"

    subprocess.run(
        [program, "x", "-y", f"-p{phrase.text}", f"-o{out}", str(result.path)],
        check=True,
        capture_output=True,
    )

    assert verify_archive(out / _INNER).files


def test_names_a_zip_cannot_take_and_files_that_cannot_be_read_are_listed(
    vaults: Vaults, place: Path, phrase: Phrase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = archiving._stable_read
    real_part = archiving.validate_entry_path

    def read(path: Path, *args: Any) -> Any:
        if path.name == "photo.jpg":
            raise PermissionError(errno.EACCES, "bad sector")
        return real(path, *args)

    def validate(name: str) -> None:
        if name.endswith("\U0001f600.md"):
            raise BackupError("backup.error.unsafe_path", path=name)
        real_part(name)

    monkeypatch.setattr(archiving, "_stable_read", read)
    monkeypatch.setattr(archiving, "validate_entry_path", validate)

    result = _make(vaults, place, phrase)

    missing = {name for name, _folder in result.missing}
    assert "docs/photo.jpg" in missing
    assert _names(place) == sorted([result.path.name, locked_copy.NOTE_NAME])
    monkeypatch.setattr(archiving, "validate_entry_path", real_part)
    built = _inner(result.path, phrase, tmp_path / "inner.zip")
    with zipfile.ZipFile(built) as inner:
        listed = json.loads(inner.read("manifest.json"))["problems"]
    assert {f"{row['role']}/{row['path']}" for row in listed} == missing


def test_a_new_folder_is_made_and_the_second_copy_takes_another_name(
    vaults: Vaults, place: Path, phrase: Phrase
) -> None:
    folder = place / "Datacron Locked Copies"
    first = _make(vaults, folder, phrase, locale="fr")
    note = folder / locked_copy.NOTE_NAME
    note.write_bytes(b"mine")

    second = _make(vaults, folder, phrase, locale="fr")

    assert first.path.name.startswith("Datacron-copie-verrouillee-")
    assert second.path.name == first.path.stem + " (2).zip"
    assert locked.is_locked_name(second.path.name) == first.sheet
    assert note.read_bytes() == b"mine"
    assert second.text is True


def test_the_text_is_in_both_languages_without_words_or_path(
    vaults: Vaults, place: Path, phrase: Phrase
) -> None:
    _make(vaults, place, phrase)

    text = (place / locked_copy.NOTE_NAME).read_bytes().decode("utf-8-sig")

    assert text.startswith(t("backup.locked.note_title", locale="fr"))
    assert text.index("SANS DATACRON") < text.index("WITHOUT DATACRON")
    assert str(place) not in text
    assert phrase.text not in text


def _published() -> bytes:
    """The bytes version 2026.1226.00 wrote; the fixture is kept with plain line ends."""
    text = _PUBLISHED_NOTE.read_text(encoding="utf-8")
    return text.replace("\n", "\r\n").encode("utf-8-sig")


def test_the_published_text_is_known_by_its_digest() -> None:
    digest = hashlib.sha256(_published()).hexdigest()

    assert digest in locked_copy._OLD_NOTE_DIGESTS
    assert len(_published()) < locked_copy._NOTE_READ_BYTES
    assert locked_copy._note() != _published()


def test_a_published_text_left_untouched_is_brought_up_to_date(
    vaults: Vaults, place: Path, phrase: Phrase
) -> None:
    note = place / locked_copy.NOTE_NAME
    note.write_bytes(_published())

    result = _make(vaults, place, phrase)

    assert note.read_bytes() == locked_copy._note()
    assert result.text is True
    assert _names(place) == sorted([result.path.name, locked_copy.NOTE_NAME])


def test_a_replacement_that_fails_keeps_the_old_text(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = place / locked_copy.NOTE_NAME
    note.write_bytes(_published())
    real = os.replace
    refused: list[str] = []

    def replace(source: Any, target: Any) -> None:
        if Path(target).name == locked_copy.NOTE_NAME:
            refused.append(str(target))
            raise OSError(errno.ENOSPC, "no room")
        real(source, target)

    monkeypatch.setattr(os, "replace", replace)

    result = _make(vaults, place, phrase)

    assert refused
    assert note.read_bytes() == _published()
    assert result.text is True
    assert _names(place) == sorted([result.path.name, locked_copy.NOTE_NAME])


def test_a_text_too_large_is_left_alone_and_not_read(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = place / locked_copy.NOTE_NAME
    note.write_bytes(_published())
    monkeypatch.setattr(locked_copy, "_NOTE_READ_BYTES", len(_published()) - 1)
    opening = Path.open
    opened: list[str] = []

    def followed(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.name == locked_copy.NOTE_NAME:
            opened.append(path.name)
        return opening(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", followed)
        result = _make(vaults, place, phrase)

    assert opened == []
    assert note.read_bytes() == _published()
    assert result.text is True


def test_a_text_kept_online_only_is_not_opened(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = place / locked_copy.NOTE_NAME
    note.write_bytes(_published())
    monkeypatch.setattr(locked_copy, "cloud_only", lambda _status: True)

    assert locked_copy._leave_note(place) is True
    assert note.read_bytes() == _published()


def test_a_folder_under_the_name_of_the_text_is_left_alone(place: Path) -> None:
    (place / locked_copy.NOTE_NAME).mkdir()

    assert locked_copy._leave_note(place) is True
    assert (place / locked_copy.NOTE_NAME).is_dir()


def test_a_link_under_the_name_of_the_text_is_left_alone(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = place / locked_copy.NOTE_NAME
    note.write_bytes(_published())
    # Making a real link needs a right Windows rarely gives: the look reports one.
    look = os.lstat

    def linked(path: Any, *args: Any, **kwargs: Any) -> Any:
        status = look(path, *args, **kwargs)
        if Path(path).name != locked_copy.NOTE_NAME:
            return status
        return SimpleNamespace(st_mode=stat.S_IFLNK, st_size=status.st_size)

    monkeypatch.setattr(os, "lstat", linked)

    assert locked_copy._leave_note(place) is True
    assert note.read_bytes() == _published()


def test_a_text_that_cannot_be_read_is_left_alone(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = place / locked_copy.NOTE_NAME
    note.write_bytes(_published())
    opening = Path.open

    def refuse(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.name == locked_copy.NOTE_NAME:
            raise PermissionError(errno.EACCES, "held")
        return opening(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", refuse)
        assert locked_copy._leave_note(place) is True

    assert note.read_bytes() == _published()


def test_a_text_that_cannot_be_written_is_not_a_failed_copy(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "no room")

    monkeypatch.setattr(copying, "_write_text", fail)

    result = _make(vaults, place, phrase)

    assert result.text is False
    assert _names(place) == [result.path.name]


def test_a_leftover_of_the_other_language_is_removed_once_stale(
    vaults: Vaults, place: Path, phrase: Phrase
) -> None:
    stamp = "2026-01-01-10h00"
    old = place / f".Datacron-copie-verrouillee-{stamp}-feuille-1234.zip.{'0' * 32}.partial"
    fresh = place / f".Datacron-locked-copy-{stamp}-sheet-1234 (2).zip.{'1' * 32}.partial"
    old.write_bytes(b"x")
    fresh.write_bytes(b"x")
    then = time.time() - 3 * 24 * 3600
    os.utime(old, (then, then))

    _make(vaults, place, phrase)

    assert not old.exists()
    assert fresh.exists()


@pytest.mark.parametrize(
    ("step", "after"),
    [
        ("preparing", 0),
        ("packing", 0),
        ("packing", 2),
        ("writing", 0),
        ("writing", 1),
        ("checking", 0),
        ("checking", 1),
        ("checking", 2),
    ],
)
@pytest.mark.parametrize("new", [False, True])
def test_a_cancel_at_each_step_leaves_nothing(
    vaults: Vaults, place: Path, phrase: Phrase, step: str, after: int, new: bool
) -> None:
    folder = place / "new" if new else place
    progress = Followed(step, after)

    with pytest.raises(copying.CopyStoppedError) as caught:
        _make(vaults, folder, phrase, progress=progress)

    assert progress.steps[-1] == step
    assert caught.value.left == "nothing"
    assert _names(place) == []


def test_a_disk_that_leaves_is_named_and_a_partial_file_may_remain(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = [False]
    real = destinations.bounded_look

    def look(subject: tuple[str, ...], probe: Any, *, seconds: float) -> Any:
        return None if gone[0] else real(subject, probe, seconds=seconds)

    def pull(*_args: object) -> None:
        gone[0] = True
        raise windows_error(21)

    monkeypatch.setattr("datacron.backup.emergency.bounded_look", look)
    monkeypatch.setattr(locked_copy, "device_digest", pull)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("gone", "partial")


def test_a_place_whose_parent_is_gone_is_not_made_again(
    vaults: Vaults, tmp_path: Path, phrase: Phrase
) -> None:
    failure = _failed(vaults, tmp_path / "unplugged" / "Datacron Locked Copies", phrase)

    assert (failure.reason, failure.left) == ("gone", "nothing")
    assert not (tmp_path / "unplugged").exists()


@pytest.mark.parametrize(("together", "where"), [(False, "place"), (True, "computer")])
def test_no_room_at_the_place_is_said_before_the_first_byte(
    vaults: Vaults,
    place: Path,
    phrase: Phrase,
    monkeypatch: pytest.MonkeyPatch,
    together: bool,
    where: str,
) -> None:
    monkeypatch.setattr(destinations, "same_volume", lambda _first, _second: together)
    real = shutil.disk_usage

    def usage(path: Any) -> Any:
        found = real(path)
        return found._replace(free=10) if Path(path) == place else found

    monkeypatch.setattr(shutil, "disk_usage", usage)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.where, failure.free, failure.left) == (
        "full",
        where,
        10,
        "nothing",
    )
    assert failure.needed > 0
    assert _names(place) == []


def test_a_disk_that_fills_while_written_leaves_nothing(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destinations, "same_volume", lambda _first, _second: False)

    def full(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "no room")

    monkeypatch.setattr(copying._Sink, "flush_to_disk", full)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.where, failure.left) == ("full", "place", "nothing")
    assert _names(place) == []


def test_a_full_temporary_folder_is_about_the_computer(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "no room")

    monkeypatch.setattr(archiving, "new_temporary_folder", full)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.where) == ("full", "computer")
    assert failure.needed > 0
    assert _names(place) == []


@pytest.mark.parametrize(("system", "refused"), [("FAT32", True), ("NTFS", False), ("", False)])
def test_a_fat32_disk_refuses_above_its_limit(
    vaults: Vaults,
    place: Path,
    phrase: Phrase,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    refused: bool,
) -> None:
    monkeypatch.setattr(copying, "_FAT_LIMIT", 1000)
    monkeypatch.setattr(destinations, "on_disk_volume", lambda _path: True)

    if not refused:
        assert _make(vaults, place, phrase, system=system).path.is_file()
        return
    failure = _failed(vaults, place, phrase, system=system)

    assert (failure.reason, failure.where, failure.left) == ("fat32", "place", "nothing")
    assert _names(place) == []


def test_a_drive_that_only_says_fat32_is_not_refused(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(copying, "_FAT_LIMIT", 1000)
    monkeypatch.setattr(destinations, "_platform", lambda: "win32")
    monkeypatch.setattr(destinations, "on_disk_volume", lambda _path: False)

    assert _make(vaults, place, phrase, system="FAT32").path.is_file()


@pytest.mark.parametrize("broken", ["configuration", "identities", "not a vault", "half"])
def test_a_vault_datacron_refuses_is_never_copied_readable(
    vaults: Vaults, place: Path, phrase: Phrase, broken: str
) -> None:
    sidecar = vaults.base / ".datacron"
    if broken == "configuration":
        (sidecar / "VAULT.yaml").write_text("{ not: [yaml", encoding="utf-8")
    elif broken == "identities":
        (sidecar / "ulids.json").write_text("[[[", encoding="utf-8")
    elif broken == "not a vault":
        (sidecar / "VAULT.yaml").unlink()
    else:
        vaults.base.rename(vaults.base.with_name("unplugged"))

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("refused", "nothing")
    assert failure.detail
    assert _names(place) == []


def test_a_copy_read_back_differently_is_never_kept(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(locked_copy, "device_digest", lambda *_args: ("0" * 64, True))

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("differs", "nothing")
    assert _names(place) == []


def test_locks_that_stay_held_do_not_stop_the_copy(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_args: object, **_kwargs: object) -> Any:
        raise VaultLockBusyError("held")

    monkeypatch.setattr(archiving, "hold_sidecar_lock", busy)
    monkeypatch.setattr(copying, "_LOCK_WAIT_SECONDS", 0.2)

    assert _make(vaults, place, phrase).in_use is True


@pytest.fixture
def records() -> Iterator[list[str]]:
    seen: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(f"{record.getMessage()} {record.args!r} {record.__dict__!r}")

    handler = Keep(level=logging.DEBUG)
    roots = [logging.getLogger(), logging.getLogger("datacron")]
    for root in roots:
        root.addHandler(handler)
    yield seen
    for root in roots:
        root.removeHandler(handler)


@pytest.mark.parametrize("fails", [False, True])
def test_no_word_is_ever_shown_or_written(
    vaults: Vaults,
    place: Path,
    phrase: Phrase,
    tmp_path: Path,
    records: list[str],
    monkeypatch: pytest.MonkeyPatch,
    fails: bool,
) -> None:
    shown = ""
    if fails:

        def full(*_args: object) -> None:
            raise OSError(errno.ENOSPC, "no room")

        monkeypatch.setattr(locked_copy, "device_digest", full)
        failure = _failed(vaults, place, phrase)
        shown = "".join(traceback.format_exception(failure)) + repr(failure) + failure.detail
    else:
        result = _make(vaults, place, phrase)
        locked_copy.remember(vaults.base, result)
        shown = repr(result)
    words = phrase.text.encode("ascii")

    assert records or not fails
    assert phrase.text not in shown + "".join(records)
    for path in (path for path in tmp_path.rglob("*") if path.is_file()):
        assert words not in path.read_bytes(), path


def test_the_last_copy_is_remembered_per_vault(
    vaults: Vaults, place: Path, phrase: Phrase, tmp_path: Path
) -> None:
    assert locked_copy.last_copy(vaults.base) is None
    result = _make(vaults, place, phrase)

    locked_copy.remember(vaults.base, result)

    last = locked_copy.last_copy(vaults.base)
    assert last == locked_copy.LastCopy(_CREATED, place, result.path.name, result.sheet)
    assert locked_copy.last_copy(tmp_path) is None


@pytest.mark.parametrize("content", [b"[[[", b"[]", b'{"x": 1}', b"\xff\xfe", None])
def test_a_memory_that_cannot_be_read_is_as_none(
    vaults: Vaults, place: Path, phrase: Phrase, content: bytes | None
) -> None:
    path = locked_copy._last_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if content is None:
        path.mkdir()
    else:
        path.write_bytes(content)

    assert locked_copy.last_copy(vaults.base) is None
    locked_copy.remember(vaults.base, _make(vaults, place, phrase))
    assert (locked_copy.last_copy(vaults.base) is None) is (content is None)


# The proof of what was written


def test_a_content_that_differs_behind_a_right_file_digest_is_never_kept(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = locked.lock

    class Altered:
        def __init__(self, source: IO[bytes]) -> None:
            self.source, self.done = source, False

        def read(self, size: int = -1) -> bytes:
            data = self.source.read(size)
            if data and not self.done:
                self.done = True
                return bytes([data[0] ^ 1]) + data[1:]
            return data

    def lock(source: Any, *args: Any, **kwargs: Any) -> str:
        return real(cast("IO[bytes]", Altered(source)), *args, **kwargs)

    monkeypatch.setattr(locked_copy, "lock", lock)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("differs", "nothing")
    assert _names(place) == []


def test_a_copy_with_a_wrong_code_is_never_announced(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = locked.lock

    def lock(source: IO[bytes], size: int, sink: Any, *args: Any, **kwargs: Any) -> str:
        real(source, size, sink, *args, **kwargs)
        sink.flush()
        (partial,) = place.glob(".*.partial")
        data = bytearray(partial.read_bytes())
        data[data.rindex(b"PK\x01\x02") - 1] ^= 1  # the last byte of the code
        partial.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    monkeypatch.setattr(locked_copy, "lock", lock)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("differs", "nothing")
    assert _names(place) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing modes")
def test_a_reader_that_holds_the_file_does_not_lose_the_copy(
    vaults: Vaults, place: Path, phrase: Phrase, tmp_path: Path
) -> None:
    handles: list[int] = []

    class Holding(Followed):
        def check(self) -> None:
            if sys.platform == "win32" and self.steps[-1:] == ["checking"] and not handles:
                import ctypes
                from ctypes import wintypes

                (partial,) = place.glob(".*.partial")
                create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
                create.restype = wintypes.HANDLE
                # Read, shared with readers and deleters, not with writers; open existing.
                handle = create(str(partial), 0x80000000, 0x1 | 0x4, None, 3, 0, None)
                assert handle != wintypes.HANDLE(-1).value
                handles.append(handle)

    try:
        result = _make(vaults, place, phrase, progress=Holding())
        assert handles
        with pytest.raises(PermissionError):
            result.path.open("r+b")
    finally:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            for handle in handles:
                ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))

    assert _names(place) == sorted([result.path.name, locked_copy.NOTE_NAME])
    assert verify_archive(_inner(result.path, phrase, tmp_path / "inner.zip")).files


def test_a_flush_that_truly_fails_keeps_nothing(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_path: Path) -> None:
        raise OSError(errno.EIO, "bad block")

    monkeypatch.setattr(locked_copy, "flush_file", fail)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("disk", "nothing")
    assert _names(place) == []


def test_a_file_that_takes_the_name_meanwhile_is_left_alone(
    vaults: Vaults, place: Path, phrase: Phrase
) -> None:
    taken: list[Path] = []

    class Taking(Followed):
        def check(self) -> None:
            if self.steps[-1:] == ["checking"] and not taken:
                (partial,) = place.glob(".*.partial")
                taken.append(place / partial.name[1:].rsplit(".", 2)[0])
                taken[0].write_bytes(b"of somebody else")

    result = _make(vaults, place, phrase, progress=Taking())

    assert taken[0].read_bytes() == b"of somebody else"
    assert result.path.name == f"{taken[0].stem} (2).zip"


def test_the_rename_itself_refuses_a_name_that_is_taken(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _make(vaults, place, phrase)
    held = first.path.read_bytes()
    real = locked_copy._free_name
    looks: list[Path] = []

    def look(folder: Path, name: str) -> Path:
        looks.append(folder / name)
        return first.path if len(looks) < 4 else real(folder, name)

    class Looking(Followed):
        def step(self, name: str) -> None:
            if name == "checking":
                monkeypatch.setattr(locked_copy, "_free_name", look)
            super().step(name)

    second = _make(vaults, place, phrase, progress=Looking())

    assert len(looks) == 4

    assert first.path.read_bytes() == held
    assert second.path != first.path


# What is said of a failure


@pytest.mark.parametrize(("number", "reason"), [(19, "protected"), (5, "denied")])
def test_a_place_that_takes_no_file_is_said_before_the_notes_are_gathered(
    vaults: Vaults,
    place: Path,
    phrase: Phrase,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    reason: str,
) -> None:
    real = Path.open

    def refuse(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.parent == place:
            raise windows_error(number)
        return real(self, *args, **kwargs)

    def gather(*_args: object, **_kwargs: object) -> None:
        pytest.fail("the notes were gathered")

    monkeypatch.setattr(Path, "open", refuse)
    monkeypatch.setattr(locked_copy, "export_archive", gather)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == (reason, "nothing")


def test_no_folder_of_the_notes_left_is_its_own_reason(
    vaults: Vaults, place: Path, phrase: Phrase
) -> None:
    vaults.base.rename(vaults.base.with_name("unplugged"))
    vaults.vault.rename(vaults.vault.with_name("unplugged too"))

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("no_folder", "nothing")
    assert _names(place) == []


def test_an_archive_that_cannot_be_read_back_is_not_blamed_on_the_place(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = locked.lock

    class Broken:
        def read(self, _size: int = -1) -> bytes:
            raise OSError(errno.EIO, "bad block")

    def lock(source: Any, *args: Any, **kwargs: Any) -> str:
        source._stream = Broken()
        return real(source, *args, **kwargs)

    monkeypatch.setattr(locked_copy, "lock", lock)

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("other", "nothing")
    assert "bad block" in failure.detail
    assert _names(place) == []


def test_an_error_after_the_copy_has_its_name_is_still_a_success(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = runner.export_archive

    def late(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise OSError(errno.EIO, "while tidying up")

    monkeypatch.setattr(locked_copy, "export_archive", late)

    result = _make(vaults, place, phrase)

    assert result.path.is_file()


def test_a_folder_refused_by_the_policy_gives_other(
    vaults: Vaults,
    place: Path,
    phrase: Phrase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = SimpleNamespace(force_read_only=False, allowed_write_roots=[tmp_path / "only"])
    monkeypatch.setattr(layout, "load_system_policy", lambda: (None, policy))

    failure = _failed(vaults, place, phrase)

    assert (failure.reason, failure.left) == ("other", "nothing")
    assert _names(place) == []


def test_a_folder_inside_the_notes_gives_other(vaults: Vaults, phrase: Phrase) -> None:
    failure = _failed(vaults, vaults.vault / "inside", phrase)

    assert (failure.reason, failure.left) == ("other", "nothing")
    assert not (vaults.vault / "inside").exists()


def test_a_folder_that_cannot_be_listed_after_a_stop_may_hold_something(
    vaults: Vaults, place: Path, phrase: Phrase, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.listdir

    class Stopped(Followed):
        def check(self) -> None:
            if self.steps[-1:] == ["checking"]:
                monkeypatch.setattr(os, "listdir", listed)
                raise copying.CopyStoppedError

    def listed(path: Any = ".") -> list[str]:
        if Path(path) == place:
            raise PermissionError(errno.EACCES, "refused")
        return real(path)

    with pytest.raises(copying.CopyStoppedError) as caught:
        _make(vaults, place, phrase, progress=Stopped())
    monkeypatch.setattr(os, "listdir", real)

    assert caught.value.left == "partial"


def test_the_entry_carries_the_time_of_the_copy(
    vaults: Vaults, place: Path, phrase: Phrase
) -> None:
    label = locked.read_label(_make(vaults, place, phrase).path)

    assert label is not None
    assert label.written == _CREATED.replace(tzinfo=None)


def test_a_single_folder_of_notes_is_copied(tmp_path: Path, place: Path, phrase: Phrase) -> None:
    single = make_vaults(tmp_path / "single")
    single.write("_memory/alpha.md", "# Alpha\n")

    result = _make(single, place, phrase)

    built = _inner(result.path, phrase, tmp_path / "inner.zip")
    assert any(entry.name.endswith("_memory/alpha.md") for entry in verify_archive(built).files)
    assert result.missing == []


# Where a folder is


@pytest.mark.parametrize(
    ("parts", "online", "top"),
    [
        (("OneDrive - Club", "a"), "yes", 1),
        (("Proton Drive", "me", "My files"), "yes", 1),
        (("Library", "CloudStorage", "Box-me", "a"), "yes", 3),
        (("Library", "Mobile Documents", "a"), "yes", 2),
        (("plain", "a"), "maybe", 0),
        (("Dropbox (Personal)", "a"), "yes", 1),
        (("Club Dropbox", "a"), "yes", 1),
        (("Nextcloud2", "a"), "yes", 1),
        (("Dropbox receipts", "a"), "maybe", 0),
    ],
)
def test_what_is_uploaded_is_told_by_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parts: tuple[str, ...], online: str, top: int
) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")
    monkeypatch.setattr(destinations, "_mount_table", dict)
    folder = tmp_path.joinpath(*parts)

    assert destinations.sent_online(folder) == online
    expected = tmp_path.joinpath(*parts[:top]) if top else None
    assert destinations.account_root(folder) == expected


def test_a_removable_disk_is_not_uploaded_and_a_virtual_letter_is_an_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "win32")
    monkeypatch.setattr(destinations, "removable_drives", lambda: [Path("Q:\\")])
    monkeypatch.setattr(destinations, "_bus_type", lambda _root: 0)
    monkeypatch.setattr(destinations, "on_disk_volume", lambda path: str(path)[0] == "Q")
    monkeypatch.setattr(destinations, "volume_name", lambda _root: ("", "FAT32", 0))
    stick, virtual = Path("Q:\\x"), Path("R:\\My Drive")

    assert destinations.sent_online(stick) == "no"
    assert destinations.sent_online(virtual) == "maybe"
    assert destinations.account_root(stick) is None
    if os.name == "nt":
        assert destinations.account_root(virtual) == Path("R:\\")
    assert destinations.file_system_of(stick) == "FAT32"


@pytest.mark.parametrize(
    ("system", "online"),
    [
        ("fuse.rclone", "maybe"),
        ("davfs", "maybe"),
        ("fuse.davfs", "maybe"),
        ("cifs", "maybe"),
        ("nfs4", "maybe"),
        ("vfat", "no"),
        ("fuseblk", "no"),
    ],
)
def test_only_a_disk_mounted_under_media_can_be_taken_away(
    monkeypatch: pytest.MonkeyPatch, system: str, online: str
) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")
    table = {str(Path("/media/me/KEY")): (system, False)}
    monkeypatch.setattr(destinations, "_mount_table", lambda: table)
    monkeypatch.setattr(destinations, "_can_be_taken_away", lambda _folder: True)

    assert destinations.sent_online(Path("/media/me/KEY/a")) == online


def test_the_file_system_is_that_of_the_longest_mount(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")
    table = {str(Path("/")): ("ext4", False), str(Path("/media/me/KEY")): ("vfat", False)}
    monkeypatch.setattr(destinations, "_mount_table", lambda: table)

    assert destinations.file_system_of(Path("/media/me/KEY/a")) == "vfat"
    assert destinations.file_system_of(Path("/home/me")) == "ext4"
    assert destinations.limits_file_size(Path("/media/me/KEY"), "vfat")


def test_downloads_and_desktop_follow_the_desktop_of_linux(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")
    home = Path.home()
    assert destinations.downloads_folder() == home / "Downloads"
    config = Path(os.environ["XDG_CONFIG_HOME"])
    config.mkdir(parents=True, exist_ok=True)
    (config / "user-dirs.dirs").write_text(
        '# c\nXDG_DOWNLOAD_DIR="$HOME/Recus"\nXDG_DESKTOP_DIR="$HOME/"\n', encoding="utf-8"
    )

    assert destinations.downloads_folder() == home / "Recus"
    assert destinations.desktop_folder() == home / "Desktop"


# The figures of the two long steps


def test_packing_says_how_far_the_archive_is_and_never_under_the_writer_locks(
    vaults: Vaults, place: Path, phrase: Phrase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = archiving._writer_locks
    held: list[bool] = []

    @contextmanager
    def locks(*args: Any) -> Iterator[None]:
        with real(*args):
            held.append(True)
            try:
                yield
            finally:
                held.pop()

    class Watched(Followed):
        def amount(self, done: int, total: int) -> None:
            assert not held
            super().amount(done, total)

    monkeypatch.setattr(archiving, "_writer_locks", locks)
    progress = Watched()

    result = _make(vaults, place, phrase, progress=progress)

    told = [(done, total) for step, done, total in progress.amounts if step == "packing"]
    built = _inner(result.path, phrase, tmp_path / "inner.zip")
    expected = sum(entry.size for entry in verify_archive(built).files)
    assert told[0] == (0, expected)
    assert told[-1] == (expected, expected)
    assert [done for done, _total in told] == sorted(done for done, _total in told)
    assert len(told) > 2


def test_the_check_is_counted_in_the_size_of_the_copy(
    vaults: Vaults, place: Path, phrase: Phrase
) -> None:
    (vaults.vault / "film.bin").write_bytes(os.urandom(3 * CHUNK_BYTES))
    progress = Followed()

    result = _make(vaults, place, phrase, progress=progress)

    told = [(done, total) for step, done, total in progress.amounts if step == "checking"]
    assert {total for _done, total in told} == {result.size}
    dones = [done for done, _total in told]
    assert dones == sorted(dones)
    assert dones[-1] == result.size
    # Three readings told as one: the first one ends about a third of the way.
    assert any(result.size // 4 < done < result.size // 2 for done in dones)


_DEEP_COPY = """
import sys
from datetime import datetime
from pathlib import Path

from datacron.backup import locked, locked_copy
from datacron.backup.words import new_words
from tests.unit import backup_default_windows_child as windows
from tests.unit.backup_vaults import make_vaults
from tests.unit.test_backup_locked_copy import Followed

root, folder = Path(sys.argv[1]), Path(sys.argv[2])
vaults = make_vaults(root / "s", dual=True)
vaults.write("_memory/alpha.md", "# Alpha\\n")
phrase = new_words("en")
windows._wide(folder.parent).mkdir(parents=True)
windows._control(root / "control")
names = []
for _ in range(2):
    result = locked_copy.make_locked_copy(
        folder,
        vaults.vault,
        vaults.memory,
        vaults.settings,
        phrase=phrase,
        system="NTFS",
        locale="en",
        progress=Followed(),
        created=datetime(2026, 12, 25, 15, 6).astimezone(),
    )
    assert len(str(result.path)) > 260, len(str(result.path))
    assert not str(result.path).startswith(windows._PREFIX), result.path
    assert result.text
    with locked.opened(windows._wide(result.path), phrase) as view:
        view.prove()
    names.append(result.path.name)
assert names[1] != names[0], names
left = sorted(path.name for path in windows._wide(folder).iterdir())
assert left == sorted([*names, locked_copy.NOTE_NAME]), left
print("scenario passed")
"""


@pytest.mark.skipif(sys.platform != "win32", reason="the path limit of Windows")
@pytest.mark.parametrize("length", [230, 262])
def test_a_copy_is_made_in_a_deep_folder_with_long_paths_off(tmp_path: Path, length: int) -> None:
    root = Path(tempfile.gettempdir()).resolve() / f"deep{length}"
    # Too long for the names put in it, then also too long to be made by its plain path.
    folder = root / ("z" * 60) / ("y" * (length - len(str(root)) - 62))
    done = subprocess.run(
        [sys.executable, "-c", _DEEP_COPY, str(root), str(folder)],
        cwd=Path(__file__).resolve().parents[2],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(locked_copy.__file__).resolve().parents[2]),
            "PYTHONUTF8": "1",
            "TEMP": str(tmp_path),
            "TMP": str(tmp_path),
        },
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    try:
        assert done.returncode == 0, done.stdout + done.stderr
        assert "scenario passed" in done.stdout
    finally:
        shutil.rmtree(f"\\\\?\\{root}", ignore_errors=True)


_DEEP_EXPORT = """
import sys
from pathlib import Path

from datacron.backup import runner
from tests.unit import backup_default_windows_child as windows
from tests.unit.backup_vaults import make_vaults

root, folder = Path(sys.argv[1]), Path(sys.argv[2])
vaults = make_vaults(root / "s", dual=True)
windows._control(root / "control")


def gathered(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("the notes were gathered")


runner.snapshot_vault = gathered
try:
    runner.export_archive(folder / "a.zip", vaults.sources(), vaults.settings)
except OSError:
    print("refused at once")
assert not windows._wide(folder).exists()
"""


@pytest.mark.skipif(sys.platform != "win32", reason="the path limit of Windows")
def test_a_plain_export_to_a_folder_too_deep_is_refused_at_once(tmp_path: Path) -> None:
    root = Path(tempfile.gettempdir()).resolve() / "plain262"
    folder = root / ("z" * 60) / ("y" * (262 - len(str(root)) - 62))
    done = subprocess.run(
        [sys.executable, "-c", _DEEP_EXPORT, str(root), str(folder)],
        cwd=Path(__file__).resolve().parents[2],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(locked_copy.__file__).resolve().parents[2]),
            "PYTHONUTF8": "1",
            "TEMP": str(tmp_path),
            "TMP": str(tmp_path),
        },
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    try:
        assert done.returncode == 0, done.stdout + done.stderr
        assert "refused at once" in done.stdout
    finally:
        shutil.rmtree(f"\\\\?\\{root}", ignore_errors=True)
