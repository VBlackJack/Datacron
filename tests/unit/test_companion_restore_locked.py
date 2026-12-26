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
"""Getting the notes back from a locked copy: the look, the unlock and the restore."""

from __future__ import annotations

import errno
import gc
import hmac
import http.client
import json
import logging
import os
import threading
import time
import zipfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from datacron.backup import destinations
from datacron.backup import locked as locking
from datacron.backup.archive import FORMAT_NAME, MANIFEST_NAME, cloud_only
from datacron.backup.phrase import Phrase
from datacron.backup.words import new_words, sheet_number
from datacron.companion import emergency as panel_emergency
from datacron.companion import locked as panel_locked
from datacron.companion import restore as panel_restore
from datacron.companion import server
from datacron.companion.folders import CompanionRefusalError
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
    found = pretend(monkeypatch, removable=[stick])
    monkeypatch.setattr(panel_restore, "on_disk_volume", lambda _path: True)
    monkeypatch.setattr(panel_restore, "_DAMAGED_COPIES", set())
    return found


@pytest.fixture
def held() -> Iterator[threading.Event]:
    released = threading.Event()
    yield released
    released.set()


@pytest.fixture
def made(panel: Path, stick: Path) -> tuple[Path, str]:
    """A locked copy of the two vaults, made by the panel on the stick, and its words."""
    words = " ".join(call(panel_locked.draw_locked_words, panel)["words"])
    folder = stick / panel_locked.SUBFOLDER
    call(panel_locked.start_locked_copy, panel, folder=str(folder), words=words)
    job = panel_emergency._SLOT.locked
    assert isinstance(job, panel_locked._Job)
    job.join(JOB_SECONDS)
    done = call(panel_locked.get_locked_progress, panel)
    assert done["status"] == "done", done
    call(panel_locked.close_locked_copy, panel)
    return folder / done["name"], words


@pytest.fixture
def target(tmp_path: Path) -> Path:
    return tmp_path.resolve() / "new" / "Datacron"


def _other_words(words: str) -> str:
    """Words of another sheet."""
    while True:
        drawn = new_words("en")
        if sheet_number(drawn) != sheet_number(Phrase(words)):
            return drawn.text


def _look(panel: Path, **payload: object) -> dict[str, Any]:
    return call(panel_restore.look_for_copies, panel, **payload)


def _row(panel: Path, copy: Path, **payload: object) -> dict[str, Any]:
    (row,) = [row for row in _look(panel, **payload)["copies"] if row["path"] == str(copy)]
    return dict(row)


def _unlock(panel: Path, copy: Path | str, words: str) -> dict[str, Any]:
    return call(panel_restore.unlock_copy, panel, archive=str(copy), words=words)


def _restore(panel: Path, copy: Path, target: Path, words: str | None = None) -> dict[str, Any]:
    payload = {"archive": str(copy), "target": str(target)}
    if words is not None:
        payload["words"] = words
    call(panel_restore.start_restore, panel, **payload)
    return _finished(panel)


def _finished(panel: Path) -> dict[str, Any]:
    job = panel_emergency._SLOT.restore
    assert isinstance(job, panel_restore._Job)
    job.join(JOB_SECONDS)
    assert not job.is_alive()
    assert (job.phrase, job.opener) == (None, None)
    assert panel_emergency.busy() == ""
    return call(panel_restore.get_restore_progress, panel)


def _flip(copy: Path, at: int) -> None:
    data = bytearray(copy.read_bytes())
    data[at] ^= 0xFF
    copy.write_bytes(bytes(data))


def _trouble(
    monkeypatch: pytest.MonkeyPatch, volume: Path, held: threading.Event, trouble: str
) -> None:
    """Make the folder of a volume refuse every read, or never answer."""
    if trouble == "locked":
        _lock_volume(monkeypatch, volume)
        return
    real = destinations.onedrive_accounts

    def silent(environ: dict[str, str]) -> list[destinations.Suggestion]:
        if str(volume) in environ.values():
            held.wait(30)
        return real(environ)

    monkeypatch.setattr(destinations, "onedrive_accounts", silent)


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# The whole way through the HTTP server


