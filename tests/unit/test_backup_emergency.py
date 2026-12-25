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
"""What an emergency copy holds, what it does when Datacron or the disk refuses."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from datacron import companion as companion_module
from datacron.backup import archive as archiving
from datacron.backup import device
from datacron.backup import emergency as copying
from datacron.backup.archive import SHORTENED_LIST_NAME
from datacron.cli import app
from datacron.companion import emergency as panel_emergency
from datacron.companion.api import companion_i18n_bundle
from datacron.companion.folders import CompanionRefusalError
from datacron.core.durability import VaultLockBusyError
from datacron.core.paths import extended_length_path
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults
from .emergency_disks import (
    Disks,
    call,
    copy_to,
    fail_writes,
    make_people,
    only_folder,
    pretend,
    readable,
    wait_until,
    windows_error,
)
from .test_audit_20261221_companion import _profile
from .test_backup_commands import _private_backup_settings
from .test_backup_visibility import _companion_profile

__all__ = ["_private_backup_settings"]

_NOTE = "docs/Adhérents.md"
_HEAD = "docs/projet/.git/HEAD"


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


@pytest.fixture(autouse=True)
def disks(monkeypatch: pytest.MonkeyPatch, stick: Path) -> Disks:
    return pretend(monkeypatch, removable=[stick])


@pytest.fixture
def installer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    made = tmp_path / "app" / copying.INSTALLER_NAME
    made.parent.mkdir()
    made.write_bytes(os.urandom(4096))
    monkeypatch.setattr(copying, "installer_here", lambda: made)
    return made


def _text(folder: Path) -> str:
    return (folder / copying.README_NAME).read_bytes().decode("utf-8-sig")


def _restore(folder: Path, target: Path) -> None:
    """Run the command the text on the disk gives for macOS and Linux, in folders of this test."""
    (line,) = {line.strip() for line in _text(folder).split("\r\n") if "datacron import" in line}
    words = [word.strip("'") for word in shlex.split(line, posix=False)][1:]
    words[1] = str(folder / copying.ARCHIVE_NAME)
    words = [word.replace("~/Datacron", str(target)) for word in words]
    result = CliRunner().invoke(app, words)
    assert result.exit_code == 0, f"{result.output}\n{result.exception!r}"


# What is copied


def test_the_copy_holds_both_folders_their_history_and_git(
    vaults: Vaults, panel: Path, stick: Path, tmp_path: Path
) -> None:
    done = copy_to(panel, stick)
    folder = only_folder(stick)
    entries = readable(folder, copying.ARCHIVE_NAME)

    assert (done["status"], done["plain"], done["unlocked"]) == ("done", False, False)
    assert done["checked"] is (sys.platform == "win32")
    assert {_NOTE, _HEAD, "docs/photo.jpg", "memory/_memory/alpha.md"} <= set(entries)
    assert any(name.startswith("memory/.datacron/history/") for name in entries)
    _restore(folder, tmp_path / "other-computer")
    restored = tmp_path / "other-computer" / "notes" / "Adhérents.md"
    assert restored.read_bytes() == (vaults.vault / "Adhérents.md").read_bytes()


def test_the_command_of_the_text_restores_a_person_with_one_folder(
    stick: Path, tmp_path: Path
) -> None:
    person = make_vaults(tmp_path / "person")
    for number in range(30):
        person.write(f"_memory/note-{number}.md", f"# Note {number}\n\nthe club\n")
    panel = _profile(tmp_path, vault_path=str(person.vault), ui_language="fr")

    done = copy_to(panel, stick)
    folder = only_folder(stick)

    assert (done["status"], done["plain"]) == ("done", False)
    assert "--memory-vault" not in _text(folder)
    assert _text(folder).startswith("COPIE D'URGENCE")
    _restore(folder, tmp_path / "other-computer")
    assert (tmp_path / "other-computer" / "notes" / "_memory" / "note-7.md").is_file()


def test_a_second_copy_gets_its_own_folder_and_touches_nothing(panel: Path, stick: Path) -> None:
    copy_to(panel, stick)
    first = only_folder(stick)
    before = {path.name: path.read_bytes() for path in first.iterdir()}
    call(panel_emergency.close_emergency_copy, panel)

    second = copy_to(panel, stick)

    assert second["folder"] != first.name
    assert {path.name: path.read_bytes() for path in first.iterdir()} == before


def test_two_folders_of_the_same_minute_are_numbered(stick: Path) -> None:
    now = datetime.now().astimezone()

    names = [copying.new_folder(stick, now).name for _ in range(3)]

    assert names[1:] == [f"{names[0]} (2)", f"{names[0]} (3)"]


def test_the_installer_goes_on_the_disk_and_the_text_names_it(
    panel: Path, stick: Path, installer: Path
) -> None:
    done = copy_to(panel, stick)
    folder = only_folder(stick)

    assert done["installer"] is True
    assert (folder / copying.INSTALLER_NAME).read_bytes() == installer.read_bytes()
    assert 'Double-click "Datacron-Setup.exe"' in _text(folder)


def test_without_the_installer_the_text_says_where_to_get_it(panel: Path, stick: Path) -> None:
    done = copy_to(panel, stick)

    assert done["installer"] is False
    assert "releases/latest" in _text(only_folder(stick))


def test_an_installer_that_cannot_be_read_never_fails_the_copy(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    broken = tmp_path / "broken" / copying.INSTALLER_NAME
    broken.mkdir(parents=True)  # opening it fails
    monkeypatch.setattr(copying, "installer_here", lambda: broken)

    done = copy_to(panel, stick)

    assert (done["status"], done["installer"]) == ("done", False)
    assert not (only_folder(stick) / copying.INSTALLER_NAME).exists()


def test_the_text_is_for_windows_notepad_in_both_languages_without_the_hard_words(
    panel: Path, stick: Path
) -> None:
    copy_to(panel, stick)
    raw = (only_folder(stick) / copying.README_NAME).read_bytes()
    text = _text(only_folder(stick))
    prose = "\n".join(line for line in text.split("\r\n") if "datacron import" not in line)

    assert copying.README_NAME.isascii()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert "\n" not in text.replace("\r\n", "")
    assert text.index("DATACRON EMERGENCY COPY") < text.index("COPIE D'URGENCE")
    assert text.index("TO READ THE NOTES AT ONCE") < text.index("GET EVERYTHING BACK")
    assert "Whoever has this disk can read everything" in text
    assert "Toute personne qui a ce disque peut tout lire" in text
    for word in ("vault", "archive", "manifest", "repository"):
        assert word not in prose.casefold()
    assert not set(prose) & set("\u2013\u2014\u2019\u2026\u00ab\u00bb\u201c\u201d")


def test_a_text_that_cannot_be_written_leaves_a_good_copy(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "no room")

    monkeypatch.setattr(copying, "_write_text", fail)

    done = copy_to(panel, stick)

    assert (done["status"], done["text"]) == ("done", False)
    assert readable(only_folder(stick), copying.ARCHIVE_NAME)


# The writers' locks


@pytest.fixture
def writer_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """An assistant keeps the writers' locks for ever."""

    def busy(*_args: object, **_kwargs: object) -> Any:
        raise VaultLockBusyError("held")

    monkeypatch.setattr(archiving, "hold_sidecar_lock", busy)