def test_a_round_trip_through_the_server(
    panel: Path, stick: Path, vaults: Vaults, target: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    made, _url, token = server.create_companion_server(profile_path=panel)
    thread = threading.Thread(target=made.serve_forever, daemon=True)
    thread.start()

    def ask(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", made.server_address[1], timeout=60)
        raw = None if body is None else json.dumps(body).encode()
        connection.request(method, path, raw, {server.TOKEN_HEADER_NAME: token})
        answer = connection.getresponse()
        payload: dict[str, Any] = json.loads(answer.read())
        assert answer.status == 200, payload
        return payload

    def ended(path: str) -> dict[str, Any]:
        deadline = time.monotonic() + JOB_SECONDS
        while (job := ask("GET", path))["status"] == "running":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        return job

    try:
        words = " ".join(ask("POST", "/api/locked/words", {})["words"])
        assert ask("POST", "/api/locked/check", {"words": words})["ok"]
        folder = str(stick / panel_locked.SUBFOLDER)
        assert ask("POST", "/api/locked/folder", {"folder": folder})["state"] == "missing"
        assert ask("POST", "/api/locked/measure", {"folder": folder})["measured"]
        ask("POST", "/api/locked/start", {"folder": folder, "words": words})
        done = ended("/api/locked/progress")
        assert done["status"] == "done", done
        ask("POST", "/api/locked/cancel", {})
        ask("POST", "/api/locked/close", {})
        copy = str(Path(folder) / done["name"])
        looked = ask("POST", "/api/restore/look", {})
        (row,) = [row for row in looked["copies"] if row["path"] == copy]
        assert (row["state"], row["sheet"], looked["chosen"]) == ("locked", done["sheet"], copy)
        opened = ask("POST", "/api/restore/unlock", {"archive": copy, "words": words})
        assert opened["ok"], opened
        assert opened["row"]["files"] == done["copied_files"]
        ask(
            "POST",
            "/api/restore/start",
            {"archive": copy, "target": str(target), "words": words},
        )
        restored = ended("/api/restore/progress")
    finally:
        made.shutdown()
        made.server_close()

    assert restored["status"] == "done", restored
    for name, source in (("notes", vaults.vault), ("memory", vaults.memory)):
        assert source is not None
        back = _files(target / name)
        for relative, data in _files(source).items():
            if not relative.startswith(".datacron/"):
                assert back[relative] == data, relative
    assert " ".join(words.split()[:2]) not in caplog.text


# The look


def test_a_locked_copy_is_listed_without_being_opened(panel: Path, made: tuple[Path, str]) -> None:
    copy, words = made

    looked = _look(panel)
    row = _row(panel, copy)

    assert (row["state"], row["failed"]) == ("locked", False)
    assert row["sheet"] == sheet_number(Phrase(words))

    # The date of the copy is in its name: midnight may have passed since it was made.
    assert datetime.fromisoformat(row["created"]).strftime("%Y-%m-%d") in copy.name
    assert (row["own_notes"], row["layout"], row["version"], row["missing"]) == (None, None, "", 0)
    assert looked["chosen"] == str(copy)


@pytest.mark.parametrize("place", ["Downloads", "Desktop", "OneDrive", "OneDrive/Datacron mine"])
def test_a_locked_copy_is_found_where_a_person_would_put_it(
    panel: Path,
    made: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    place: str,
) -> None:
    copy, _words = made
    monkeypatch.setenv("OneDriveConsumer", str(Path.home() / "OneDrive"))
    folder = Path.home() / place
    folder.mkdir(parents=True)
    moved = copy.rename(folder / "received.zip")

    assert _row(panel, moved)["state"] == "locked"


def test_the_top_of_a_removable_disk_is_looked_at(
    panel: Path, stick: Path, made: tuple[Path, str]
) -> None:
    moved = made[0].rename(stick / made[0].name)

    assert _row(panel, moved)["disk"]


@pytest.mark.parametrize("trouble", ["locked", "silent"])
def test_a_onedrive_that_cannot_be_read_hides_no_other_place(
    panel: Path,
    made: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
    trouble: str,
) -> None:
    good, bad = tmp_path / "company", tmp_path / "volume" / "OneDrive"
    good.mkdir()
    bad.mkdir(parents=True)
    moved = made[0].rename(good / "received.zip")
    monkeypatch.setenv("OneDriveCommercial", str(good))
    monkeypatch.setenv("OneDriveConsumer", str(bad))
    _trouble(monkeypatch, bad, held, trouble)
    monkeypatch.setattr(panel_restore, "_LOOK_SECONDS", 4.0)

    started = time.monotonic()
    looked = _look(panel)

    assert time.monotonic() - started < 10
    assert str(moved) in [row["path"] for row in looked["copies"]]
    assert looked["looking"] is (trouble == "silent")


@pytest.mark.parametrize("when", ["look", "unlock", "job", "readable"])
def test_a_locked_copy_never_names_an_installer_beside_it(
    panel: Path, made: tuple[Path, str], target: Path, when: str
) -> None:
    copy, words = made
    (copy.parent / "Datacron-Setup.exe").write_bytes(b"MZ")
    if when == "readable":
        # An ordinary archive put under the name of a locked copy.
        with zipfile.ZipFile(copy, "w") as archive:
            head = {"format": FORMAT_NAME, "format_version": 99, "files": []}
            archive.writestr(MANIFEST_NAME, json.dumps(head, indent=1))
    elif when != "unlock":
        copy.write_bytes(
            copy.read_bytes().replace(b"Datacron locked copy 1 ", b"Datacron locked copy 2 ")
        )

    if when in ("look", "readable"):
        # An archive that is no locked copy is listed only when its path is typed.
        row = _row(panel, copy, also=str(copy))
        assert (row["state"], row["installer"]) == ("newer", None)
    elif when == "unlock":
        assert _unlock(panel, copy, words)["row"]["installer"] is None
    else:
        job = _restore(panel, copy, target, words)
        assert (job["reason"], job["params"]["installer"]) == ("newer", None)


@pytest.mark.parametrize("case", ["newer", "damaged", "online"])
def test_a_locked_copy_that_cannot_be_opened_says_so(
    panel: Path, made: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    copy, words = made
    sheet = sheet_number(Phrase(words))
    if case == "newer":
        copy.write_bytes(
            copy.read_bytes().replace(b"Datacron locked copy 1 ", b"Datacron locked copy 2 ")
        )
    elif case == "damaged":
        copy.write_bytes(copy.read_bytes()[:-40])
    else:
        monkeypatch.setattr(panel_restore, "cloud_only", lambda _status: True)
    downloaded = Path.home() / "Downloads"
    downloaded.mkdir(parents=True, exist_ok=True)
    moved = copy.rename(downloaded / copy.name)

    row = _row(panel, moved)

    assert (row["state"], row["sheet"]) == (case, sheet)


def test_a_damaged_copy_of_ours_is_listed_with_its_sheet_and_not_chosen(
    panel: Path, made: tuple[Path, str]
) -> None:
    copy, _words = made
    copy.write_bytes(copy.read_bytes()[:-40])

    looked = _look(panel)

    assert [row["state"] for row in looked["copies"]] == ["damaged"]
    assert looked["chosen"] is None


@pytest.mark.parametrize("typed", [False, True])
def test_a_changed_copy_is_told_apart_and_refused_as_not_ours(
    panel: Path, made: tuple[Path, str], target: Path, typed: bool
) -> None:
    copy, words = made
    copy.write_bytes(copy.read_bytes() + b"added")

    row = _row(panel, copy)
    job = _restore(panel, copy, target, words if typed else None)

    assert (row["state"], row["not_ours"]) == ("damaged", True)
    assert (job["status"], job["reason"]) == ("failed", "not_ours"), job
    assert job["params"] == {"path": str(copy)}
    assert not panel_restore._DAMAGED_COPIES
    assert not target.exists()


def test_a_cut_copy_is_damaged_and_still_ours(panel: Path, made: tuple[Path, str]) -> None:
    copy, _words = made
    copy.write_bytes(copy.read_bytes()[:-40])

    row = _row(panel, copy)

    assert row["state"] == "damaged"
    assert "not_ours" not in row


# Unlock


def test_the_words_open_the_copy_and_say_what_it_holds(panel: Path, made: tuple[Path, str]) -> None:
    copy, words = made

    answer = _unlock(panel, copy, words.upper())

    row = answer["row"]
    assert (answer["ok"], row["state"], row["layout"]) == (True, "ok", "dual")
    assert row["sheet"] == sheet_number(Phrase(words))
    assert row["own_notes"] is True
    assert row["files"] > 0
    assert all((row["disk"], row["created"], row["version"]))


def test_words_of_another_sheet_and_words_with_equal_numbers(
    panel: Path, made: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    copy, words = made
    other = _other_words(words)

    answer = _unlock(panel, copy, other)

    assert answer == {
        "ok": False,
        "problem": "sheet",
        "sheet": sheet_number(Phrase(words)),
        "typed": sheet_number(Phrase(other)),
    }
    monkeypatch.setattr(panel_restore, "sheet_number", lambda _phrase: sheet_number(Phrase(words)))
    assert _unlock(panel, copy, other) == {"ok": False, "problem": "refused"}


@pytest.mark.parametrize("typed", ["", "amande"])
def test_words_that_cannot_be_those_of_a_copy_are_not_tried(
    panel: Path, made: tuple[Path, str], typed: str
) -> None:
    answer = _unlock(panel, made[0], typed)

    assert answer["ok"] is False
    assert set(answer) == {"ok", "problem", "position", "count", "word", "near"}


@pytest.mark.parametrize("case", ["gone", "relative", "online", "newer", "damaged", "not_ours"])
def test_every_other_problem_of_an_unlock(
    panel: Path,
    made: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    copy, words = made
    archive: Path | str = copy
    problem = case
    if case == "gone":
        archive = tmp_path / "none.zip"
    elif case == "relative":
        archive, problem = "none.zip", "gone"
    elif case == "online":
        monkeypatch.setattr(panel_restore, "cloud_only", lambda _status: True)
    elif case == "newer":
        copy.write_bytes(
            copy.read_bytes().replace(b"Datacron locked copy 1 ", b"Datacron locked copy 2 ")
        )
    elif case == "damaged":
        copy.write_bytes(copy.read_bytes()[:-40])
    else:
        archive = tmp_path / "plain.zip"
        with zipfile.ZipFile(archive, "w") as made_zip:
            made_zip.writestr("a.txt", "x")

    assert _unlock(panel, archive, words) == {"ok": False, "problem": problem}


def test_a_slow_file_is_said_slow_and_keeps_nothing(
    panel: Path, made: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    copy, words = made
    monkeypatch.setattr(panel_restore, "_UNLOCK_SECONDS", 0.2)
    real = locking.opened

    def slow(path: Path, phrase: Phrase) -> Any:
        held.wait(30)
        return real(path, phrase)

    monkeypatch.setattr(panel_restore, "opened", slow)
    before = set(threading.enumerate())

    answers = [_unlock(panel, copy, words) for _ in range(5)]

    assert answers == [{"ok": False, "problem": "slow"}] * 5
    assert len([one for one in set(threading.enumerate()) - before if _waits(one)]) == 1


def _waits(thread: threading.Thread) -> bool:
    """A thread of the unlock, not one of the executor that ran the route."""
    return thread.daemon and not thread.name.startswith("asyncio")


def test_words_that_could_not_be_tried_are_not_kept(
    panel: Path, made: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, held: threading.Event
) -> None:
    copy, words = made
    monkeypatch.setattr(panel_restore, "_UNLOCK_SECONDS", 0.2)
    reached = threading.Event()
    tried: list[Path] = []

    def silent(path: Path) -> None:
        reached.set()
        held.wait(30)

    monkeypatch.setattr(panel_restore, "_label", silent)
    monkeypatch.setattr(panel_restore, "opened", lambda path, _phrase: tried.append(path))

    assert _unlock(panel, copy, words) == {"ok": False, "problem": "slow"}
    assert reached.is_set()
    gc.collect()
    kept = [one for one in gc.get_objects() if isinstance(one, Phrase) and one.text == words]
    assert not kept

    thread = panel_restore._UNLOCKS[os.path.normcase(str(copy))]
    held.set()
    thread.join(30)
    assert not tried


@pytest.mark.parametrize("error", [PermissionError(errno.EACCES, "held"), OSError(errno.EIO, "x")])
@pytest.mark.parametrize("when", ["opening", "reading"])
def test_a_copy_that_cannot_be_read_now_is_not_called_damaged_only(
    panel: Path,
    made: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
    error: OSError,
    when: str,
) -> None:
    copy, words = made

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(panel_restore, "opened" if when == "opening" else "_directory", refuse)

    answer = _unlock(panel, copy, words)

    assert answer == {"ok": False, "problem": "damaged", "unreadable": True}
    assert not panel_restore._DAMAGED_COPIES


def test_a_copy_of_ours_that_the_disk_refuses_to_read_stays_listed(
    panel: Path, made: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    copy, words = made
    downloaded = Path.home() / "Downloads"
    downloaded.mkdir(parents=True, exist_ok=True)
    moved = copy.rename(downloaded / copy.name)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EIO, "bad sector")

    for name in ("read_label", "opened", "_directory"):
        monkeypatch.setattr(panel_restore, name, refuse)

    row = _row(panel, moved)

    assert (row["state"], row["unreadable"]) == ("damaged", True)
    assert row["sheet"] == sheet_number(Phrase(words))


def test_a_file_that_macos_keeps_online_only_is_not_opened(
    panel: Path, made: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    downloaded = Path.home() / "Downloads"
    downloaded.mkdir(parents=True, exist_ok=True)
    copy = made[0].rename(downloaded / made[0].name)
    dataless = SimpleNamespace(st_flags=0x40000000)

    assert cloud_only(cast("os.stat_result", dataless))
    assert not cloud_only(cast("os.stat_result", SimpleNamespace(st_flags=0)))

    monkeypatch.setattr(panel_restore, "cloud_only", lambda _status: True)
    opened_files: list[Path] = []
    monkeypatch.setattr(panel_restore, "read_label", opened_files.append)

    assert _row(panel, copy)["state"] == "online"
    assert not opened_files


def _short_check_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any words pass the 2-byte check, as once in 65,536 they do."""
    real = hmac.compare_digest

    def compare(first: Any, second: Any) -> bool:
        return True if len(first) == 2 else real(first, second)

    monkeypatch.setattr(hmac, "compare_digest", compare)


def test_wrong_words_that_pass_the_short_check_blame_the_words(
    panel: Path, made: tuple[Path, str], target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy, words = made
    other = _other_words(words)
    _short_check_passes(monkeypatch)

    answer = _unlock(panel, copy, other)
    job = _restore(panel, copy, target, other)

    assert (answer["problem"], answer["typed"]) == ("sheet", sheet_number(Phrase(other)))
    assert (job["status"], job["reason"], job["params"]) == ("failed", "words", {"path": str(copy)})
    assert not panel_restore._DAMAGED_COPIES
    assert not target.exists()


def test_damage_behind_the_right_number_is_damage_and_marks_the_copy(
    panel: Path, made: tuple[Path, str], target: Path
) -> None:
    copy, words = made
    _flip(copy, copy.stat().st_size // 2)

    job = _restore(panel, copy, target, words)

    assert (job["status"], job["reason"]) == ("failed", "damaged")
    assert job["params"] == {
        "path": str(copy),
        "file": "",
        "explorer_opens": False,
        "unreadable": False,
        "locked": True,
    }
    assert _row(panel, copy)["failed"] is True
    assert _look(panel)["chosen"] is None
    assert not target.exists()


def test_a_damaged_directory_read_through_the_lock_is_damage(
    panel: Path, made: tuple[Path, str]
) -> None:
    copy, words = made
    # The end of the locked bytes holds the directory of the archive inside.
    directory = copy.read_bytes().rfind(b"PK\x01\x02")
    _flip(copy, directory - 30)

    assert _unlock(panel, copy, words) == {"ok": False, "problem": "damaged"}


# Restore


def test_a_locked_copy_without_words_or_with_bad_ones_starts_nothing(
    panel: Path, made: tuple[Path, str], target: Path
) -> None:
    for words in (None, "", "amande"):
        with pytest.raises(CompanionRefusalError) as caught:
            _restore(panel, made[0], target, words)
        assert (caught.value.code, caught.value.http_status) == ("words", 400)
        assert str(caught.value) == t("companion.errors.locked_words", locale="en")
        assert "problem" in caught.value.extra
    assert panel_emergency._SLOT.restore is None


def test_wrong_words_in_the_job_mark_nothing(
    panel: Path, made: tuple[Path, str], target: Path
) -> None:
    copy, words = made

    job = _restore(panel, copy, target, _other_words(words))

    assert (job["status"], job["reason"]) == ("failed", "words")
    assert not panel_restore._DAMAGED_COPIES
    assert not target.exists()


@pytest.mark.parametrize("case", ["gone", "not_ours", "newer", "unreadable", "online", "target"])
def test_every_failure_of_a_locked_restore_ends_the_job(
    panel: Path,
    made: tuple[Path, str],
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    copy, words = made
    reason = "damaged" if case == "unreadable" else case
    if case == "gone":
        monkeypatch.setattr(panel_restore, "_state_of", lambda _path: "locked")
        copy.unlink()
    elif case == "not_ours":

        def refuse(*_args: object) -> None:
            raise locking.LockedCopyError("not_ours")

        monkeypatch.setattr(panel_restore, "_locked_state", lambda *_args: "locked")
        monkeypatch.setattr(panel_restore, "opened", refuse)
    elif case == "newer":
        copy.write_bytes(
            copy.read_bytes().replace(b"Datacron locked copy 1 ", b"Datacron locked copy 2 ")
        )
    elif case == "unreadable":

        def broken(self: object, *_args: object) -> None:
            raise OSError(errno.EIO, "bad sector")

        monkeypatch.setattr(locking.LockedView, "prove", broken)
    elif case == "online":
        monkeypatch.setattr(panel_restore, "cloud_only", lambda _status: True)
    else:
        target.mkdir(parents=True)
        (target / "x").write_text("x", encoding="utf-8")

    job = _restore(panel, copy, target, words)

    assert (job["status"], job["reason"]) == ("failed", reason), job
    assert not panel_restore._DAMAGED_COPIES
    if case == "unreadable":
        assert job["params"]["unreadable"] is True
    assert call(panel_restore.close_restore, panel) == {"status": "none"}


def test_the_proof_can_be_stopped(
    panel: Path,
    made: tuple[Path, str],
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: threading.Event,
) -> None:
    copy, words = made
    reached = threading.Event()
    seen: list[tuple[str, int, int]] = []
    real = locking.LockedView.prove

    def prove(view: locking.LockedView, check: Any) -> None:
        job = panel_emergency._SLOT.restore
        assert isinstance(job, panel_restore._Job)
        seen.append((job.current, job.done, job.total))
        reached.set()
        held.wait(30)
        real(view, check)

    monkeypatch.setattr(locking.LockedView, "prove", prove)
    call(panel_restore.start_restore, panel, archive=str(copy), target=str(target), words=words)
    assert reached.wait(30)
    call(panel_restore.cancel_restore, panel)
    held.set()

    assert _finished(panel)["status"] == "stopped"
    assert seen == [("checking", 0, 0)]
    assert not target.exists()


def _reachable(start: object) -> str:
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
def test_the_words_of_a_restore_stay_nowhere(
    panel: Path,
    made: tuple[Path, str],
    target: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    outcome: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    copy, words = made
    if outcome == "failed":
        _flip(copy, copy.stat().st_size // 2)

    job = _restore(panel, copy, target, words)
    looked = _look(panel)

    assert job["status"] == outcome
    said = "\n".join(
        [json.dumps(job), json.dumps(looked), caplog.text, _reachable(panel_emergency._SLOT)]
    )
    files = b"".join(path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    for start in range(7):
        pair = " ".join(words.split()[start : start + 2])
        assert pair not in said
        assert pair.encode() not in files


@pytest.mark.parametrize("confined", [False, True], ids=["free", "confined"])
def test_a_folder_in_a_drive_is_refused_before_a_locked_copy_is_read(
    panel: Path,
    made: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    confined: bool,
) -> None:
    copy, words = made
    drive = tmp_path.resolve() / "Proton Drive"
    proved: list[object] = []
    monkeypatch.setattr(locking.LockedView, "prove", lambda view, _check: proved.append(view))
    monkeypatch.setattr(panel_restore, "_confined", lambda _in_use: confined)

    job = _restore(panel, copy, drive / "Datacron", words)

    assert (job["status"], job["reason"]) == ("failed", "target")
    expected: dict[str, object] = {"path": str(drive / "Datacron"), "online": str(drive)}
    if confined:
        expected["confined"] = True
    assert job["params"] == expected
    assert proved == []
    assert not drive.exists()