def test_locks_that_stay_held_do_not_stop_the_copy_and_it_says_so(
    panel: Path, stick: Path, writer_holds: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(copying, "_LOCK_WAIT_SECONDS", 0.3)

    done = copy_to(panel, stick)

    assert (done["status"], done["plain"], done["unlocked"]) == ("done", False, True)
    assert _NOTE in readable(only_folder(stick), copying.ARCHIVE_NAME)


def test_a_cancel_is_seen_while_the_locks_are_tried(
    panel: Path, stick: Path, writer_holds: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(copying, "_LOCK_WAIT_SECONDS", 60.0)
    tried = threading.Event()
    real: Any = vars(archiving)["hold_sidecar_lock"]

    def seen(*args: object, **kwargs: object) -> Any:
        tried.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(archiving, "hold_sidecar_lock", seen)
    call(panel_emergency.start_emergency_copy, panel, disk=str(stick))
    assert tried.wait(30)

    call(panel_emergency.cancel_emergency_copy, panel)

    wait_until(lambda: call(panel_emergency.get_emergency_progress, panel)["status"] == "stopped")
    assert list(stick.iterdir()) == []


# Datacron refuses the vault: a plain ZIP of every readable file


def _plain(panel: Path, stick: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    done = copy_to(panel, stick)
    assert (done["status"], done["plain"]) == ("done", True), done
    assert done["archive"] == copying.PLAIN_NAME
    assert done["detail"]
    return done, readable(only_folder(stick), copying.PLAIN_NAME)


def _config(vaults: Vaults) -> Path:
    return vaults.base / ".datacron" / "VAULT.yaml"


@pytest.mark.parametrize(
    "broken",
    ["configuration", "identities", "not a vault", "history"],
)
def test_a_vault_datacron_refuses_is_still_copied_file_by_file(
    vaults: Vaults, panel: Path, stick: Path, broken: str
) -> None:
    sidecar = vaults.base / ".datacron"
    if broken == "configuration":
        _config(vaults).write_text("{ not: [yaml", encoding="utf-8")
    elif broken == "identities":
        (sidecar / "ulids.json").write_text("[[[", encoding="utf-8")
    elif broken == "not a vault":
        _config(vaults).unlink()
    else:
        shutil.rmtree(sidecar / "history")
        (sidecar / "history").write_text("a file where a folder is expected", encoding="utf-8")

    done, entries = _plain(panel, stick)

    assert entries[_NOTE] == (vaults.vault / "Adhérents.md").read_bytes()
    assert entries["memory/_memory/alpha.md"]
    assert entries[_HEAD]
    assert done["missing_total"] == 0
    assert "datacron import" not in _text(only_folder(stick))


@pytest.mark.parametrize("name", ["VAULT.yaml", "operations.jsonl"])
def test_an_essential_file_datacron_cannot_read_does_not_stop_the_rest(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    real = archiving._stable_read

    def read(path: Path, *args: Any) -> Any:
        if path.name == name:
            raise PermissionError(errno.EACCES, "bad sector")
        return real(path, *args)

    monkeypatch.setattr(archiving, "_stable_read", read)

    _done, entries = _plain(panel, stick)

    assert entries[_NOTE]


@pytest.mark.parametrize("half", ["memory", "documents"])
def test_half_of_a_pair_known_to_the_panel_takes_the_other_half_too(
    vaults: Vaults, stick: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, half: str
) -> None:
    client = {"DATACRON_VAULT_ROOT": str(vaults.vault), "DATACRON_MEMORY_ROOT": str(vaults.base)}
    monkeypatch.setattr(
        "datacron.backup.layout.read_client_environments", lambda _vault: ([client], 0)
    )
    known = vaults.vault if half == "memory" else vaults.base
    panel = _profile(tmp_path, vault_path=str(known), ui_language="en")

    _done, entries = _plain(panel, stick)

    assert _NOTE in entries or "docs-2/Adhérents.md" in entries
    assert any(name.endswith("_memory/alpha.md") for name in entries)


@pytest.mark.parametrize(
    "failure",
    [
        PermissionError(errno.EACCES, "refused"),
        OSError(errno.ENOSPC, "the temporary disk is full"),
        ValueError("unforeseen"),
    ],
)
def test_whatever_stops_the_gathering_the_files_are_still_copied(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise failure

    monkeypatch.setattr(archiving, "new_temporary_folder", fail)

    _done, entries = _plain(panel, stick)

    assert entries[_NOTE]


def test_a_missing_folder_is_named_and_the_other_one_is_copied(
    vaults: Vaults, panel: Path, stick: Path
) -> None:
    vaults.base.rename(vaults.base.with_name("unplugged"))

    done, entries = _plain(panel, stick)

    assert entries[_NOTE]
    assert done["missing"] == [{"name": str(vaults.base), "folder": True}]
    assert done["missing_total"] == 1


def test_the_documents_folder_may_be_the_missing_one(
    vaults: Vaults, panel: Path, stick: Path
) -> None:
    vaults.vault.rename(vaults.vault.with_name("unplugged"))

    done, entries = _plain(panel, stick)

    assert entries["memory/_memory/alpha.md"]
    assert done["missing_total"] == 1


def test_a_file_that_cannot_be_read_is_named_and_the_rest_is_copied(
    vaults: Vaults, panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config(vaults).unlink()
    real = copying._source_chunks

    def chunks(path: Path) -> Iterator[bytes]:
        if path.name == "photo.jpg":
            raise OSError(errno.EIO, "bad sector")
        yield from real(path)

    monkeypatch.setattr(copying, "_source_chunks", chunks)

    done, entries = _plain(panel, stick)

    assert entries[_NOTE]
    assert "docs/photo.jpg" not in entries
    assert done["missing"] == [{"name": "docs/photo.jpg", "folder": False}]
    assert "docs/photo.jpg" in entries[copying.UNREAD_LIST_NAME].decode("utf-8-sig")


def test_every_name_of_the_plain_copy_can_be_shown_by_windows(
    vaults: Vaults, panel: Path, stick: Path
) -> None:
    _config(vaults).unlink()
    deep = vaults.vault
    for _level in range(3):
        deep = deep / ("très long dossier " * 5).strip()
    device_path = deep / ("n" * 40 + ".md")
    if sys.platform == "win32":
        device_path = Path("\\\\?\\" + str(device_path))
    device_path.parent.mkdir(parents=True)
    device_path.write_text("deep", encoding="utf-8")

    _done, entries = _plain(panel, stick)

    assert all(len(name.encode("utf-8")) <= 259 for name in entries)
    assert b"deep" in entries.values()
    assert SHORTENED_LIST_NAME in entries


def test_a_name_windows_cannot_write_gets_a_safe_one() -> None:
    names = ["docs/a:b.md", "docs/CON.txt", "docs/a_b.md", "docs/" + "é" * 200 + ".md"]

    safe = copying._plain_names(names)

    assert len(set(safe.values())) == len(names)
    for name in safe.values():
        archiving.validate_entry_path(name)


@pytest.mark.skipif(sys.platform != "win32", reason="asks the Windows shell")
def test_the_windows_shell_opens_the_plain_copy(vaults: Vaults, panel: Path, stick: Path) -> None:
    _config(vaults).unlink()
    _plain(panel, stick)
    path = str(only_folder(stick) / copying.PLAIN_NAME).replace("'", "''")
    script = f"(New-Object -ComObject Shell.Application).NameSpace('{path}').Items().Count"

    shell = shutil.which("powershell")
    assert shell is not None
    shown = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    assert int(shown.stdout.strip()) >= 2


# The disk


def _failed(panel: Path, stick: Path, reason: str, left: str = "nothing") -> dict[str, Any]:
    failed = copy_to(panel, stick)
    assert (failed["status"], failed["reason"], failed["left"]) == ("failed", reason, left), failed
    assert failed["message"]
    assert not list(stick.rglob("*.zip"))
    assert not list(stick.rglob(copying.README_NAME))
    return failed


@pytest.mark.parametrize(
    ("number", "reason"), [(19, "protected"), (5, "denied"), (112, "full"), (1117, "disk")]
)
@pytest.mark.parametrize("plain", [False, True])
def test_a_disk_that_refuses_a_write_says_why(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    reason: str,
    plain: bool,
) -> None:
    if plain:
        _config(vaults).unlink()

    def refuse() -> None:
        raise windows_error(number)

    fail_writes(monkeypatch, stick, refuse)

    _failed(panel, stick, reason)


@pytest.mark.parametrize(("number", "reason"), [(19, "protected"), (5, "denied")])
def test_a_disk_where_the_folder_cannot_be_made_is_an_immediate_answer(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, number: int, reason: str
) -> None:
    real = Path.mkdir

    def mkdir(path: Path, *args: Any, **kwargs: Any) -> None:
        if path.parent == stick:
            raise windows_error(number)
        real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)

    with pytest.raises(CompanionRefusalError) as caught:
        call(panel_emergency.start_emergency_copy, panel, disk=str(stick))

    assert caught.value.code == reason
    assert list(stick.iterdir()) == []


@pytest.mark.parametrize("plain", [False, True])
def test_a_disk_pulled_out_is_named_as_such_whatever_windows_answers(
    vaults: Vaults, panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, plain: bool
) -> None:
    if plain:
        _config(vaults).unlink()

    def pull() -> None:
        stick.rename(stick.with_name("pulled"))
        raise OSError(errno.EINVAL, "invalid argument")

    fail_writes(monkeypatch, stick, pull)

    failed = copy_to(panel, stick)

    assert (failed["status"], failed["reason"], failed["left"]) == ("failed", "gone", "folder")


def test_the_exact_size_is_judged_before_the_first_byte(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = shutil.disk_usage

    def full(path: Any) -> Any:
        found = real(path)
        return found._replace(free=10) if "stick" in str(path) else found

    monkeypatch.setattr(shutil, "disk_usage", full)
    written: list[bool] = []
    fail_writes(monkeypatch, stick, lambda: written.append(True))

    failed = _failed(panel, stick, "full")

    assert written == []
    assert failed["needed"] > failed["free"] == 10


@pytest.mark.parametrize("plain", [False, True])
def test_a_fat32_stick_refuses_a_file_above_its_limit(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    plain: bool,
) -> None:
    if plain:
        _config(vaults).unlink()
    disks.system = "FAT32"
    monkeypatch.setattr(copying, "_FAT_LIMIT", 100)

    _failed(panel, stick, "fat32")


@pytest.mark.parametrize("plain", [False, True])
def test_what_is_read_back_differently_is_never_kept(
    vaults: Vaults, panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, plain: bool
) -> None:
    if plain:
        _config(vaults).unlink()
    monkeypatch.setattr(archiving, "device_digest", lambda _path, _read: ("0" * 64, True))

    _failed(panel, stick, "differs")


def test_a_flush_that_fails_under_the_final_name_is_a_failed_copy(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_path: Path) -> None:
        raise OSError(errno.EIO, "flush failed")

    monkeypatch.setattr(archiving, "flush_file", fail)

    _failed(panel, stick, "disk")


def test_the_file_is_flushed_when_the_folder_cannot_be(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flushed: list[str] = []
    real = device.flush_file

    def flush(path: Path) -> None:
        flushed.append(path.name)
        real(path)

    monkeypatch.setattr(archiving, "flush_file", flush)
    monkeypatch.setattr("datacron.core.durability.flush_directory_entry", lambda _path: False)

    assert copy_to(panel, stick)["status"] == "done"
    assert flushed == [copying.ARCHIVE_NAME]


def test_a_disk_that_cannot_be_read_directly_is_not_said_to_be_checked(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(device, "_unbuffered", lambda _path: None)
    monkeypatch.setattr(device, "_UNBUFFERED_TRY_SECONDS", 0.1)

    done = copy_to(panel, stick)

    assert (done["status"], done["checked"]) == ("done", False)


@pytest.mark.parametrize("size", [0, 1, device.CHUNK_BYTES, device.CHUNK_BYTES + 1])
def test_the_read_from_the_disk_gives_the_ordinary_digest(tmp_path: Path, size: int) -> None:
    path = tmp_path / "file"
    path.write_bytes(os.urandom(size))
    read: list[int] = []

    digest, direct = device.device_digest(path, read.append)

    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert direct is (sys.platform == "win32")
    assert (read[-1] if read else 0) == size


# Names a plain ZIP must survive


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS refuses a name that is not UTF-8")
def test_a_name_that_is_not_text_does_not_cost_the_plain_copy(
    vaults: Vaults, panel: Path, stick: Path
) -> None:
    _config(vaults).unlink()
    (vaults.vault / "vieille photo \udce9t\udce9.jpg").write_bytes(b"old picture")

    _done, entries = _plain(panel, stick)

    assert entries[_NOTE]
    assert b"old picture" in entries.values()
    assert "\\udce9" in entries[SHORTENED_LIST_NAME].decode("utf-8-sig")


def test_a_list_that_cannot_be_written_never_costs_the_plain_copy(
    vaults: Vaults, panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config(vaults).unlink()
    (vaults.vault / "CON.notes.md").write_text("reserved", encoding="utf-8")

    def fail(*_args: object, **_kwargs: object) -> bytes:
        raise ValueError("unforeseen")

    monkeypatch.setattr(copying, "shortened_list", fail)

    _done, entries = _plain(panel, stick)

    assert entries[_NOTE]


@pytest.mark.usefixtures("swept")
def test_the_list_of_a_plain_copy_promises_no_import(
    vaults: Vaults, panel: Path, stick: Path
) -> None:
    _config(vaults).unlink()
    (vaults.vault / ("é" * 140 + ".md")[-120:]).write_text("long", encoding="utf-8")
    _raw(vaults.vault / "nom très long ").mkdir()
    _raw(vaults.vault / "nom très long " / "a.md").write_text("in", encoding="utf-8")
    if sys.platform != "win32":
        (vaults.vault / "why?.md").write_text("q", encoding="utf-8")
    else:
        (vaults.vault / ("très " * 40 + "long.md")).write_text("q", encoding="utf-8")

    _done, entries = _plain(panel, stick)

    listed = entries[SHORTENED_LIST_NAME].decode("utf-8-sig")
    assert "import" not in listed
    assert "too long" not in listed


def _raw(path: Path) -> Path:
    """The form under which Windows keeps a last space or dot."""
    return Path("\\\\?\\" + str(path)) if sys.platform == "win32" else path


@pytest.mark.usefixtures("swept")
def test_twins_that_end_with_a_space_or_a_dot_keep_their_own_content(
    vaults: Vaults, panel: Path, stick: Path
) -> None:
    _config(vaults).unlink()
    _raw(vaults.vault / "twin").write_bytes(b"THE FIRST FILE")
    _raw(vaults.vault / "twin ").write_bytes(b"THE SECOND FILE")
    for folder, name, content in (("out", "a.txt", b"PLAIN"), ("out.", "b.txt", b"DOTTED")):
        _raw(vaults.vault / folder).mkdir()
        _raw(vaults.vault / folder / name).write_bytes(content)

    done, entries = _plain(panel, stick)

    held = sorted(entries.values())
    for content in (b"THE FIRST FILE", b"THE SECOND FILE", b"PLAIN", b"DOTTED"):
        assert held.count(content) == 1, content
    assert done["missing_total"] == 0


@pytest.fixture
def swept(vaults: Vaults) -> Iterator[None]:
    """Remove the names that an ordinary deletion of Windows cannot."""
    yield
    shutil.rmtree(extended_length_path(vaults.vault), ignore_errors=True)


def _refused_names(vaults: Vaults) -> dict[str, bytes]:
    """Readable files whose name the usual copy cannot take."""
    name = "é" * 130 + ".md" if sys.platform == "win32" else "Pourquoi ?.md"
    (vaults.vault / name).write_bytes(b"a long question")
    _raw(vaults.vault / "sorties.").mkdir()
    _raw(vaults.vault / "sorties." / "lac.md").write_bytes(b"the lake")
    return {f"docs/{name}": b"a long question", "docs/sorties./lac.md": b"the lake"}


@pytest.mark.usefixtures("swept")
def test_the_usual_copy_leaves_no_readable_file_out_for_its_name(
    vaults: Vaults, panel: Path, stick: Path
) -> None:
    refused = _refused_names(vaults)

    done = copy_to(panel, stick)
    folder = only_folder(stick)
    aside = readable(folder, copying.PLAIN_NAME)

    assert (done["status"], done["plain"]) == ("done", False), done
    assert (done["missing"], done["missing_total"]) == ([], 0)
    assert (done["aside"], done["aside_file"]) == (len(refused), copying.PLAIN_NAME)
    for content in refused.values():
        assert content in aside.values()
    for name in aside:
        archiving.validate_entry_path(name)
    assert copying.PLAIN_NAME in _text(folder)
    assert "WARNING" not in _text(folder)


@pytest.mark.usefixtures("swept")
def test_files_that_cannot_be_put_aside_stay_named(
    vaults: Vaults, panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = _refused_names(vaults)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "no room")

    monkeypatch.setattr(copying, "_write_plain", fail)

    done = copy_to(panel, stick)

    assert (done["status"], done["aside"]) == ("done", 0)
    assert done["missing_total"] >= 1
    assert readable(only_folder(stick), copying.ARCHIVE_NAME)
    assert refused


# The other half that a client declares


@pytest.mark.parametrize("half", ["memory", "documents"])
def test_a_declared_half_that_is_not_there_is_said_to_be_missing(
    vaults: Vaults, stick: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, half: str
) -> None:
    client = {"DATACRON_VAULT_ROOT": str(vaults.vault), "DATACRON_MEMORY_ROOT": str(vaults.base)}
    monkeypatch.setattr(
        "datacron.backup.layout.read_client_environments", lambda _vault: ([client], 0)
    )
    known, gone = (vaults.vault, vaults.base) if half == "memory" else (vaults.base, vaults.vault)
    panel = _profile(tmp_path, vault_path=str(known), ui_language="en")
    gone.rename(gone.with_name("unplugged"))

    done, _entries = _plain(panel, stick)

    assert done["missing"] == [{"name": str(gone), "folder": True}]
    text = _text(only_folder(stick))
    assert "WARNING" in text
    assert str(gone) in text


# The words of the text on the disk


def test_the_text_names_only_the_folders_that_are_in_the_copy(
    vaults: Vaults, stick: Path, tmp_path: Path, installer: Path
) -> None:
    single = make_vaults(tmp_path / "single")
    single.write("_memory/walk.md", "# Walk\n\nby the river\n")
    (single.base / ".datacron" / "VAULT.yaml").write_text("{ not: [yaml", encoding="utf-8")
    panel = _profile(tmp_path, vault_path=str(single.vault), ui_language="en")

    _done, entries = _plain(panel, stick)

    text = _text(only_folder(stick))
    assert {name.split("/")[0] for name in entries} == {"docs"}
    assert '"memory"' not in text
    assert '"docs"' in text
    # The installer beside the text is said, and so are the other systems.
    assert copying.INSTALLER_NAME in text
    assert "ON A MAC OR ON LINUX" in text


def test_the_text_leads_to_the_notes_with_the_words_of_the_installer(
    panel: Path, stick: Path
) -> None:
    copy_to(panel, stick)
    text = _text(only_folder(stick))
    packaging = Path(__file__).resolve().parents[2] / "packaging" / "windows"
    iss = (packaging / "datacron-installer.iss").read_text("utf-8").split("\n")
    french = (packaging / "datacron-french.isl").read_text("utf-8-sig").split("\n")

    for key in ("VaultPageCaption", "MemoryCheck", "KeepConfig"):
        for prefix, lines in (("english.", iss), ("", french)):
            (line,) = [item for item in lines if item.startswith(f"{prefix}{key}=")]
            assert f'"{line.split("=", 1)[1].strip()}"' in text, key
    # The last page: its checkbox opens the panel on the folders just chosen.
    (offered,) = [item for item in iss if "Flags: postinstall" in item]
    assert 'Description: "{cm:OpenCompanion}"' in offered
    assert "--switch-to-preset" in offered
    for prefix, lines in (("english.", iss), ("", french)):
        (line,) = [item for item in lines if item.startswith(f"{prefix}OpenCompanion=")]
        assert f'"{line.split("=", 1)[1].strip()}"' in text
    assert 'then click "Finish".' in text
    assert 'puis cliquez sur "Terminer".' in text
    assert "~/Datacron/memory" in text
    assert "update Datacron" in text
    assert "mettre Datacron à jour" in text


@pytest.mark.parametrize("on_disk", [True, False])
def test_the_text_always_gives_the_address_of_the_installer(
    panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, on_disk: bool
) -> None:
    made = tmp_path / copying.INSTALLER_NAME
    made.write_bytes(b"setup")
    monkeypatch.setattr(copying, "installer_here", lambda: made if on_disk else None)

    copy_to(panel, stick)
    text = _text(only_folder(stick))

    assert "releases/latest" in text
    assert "other hands" not in text
    assert ("trust the person who gave you this disk" in text) is on_disk


def test_the_text_names_what_is_missing_itself(vaults: Vaults, stick: Path, tmp_path: Path) -> None:
    result = copying.CopyResult(stick)
    result.missing = [(f"docs/{number:02}.md", False) for number in range(23)]
    result.roles = ["docs"]

    text = copying.readme(
        locale="en",
        created=datetime.now().astimezone(),
        result=result,
        folders=[str(vaults.vault)],
        dual=False,
        not_copied=[],
    ).decode("utf-8-sig")

    assert "docs/00.md" in text
    assert "docs/19.md" in text
    assert "docs/20.md" not in text
    assert "3" in text.split("docs/19.md")[1].split("\r\n")[1]
    assert "manifest" not in text


# Stopping while one large file is packed or read


def test_a_cancel_stops_the_packing_of_one_large_file(
    vaults: Vaults, panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (vaults.vault / "film.bin").write_bytes(os.urandom(12 * 1024**2))
    real = archiving.Snapshot.chunks
    after: list[int] = []

    def chunks(snapshot: Any, item: Any) -> Iterator[bytes]:
        for chunk in real(snapshot, item):
            job = panel_emergency._SLOT.job
            if item.entry.path == "film.bin" and job is not None and job.current == "packing":
                if job.stop.is_set():
                    after.append(len(chunk))
                job.stop.set()
            yield chunk

    monkeypatch.setattr(archiving.Snapshot, "chunks", chunks)

    stopped = copy_to(panel, stick)

    assert stopped["status"] == "stopped"
    assert len(after) <= 2, len(after)


def test_the_check_of_an_archive_can_stop_inside_one_large_file(tmp_path: Path) -> None:
    made = make_vaults(tmp_path / "source")
    (made.vault / "film.bin").write_bytes(os.urandom(5 * 1024**2))
    out = tmp_path / "out.zip"
    result = CliRunner().invoke(
        app, ["export", str(out), "--vault", str(made.vault), "--include-docs"]
    )
    assert result.exit_code == 0, result.output
    asked: list[int] = []

    archiving.verify_archive(out, check=lambda: asked.append(1))

    assert len(asked) > 5 + len(archiving.read_manifest(out)[0].files)


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_sentences_name_no_cause_nor_system_they_cannot_know(language: str) -> None:
    unlocked = t("companion.emergency.unlocked", locale=language)
    denied = t("companion.errors.emergency_fail_denied", locale=language)

    assert "assistant" not in unlocked.casefold()
    assert "Windows" not in denied


class _IdleServer:
    def serve_forever(self) -> None:
        return None

    def server_close(self) -> None:
        return None


def _launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Callable[..., str]]:
    """Return a stored folder, the installer's folder, and what each launch leaves stored."""
    old, notes = tmp_path / "old-notes", tmp_path / "new-notes"
    for folder in (old, notes):
        folder.mkdir()
    laptop = tmp_path / "laptop.json"
    laptop.write_text(json.dumps({"vault_path": str(old)}), encoding="utf-8")
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(laptop))
    monkeypatch.setattr(
        companion_module,
        "create_companion_server",
        lambda *, port: (_IdleServer(), "http://127.0.0.1:0/", "token"),
    )

    def launch(*flags: str) -> str:
        words = ["companion", "--preset-vault", str(notes), *flags, "--no-browser"]
        result = CliRunner().invoke(app, words)
        assert result.exit_code == 0, result.output
        return str(json.loads(laptop.read_text("utf-8"))["vault_path"])

    return old, notes, launch


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_text_opens_a_newly_installed_datacron_from_the_last_page(
    panel: Path, stick: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    copy_to(panel, stick)
    # The step of the installer: its last page is the one that may open the panel.
    (step,) = [
        block
        for block in re.findall(r"(?ms)^3\. .*?(?=^4\. )", _text(only_folder(stick)))
        if ("The installer" in block) is (language == "en")
    ]
    # A Start menu shortcut never replaces a folder already stored: it is not the way.
    assert "Start menu" not in step
    assert "menu D" not in step
    checkbox = "Open Datacron Companion" if language == "en" else "Ouvrir Datacron Companion"
    assert f'"{checkbox}"' in step

    _old, notes, launch = _launcher(tmp_path, monkeypatch)
    assert launch("--switch-to-preset") == str(notes.resolve())  # the last page


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_text_sends_a_computer_that_has_datacron_to_the_start_menu(
    panel: Path, stick: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    copy_to(panel, stick)
    first = "If you do not see" if language == "en" else "Si vous ne voyez pas"
    (older,) = re.findall(rf"(?m)^{first}.*$", _text(only_folder(stick)))
    if language == "en":
        assert 'do not tick "Open Datacron Companion"' in older
        assert "Start menu" in older
    else:
        assert 'ne cochez pas "Ouvrir Datacron Companion"' in older
        assert "menu D\u00e9marrer" in older

    old, _notes, launch = _launcher(tmp_path, monkeypatch)
    assert launch() == str(old)  # the Start menu shortcut


def test_the_english_text_says_how_to_change_a_french_page(panel: Path, stick: Path) -> None:
    copy_to(panel, stick)
    text = _text(only_folder(stick))
    french = companion_i18n_bundle("fr")["app"]["language_label"]

    (step,) = [line for line in text.splitlines() if line.startswith("4. In Datacron Companion")]
    assert f'"English" in the list "{french}"' in step


def _large_refused_name(vaults: Vaults) -> str:
    """A file the usual copy cannot take, large before compression and small after."""
    name = "é" * 130 + ".md" if sys.platform == "win32" else "Pourquoi ?.md"
    (vaults.vault / name).write_bytes(bytes(3 * 1024**2))
    return f"docs/{name}"


@pytest.mark.usefixtures("swept")
@pytest.mark.parametrize("limit", ["fat32", "space"])
def test_files_too_large_to_be_put_aside_are_not_written_and_stay_named(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    disks: Disks,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
) -> None:
    name = _large_refused_name(vaults)
    if limit == "fat32":
        disks.system = "FAT32"
        monkeypatch.setattr(copying, "_FAT_LIMIT", 2 * 1024**2)
    else:
        real = shutil.disk_usage

        def usage(path: Any) -> Any:
            answer = real(path)
            return answer._replace(free=2 * 1024**2) if str(stick) in str(path) else answer

        monkeypatch.setattr(shutil, "disk_usage", usage)
    written: list[Path] = []
    real_write = copying._write_plain

    def write(target: Path, *args: Any, **kwargs: Any) -> int:
        written.append(target)
        return real_write(target, *args, **kwargs)

    monkeypatch.setattr(copying, "_write_plain", write)

    done = copy_to(panel, stick)

    assert (done["status"], done["aside"], written) == ("done", 0, [])
    assert [row["name"] for row in done["missing"]] == [name]
    assert not (only_folder(stick) / copying.PLAIN_NAME).exists()


@pytest.mark.usefixtures("swept")
def test_the_files_put_aside_report_their_bytes(
    vaults: Vaults, panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _large_refused_name(vaults)
    told: list[tuple[str, int, int]] = []
    real = panel_emergency._Job.amount

    def amount(job: Any, done: int, total: int) -> None:
        real(job, done, total)
        told.append((job.current, done, total))

    monkeypatch.setattr(panel_emergency._Job, "amount", amount)

    done = copy_to(panel, stick)

    assert (done["status"], done["aside"]) == ("done", 1)
    assert ("aside", 3 * 1024**2, 3 * 1024**2) in told


@pytest.mark.usefixtures("swept")
@pytest.mark.parametrize("moment", ["before", "during"])
def test_a_cancel_while_files_are_put_aside_keeps_the_finished_copy(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    name = _large_refused_name(vaults)
    reached, held = threading.Event(), threading.Event()
    answers: list[dict[str, Any]] = []
    hook = "step" if moment == "before" else "amount"
    real = getattr(panel_emergency._Job, hook)

    def hooked(job: Any, *args: Any) -> None:
        real(job, *args)
        if job.current == "aside" and not reached.is_set():
            reached.set()
            held.wait(60)

    monkeypatch.setattr(panel_emergency._Job, hook, hooked)
    call(panel_emergency.start_emergency_copy, panel, disk=str(stick))
    try:
        assert reached.wait(30)
        answers.append(call(panel_emergency.get_emergency_progress, panel))
        answers.append(call(panel_emergency.cancel_emergency_copy, panel))
    finally:
        held.set()
    wait_until(lambda: call(panel_emergency.get_emergency_progress, panel)["status"] != "running")
    done = call(panel_emergency.get_emergency_progress, panel)
    folder = only_folder(stick)

    assert [(row["can_stop"], row["stopping"]) for row in answers] == [(True, False), (True, True)]
    assert (done["status"], done["aside"], done["aside_stopped"]) == ("done", 0, True), done
    assert [row["name"] for row in done["missing"]] == [name]
    assert readable(folder, copying.ARCHIVE_NAME)
    assert sorted(path.name for path in folder.iterdir()) == [
        copying.ARCHIVE_NAME,
        copying.README_NAME,
    ]


@pytest.mark.usefixtures("swept")
@pytest.mark.parametrize("enough", [True, False])
def test_the_installer_gives_its_room_to_the_files_beside_the_copy(
    vaults: Vaults,
    panel: Path,
    stick: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    enough: bool,
) -> None:
    name = "\u00e9" * 130 + ".md" if sys.platform == "win32" else "Pourquoi ?.md"
    (vaults.vault / name).write_bytes(bytes(600 * 1024 if enough else 4 * 1024**2))
    made = tmp_path / copying.INSTALLER_NAME
    made.write_bytes(bytes(2 * 1024**2))
    monkeypatch.setattr(copying, "installer_here", lambda: made)
    capacity = 2 * 1024**2 + 400 * 1024
    real = shutil.disk_usage

    def usage(path: Any) -> Any:
        answer = real(path)
        if str(stick) not in str(path):
            return answer
        used = sum(item.stat().st_size for item in stick.rglob("*") if item.is_file())
        return answer._replace(free=max(0, capacity - used))

    monkeypatch.setattr(shutil, "disk_usage", usage)

    done = copy_to(panel, stick)
    folder = only_folder(stick)

    assert done["status"] == "done"
    if enough:
        assert (done["aside"], done["installer"], done["missing"]) == (1, False, [])
        assert not (folder / copying.INSTALLER_NAME).exists()
        assert "releases/latest" in _text(folder)
        assert 'Double-click "Datacron-Setup.exe"' not in _text(folder)
    else:
        # Without the installer they would not fit either: it stays.
        assert (done["aside"], done["installer"]) == (0, True)
        assert [row["name"] for row in done["missing"]] == [f"docs/{name}"]
        assert (folder / copying.INSTALLER_NAME).is_file()


@pytest.mark.usefixtures("swept")
def test_the_packing_of_the_copy_reports_its_bytes_and_promises_no_time(
    vaults: Vaults, panel: Path, stick: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[tuple[int, int, int | None, int]] = []
    real = panel_emergency._Job.amount

    def amount(job: Any, done: int, total: int) -> None:
        real(job, done, total)
        if job.current == "packing":
            # A step that is long and silent: neither a time left nor "stalled" for it.
            job.step_started -= 60
            job.moved -= 120
            said = job.progress()
            told.append((done, total, said["seconds_left"], said["stalled_seconds"]))

    monkeypatch.setattr(panel_emergency._Job, "amount", amount)

    done = copy_to(panel, stick)

    assert done["status"] == "done"
    assert told
    total = told[0][1]
    assert total > 0
    assert (told[0][0], told[-1][0]) == (0, total)
    assert [row[0] for row in told] == sorted(row[0] for row in told)
    assert {row[1:] for row in told} == {(total, None, 0)}
