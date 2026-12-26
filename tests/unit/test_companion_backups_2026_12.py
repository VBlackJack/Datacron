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
"""The panel lists the archives of a backup and checks the last one, and nothing else."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from datacron.backup import runner
from datacron.backup.runner import KIND_DESTINATION, KIND_LOCAL
from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    ArchiveRecord,
    BackupProfile,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.companion import backups
from datacron.companion.api import companion_i18n_bundle
from datacron.companion.folders import CompanionRefusalError
from datacron.companion.server import create_companion_server
from datacron.config_contract import write_companion_profile_cas
from datacron.core.config import reset_settings_cache
from datacron.core.durability import ReadOnlyModeError

from .test_audit_20261221_companion import _run_page, needs_node


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    for name in [name for name in os.environ if name.startswith("DATACRON_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    backups._LOOKING.clear()
    backups._CHECKING.clear()
    backups._FAILED.clear()
    reset_settings_cache()
    yield
    reset_settings_cache()


def _name(set_id: str, variant: str) -> str:
    """Name an archive as a run does: the two copies of one run differ by their variant."""
    return f"datacron-0123456789ab-20261220T100000Z-{set_id * 8}-{variant}.zip"


_OLD: str = _name("a", "light")
_LIGHT: str = _name("b", "light")
_FULL: str = _name("b", "full")


class _Machine:
    """A vault, its panel profile and a catalog of three archives in two folders."""

    def __init__(self, tmp_path: Path) -> None:
        self.vault = tmp_path / "vault"
        self.copies = tmp_path / "copies"
        self.local = tmp_path / "local"
        for folder in (self.vault, self.copies, self.local):
            folder.mkdir()
        self.profile = tmp_path / "companion.json"
        write_companion_profile_cas(
            {"vault_path": str(self.vault), "ui_language": "en"},
            path=self.profile,
            expect_absent=True,
        )
        records = [
            self._record(self.copies, _OLD, 1, "a", KIND_DESTINATION),
            self._record(self.copies, _LIGHT, 2, "b", KIND_DESTINATION, problems=2),
            self._record(self.local, _FULL, 3, "b", KIND_LOCAL),
        ]
        stored = BackupProfile(
            vault_root=str(self.vault),
            memory_root=None,
            destination=str(self.copies),
            archives=records,
            last_success="2026-12-20T10:00:00+00:00",
            last_complete="2026-12-20T10:00:00+00:00",
        )
        update_profile(profile_key(self.vault), lambda _current: stored)

    @staticmethod
    def _record(
        folder: Path, name: str, sequence: int, set_id: str, kind: str, problems: int = 0
    ) -> ArchiveRecord:
        (folder / name).write_bytes(b"not an archive")
        return ArchiveRecord(
            name=name,
            directory=str(folder),
            size=1_500_000,
            created=f"2026-12-{sequence:02d}T10:00:00+00:00",
            set_id=set_id,
            kind=kind,
            history=True,
            pending=False,
            sequence=sequence,
            complete=not problems,
            problems=problems,
        )

    def listed(self) -> dict[str, Any]:
        return asyncio.run(backups.list_companion_backups({}, profile_path=self.profile))

    def verify(self, name: object) -> dict[str, Any]:
        return asyncio.run(
            backups.verify_companion_backup({"name": name}, profile_path=self.profile)
        )

    def verified_flags(self) -> list[bool]:
        stored = read_profiles()[0][profile_key(self.vault)]
        return [record.verified for record in stored.archives]


@pytest.fixture(name="machine")
def _machine(tmp_path: Path) -> _Machine:
    return _Machine(tmp_path)


def test_the_list_says_size_completeness_and_presence(machine: _Machine) -> None:
    (machine.copies / _OLD).unlink()

    view = machine.listed()

    assert view["state"] == "listed"
    # The one rule: the copy of the newest backup that is complete, there and not failed.
    assert view["last"] == _FULL
    assert [
        (row["name"], row["size"], row["complete"], row["only_local"], row["presence"])
        for row in view["rows"]
    ] == [
        (_FULL, 1_500_000, True, True, "present"),
        (_LIGHT, 1_500_000, False, False, "present"),
        (_OLD, 1_500_000, True, False, "missing"),
    ]
    assert view["restore"] == {
        "archive": f"'{machine.local / _FULL}'",
        "separate_memory": False,
    }


def test_a_folder_that_is_not_there_is_not_called_missing(machine: _Machine) -> None:
    for item in machine.local.iterdir():
        item.unlink()
    machine.local.rmdir()

    rows = machine.listed()["rows"]

    assert [row["presence"] for row in rows] == ["unreachable", "present", "present"]


def test_a_slow_folder_is_waited_for_a_set_time_and_said_unknown(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    asked: list[str] = []
    real = backups._look_at

    def slow(records: list[ArchiveRecord], found: dict[Path, str]) -> None:
        asked.append(records[0].directory)
        if records[0].directory == str(machine.copies):
            release.wait(30)
        real(records, found)

    # _PRESENCE_SECONDS is not lowered: the folder that answers has to do so within it.
    monkeypatch.setattr(backups, "_look_at", slow)

    started = time.monotonic()
    try:
        first = machine.listed()
        second = machine.listed()
    finally:
        release.set()
    waited = time.monotonic() - started

    for view in (first, second):
        assert [row["presence"] for row in view["rows"]] == ["present", "unknown", "unknown"]
    # A folder that has not answered is not asked again while the first look waits.
    assert asked.count(str(machine.copies)) == 1
    assert waited < 20


def test_a_name_outside_the_catalog_is_refused_and_nothing_is_read(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(backups, "verify_named_archive", opened.append)
    outside = tmp_path / "outside.zip"
    outside.write_bytes(b"x")

    for name in (str(outside), str(machine.copies / _LIGHT), f"../copies/{_LIGHT}", None, 3):
        with pytest.raises(CompanionRefusalError) as refused:
            machine.verify(name)
        assert refused.value.code == "unknown_archive"

    assert opened == []


def test_checking_passes_the_path_of_the_record_and_records_the_result(
    machine: _Machine,
) -> None:
    out = machine.verify(_LIGHT)

    assert out["status"] == "failed"
    assert out["reason"]
    assert out["only_local"] is False
    # The record that was checked is marked, as ``backup verify`` does; its other copy
    # and the older archive are untouched.
    assert machine.verified_flags() == [True, False, True]
    assert machine.listed()["rows"][1]["failed_check"] is True


def test_an_archive_that_is_gone_is_not_called_damaged(machine: _Machine) -> None:
    (machine.copies / _OLD).unlink()

    assert machine.verify(_OLD) == {"status": "missing"}
    assert machine.verified_flags() == [True, True, True]


def _manifest(**changes: Any) -> SimpleNamespace:
    """Return what a verification reads of a manifest, sound unless told otherwise."""
    held: dict[str, Any] = {
        "files": (1, 2, 3),
        "incomplete": False,
        "history_included": True,
        "missing_history": 0,
        "emptied": (),
    }
    return SimpleNamespace(**{**held, **changes})


_SOUND: dict[str, Any] = {
    "status": "verified",
    "files": 3,
    "incomplete": False,
    "history_included": True,
    "missing_history": 0,
    "emptied": 0,
}


def test_a_sound_archive_is_reported_as_verified(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []

    def verify(target: str) -> tuple[Path, SimpleNamespace]:
        seen.append(Path(target))
        return Path(target), _manifest()

    monkeypatch.setattr(backups, "verify_named_archive", verify)

    assert machine.verify(_LIGHT) == {
        **_SOUND,
        "name": _LIGHT,
        "date": "2026-12-02T10:00:00+00:00",
        "only_local": False,
        "folder": str(machine.copies),
    }
    assert seen == [machine.copies / _LIGHT]


@pytest.mark.parametrize(
    ("changes", "reported"),
    [
        ({"missing_history": 4}, {"missing_history": 4}),
        ({"emptied": (object(),)}, {"emptied": 1}),
        ({"history_included": False}, {"history_included": False}),
    ],
)
def test_a_check_reports_what_the_archive_does_not_hold(
    machine: _Machine,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, Any],
    reported: dict[str, Any],
) -> None:
    monkeypatch.setattr(
        backups, "verify_named_archive", lambda target: (Path(target), _manifest(**changes))
    )

    out = machine.verify(_LIGHT)

    assert {key: out[key] for key in _SOUND} == {**_SOUND, **reported}


def test_the_other_copy_is_checked_when_the_folder_of_the_first_is_gone(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    for item in machine.copies.iterdir():
        item.unlink()
    machine.copies.rmdir()
    seen: list[Path] = []

    def verify(target: str) -> tuple[Path, SimpleNamespace]:
        seen.append(Path(target))
        return Path(target), _manifest()

    monkeypatch.setattr(backups, "verify_named_archive", verify)

    out = machine.verify(machine.listed()["last"])

    assert seen == [machine.local / _FULL]
    assert (out["status"], out["only_local"], out["folder"]) == (
        "verified",
        True,
        str(machine.local),
    )


@contextmanager
def _short_wait(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Let the requests made inside leave their check running.

    The normal limit is back on exit, so a later check has the usual time to end.
    """
    with monkeypatch.context() as patch:
        patch.setattr(backups, "_VERIFY_SECONDS", 0.2)
        yield


def test_a_check_longer_than_the_wait_is_still_told_once(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    reads: list[Path] = []

    def slow(path: Path) -> SimpleNamespace:
        reads.append(path)
        release.wait(30)
        return _manifest()

    monkeypatch.setattr(runner, "verify_archive", slow)

    try:
        assert machine.listed()["check"] is None
        with _short_wait(monkeypatch):
            first = machine.verify(_LIGHT)
        # The name of the other copy of the same run asks about the same check.
        second = machine.verify(_FULL)
        during = machine.listed()["check"]
    finally:
        release.set()
    for thread in list(backups._CHECKING.values()):
        thread.join(30)

    assert first == second == during == {"status": "running"}
    assert machine.verify(_LIGHT)["status"] == "verified"
    assert len(reads) == 1
    # Told once: the next request reads the archive again.
    assert machine.listed()["check"] is None
    assert machine.verify(_LIGHT)["status"] == "verified"
    assert len(reads) == 2
    # A check that outlasts its request again: the list shows its result, which counts
    # as told, so the next request reads the archive once more.
    release.clear()
    try:
        with _short_wait(monkeypatch):
            assert machine.verify(_LIGHT) == {"status": "running"}
    finally:
        release.set()
    for thread in list(backups._CHECKING.values()):
        thread.join(30)
    assert machine.listed()["check"]["status"] == "verified"
    assert machine.verify(_LIGHT)["status"] == "verified"
    assert len(reads) == 4


def _slow_check(machine: _Machine, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Start a check that outlasts its request, let it end, and return what was read."""
    release = threading.Event()
    reads: list[Path] = []

    def slow(path: Path) -> SimpleNamespace:
        reads.append(path)
        release.wait(30)
        return _manifest()

    monkeypatch.setattr(runner, "verify_archive", slow)
    try:
        with _short_wait(monkeypatch):
            assert machine.verify(_LIGHT) == {"status": "running"}
    finally:
        release.set()
    for thread in list(backups._CHECKING.values()):
        thread.join(30)
    return reads


def test_a_result_the_list_has_shown_is_not_replayed_as_a_new_check(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _slow_check(machine, monkeypatch)

    first = machine.listed()["check"]
    again = machine.listed()["check"]
    out = machine.verify(_LIGHT)

    assert first["status"] == "verified"
    # The list keeps saying it, with the time it was found.
    assert first == again
    assert datetime.fromisoformat(first["checked_at"]).tzinfo is not None
    assert out["status"] == "verified"
    assert "checked_at" not in out
    assert len(reads) == 2


@pytest.mark.parametrize("listed_first", [True, False])
def test_an_archive_removed_after_its_check_is_no_longer_called_sound(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, listed_first: bool
) -> None:
    _slow_check(machine, monkeypatch)
    if listed_first:
        assert machine.listed()["check"]["status"] == "verified"
    (machine.copies / _LIGHT).unlink()
    (machine.local / _FULL).unlink()

    assert machine.verify(_LIGHT) == {"status": "missing"}
    assert machine.listed()["check"] is None


def test_the_list_hides_the_success_of_a_copy_that_is_gone(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slow_check(machine, monkeypatch)
    (machine.copies / _LIGHT).unlink()

    assert machine.listed()["check"] is None


def test_a_result_nobody_has_seen_is_told_with_its_time(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _slow_check(machine, monkeypatch)

    out = machine.verify(_LIGHT)

    assert out["status"] == "verified"
    assert out["checked_at"]
    assert len(reads) == 1


def test_a_look_joined_for_fewer_archives_looks_at_the_others_too(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = threading.Event()
    release = threading.Event()
    real = backups._look_at

    def slow(records: list[ArchiveRecord], found: dict[Path, str]) -> None:
        asked.set()
        release.wait(30)
        real(records, found)

    monkeypatch.setattr(backups, "_look_at", slow)
    records = sorted(read_profiles()[0][profile_key(machine.vault)].archives, key=lambda r: r.name)
    old, light = (r for r in records if r.directory == str(machine.copies))
    first = threading.Thread(target=backups._presence, args=([light],))
    first.start()
    assert asked.wait(30)
    threading.Timer(0.2, release.set).start()
    seen = backups._presence([light, old])
    first.join(30)

    assert seen == {light.path: "present", old.path: "present"}


@needs_node
def test_a_dated_result_says_when_it_was_found(tmp_path: Path) -> None:
    french = json.dumps(companion_i18n_bundle("fr"))
    out = _run_page(
        tmp_path,
        _OPEN
        + f"""
const now = new Date().toISOString();
const at = (lang) => new Date(now).toLocaleTimeString(lang,
  {{ hour: "2-digit", minute: "2-digit" }});
await answers({{ status: "missing", checked_at: now }});
out.en = verdict();
out.times = [at("en"), at("fr")];
APP_STATE.i18n = {french};
document.documentElement.lang = "fr";
out.fr = verifyText({{ status: "missing", checked_at: now }});
""",
    )

    english_time, french_time = out["times"]
    assert out["en"].endswith(f" Check made: today at {english_time}.")
    assert out["fr"].endswith(f" Vérification faite : aujourd'hui à {french_time}.")


def test_a_check_that_dies_is_never_read_as_verified(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backups, "_check", lambda *_args: None)

    assert machine.verify(_LIGHT)["status"] == "failed"


def test_a_refused_access_is_not_called_a_slow_folder(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.stat

    def refusing(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if str(path).startswith(str(machine.copies)):
            raise PermissionError(13, "denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", refusing)
    rows = machine.listed()["rows"]
    machine.local.joinpath(_FULL).unlink()
    out = machine.verify(_LIGHT)
    monkeypatch.undo()

    assert [row["presence"] for row in rows] == ["present", "denied", "denied"]
    assert out == {"status": "denied"}


def test_a_second_window_waits_for_the_look_already_going(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = threading.Event()
    real = backups._look_at

    def slow(records: list[ArchiveRecord], found: dict[Path, str]) -> None:
        asked.set()
        time.sleep(0.5)
        real(records, found)

    monkeypatch.setattr(backups, "_look_at", slow)
    first: list[dict[str, Any]] = []
    window = threading.Thread(target=lambda: first.append(machine.listed()))
    window.start()
    assert asked.wait(30)
    second = machine.listed()
    window.join(30)

    for view in (*first, second):
        assert [row["presence"] for row in view["rows"]] == ["present"] * 3


def test_read_only_mode_lists_but_does_not_check(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    assert machine.listed()["state"] == "listed"
    with pytest.raises(ReadOnlyModeError):
        machine.verify(_LIGHT)


def test_the_list_needs_the_session_token_and_takes_no_path(
    machine: _Machine, tmp_path: Path
) -> None:
    server, _url, token = create_companion_server(profile_path=machine.profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:

        def get(headers: dict[str, str], query: str = "") -> tuple[int, dict[str, Any]]:
            connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=60)
            connection.request("GET", f"/api/backup/archives{query}", headers=headers)
            answer = connection.getresponse()
            body = json.loads(answer.read())
            connection.close()
            return answer.status, body

        assert get({})[0] == 403
        status, body = get({"X-Datacron-Token": token}, f"?path={tmp_path}")
        assert (status, [row["name"] for row in body["rows"]]) == (
            200,
            [_FULL, _LIGHT, _OLD],
        )
    finally:
        server.shutdown()
        server.server_close()


_LISTING = """
const rows = (count) => Array.from({ length: count }, (_, index) => ({
  name: "a" + index + ".zip", folder: "D:/copies", created: "2026-12-20T10:00:00+00:00",
  size: 2500000, complete: index !== 0, problems: index ? 0 : 1, failed_check: false,
  only_local: false, history: true, presence: index ? "present" : "unknown" }));
const listed = (count) => ({ state: "listed", last: "a0.zip", rows: rows(count),
  restore: { archive: "'D:/copies/a0.zip'", separate_memory: true } });
const items = () => byId("backup-list-rows").children[0].children;
// The page sets a line with options in pieces; the fake page joins pieces by a newline.
const line = (id) => byId(id).children.map((piece) => piece.textContent).join("");
const whole = (id) => byId(id).children
  .filter((piece) => piece.className === "nowrap").map((piece) => piece.textContent);
"""


@needs_node
def test_the_folders_are_looked_at_only_when_the_list_is_opened(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTING
        + """
let asked = 0;
routes["/api/backup/archives"] = () => { asked += 1; return [200, listed(7)]; };
renderBackup({ state: "ok" });
await click("btn-global-refresh");
out.loaded = asked;
renderBackup({ state: "ok" });
out.offered = byId("row-backup-list").hidden;
await click("btn-backup-list");
out.opened = [asked, byId("backup-list-view").hidden, items().length,
  byId("btn-backup-list-all").hidden, byId("backup-list-summary").textContent];
out.first = items()[0].textContent;
await click("btn-backup-list-all");
out.all = [items().length, byId("btn-backup-list-all").hidden, asked];
await click("btn-backup-list-refresh");
out.refreshed = asked;
out.command = line("backup-restore-command");
out.whole = [whole("backup-restore-command"), whole("backup-restore-hint")];
out.hint = [line("backup-restore-hint"), byId("backup-restore-where").hidden];
await click("btn-backup-list");
out.closed = [byId("backup-list-view").hidden, asked];
renderBackup({ state: "none" });
out.none = byId("row-backup-list").hidden;
""",
    )

    assert out["loaded"] == 0
    assert out["offered"] is False
    assert out["opened"] == [1, False, 5, False, "7 backups listed."]
    assert "2.4 MB" in out["first"]
    assert "incomplete: 1 file missing" in out["first"]
    assert "not known" in out["first"]
    assert out["all"] == [7, True, 1]
    assert out["refreshed"] == 2
    assert out["command"] == (
        "datacron import 'D:/copies/a0.zip' --vault 'EMPTY-FOLDER' "
        "--memory-vault 'EMPTY-MEMORY-FOLDER' --dry-run"
    )
    assert out["closed"] == [True, 2]
    assert out["none"] is True
    assert out["whole"] == [["--vault", "--memory-vault", "--dry-run"], ["--dry-run"]]
    assert out["hint"] == [companion_i18n_bundle("en")["backups"]["restore_hint_two"], False]


@needs_node
def test_checking_sends_a_name_and_says_what_was_found(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTING
        + """
routes["/api/backup/archives"] = () => [200, listed(1)];
renderBackup({ state: "ok" });
await click("btn-backup-list");
const answer = async (body) => {
  routes["/api/backup/verify"] = () => [200, body];
  await click("btn-backup-verify");
  return byId("backup-verify-result").textContent;
};
out.ok = await answer({ status: "verified", files: 4, incomplete: false });
out.missing = await answer({ status: "missing" });
out.failed = await answer({ status: "failed", reason: "Broken." });
out.sent = calls.filter((c) => c[0] === "/api/backup/verify")[0][1];
""",
    )

    assert out["ok"] == "The last copy was checked: 4 files read back as written."
    assert out["missing"] == ("The archive was not found in its folder, so nothing was checked.")
    assert out["failed"] == "The check failed: Broken."
    assert out["sent"] == {"name": "a0.zip"}


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_every_answer_of_the_list_has_its_words(locale: str) -> None:
    words = companion_i18n_bundle(locale)["backups"]
    checks = ("failed", "missing", "unreachable", "unknown", "running", "denied")
    keys = [f"check_{name}" for name in checks]
    presences = ("present", "missing", "unreachable", "unknown", "denied")
    keys += [f"presence_{name}" for name in presences]
    keys += [f"state_{name}" for name in ("no_vault", "none", "moved", "unreadable")]

    assert not [key for key in keys if not words.get(key)]


_OPEN = (
    _LISTING
    + """
routes["/api/backup/archives"] = () => [200, listed(1)];
renderBackup({ state: "ok" });
await click("btn-backup-list");
const verdict = () => byId("backup-verify-result").textContent;
const answers = async (body) => {
  routes["/api/backup/verify"] = () => [200, body];
  await click("btn-backup-verify");
};
"""
)


@needs_node
def test_a_passed_check_says_what_the_archive_does_not_hold(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _OPEN
        + """
const base = { status: "verified", files: 3, incomplete: false, history_included: true,
  missing_history: 0, emptied: 0 };
out.all = [];
for (const change of [{}, { missing_history: 4 }, { emptied: 1 }, { history_included: false },
    { only_local: true, folder: "E:/here" }]) {
  await answers(Object.assign({}, base, change));
  out.all.push([verdict(), byId("status-error").textContent]);
}
""",
    )

    words = companion_i18n_bundle("en")["backups"]
    sound = "The last copy was checked: 3 files read back as written."
    partial = f"{sound} {words['verified_partial']} "
    assert [text for text, _kind in out["all"]] == [
        sound,
        partial + "Previous versions of notes missing from it: 4.",
        partial + words["verified_emptied_one"].format(count=1),
        partial + words["verified_no_history"],
        f"{sound} It is the local copy in E:/here.",
    ]
    # A warning is raised in the status bar only when the archive holds less than the vault.
    assert [bool(warned) for _text, warned in out["all"]] == [False, True, True, True, False]


@needs_node
def test_a_verdict_outlives_a_list_that_fails_to_reload(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _OPEN
        + """
routes["/api/backup/archives"] = () => [500, { error: "boom" }];
await answers({ status: "failed", reason: "Broken." });
out.verdict = verdict();
out.status = byId("status-error").textContent;
out.left = ["btn-backup-verify", "backup-restore-hint", "backup-restore-command",
  "btn-copy-restore-command", "backup-restore-where"].map((id) => byId(id).hidden);
""",
    )

    assert out["verdict"] == "The check failed: Broken."
    assert "The check failed: Broken." in out["status"]
    assert out["left"] == [True] * 5


@needs_node
def test_a_failed_refresh_leaves_nothing_of_the_old_list_to_press(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _OPEN
        + """
routes["/api/backup/archives"] = () => [500, { error: "boom" }];
await click("btn-backup-list-refresh");
out.left = ["btn-backup-verify", "backup-restore-hint", "backup-restore-command",
  "btn-copy-restore-command"].map((id) => byId(id).hidden);
""",
    )

    assert out["left"] == [True] * 4


@needs_node
def test_an_open_list_goes_with_the_backup_it_listed(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _OPEN
        + """
renderBackup({ state: "none" });
out.view = byId("backup-list-view").hidden;
out.rows = byId("backup-list-rows").children.length;
""",
    )

    assert out == {"view": True, "rows": 0}


@needs_node
def test_the_list_says_the_check_that_is_going_or_has_ended(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTING
        + """
let check = { status: "running" };
routes["/api/backup/archives"] = () => [200, Object.assign(listed(1), { check: check })];
renderBackup({ state: "ok" });
await click("btn-backup-list");
out.going = byId("backup-verify-result").textContent;
check = { status: "missing" };
await click("btn-backup-list-refresh");
out.done = byId("backup-verify-result").textContent;
""",
    )

    words = companion_i18n_bundle("en")["backups"]
    assert out == {"going": words["check_running"], "done": words["check_missing"]}


@needs_node
def test_a_size_is_counted_as_the_command_line_counts_it(tmp_path: Path) -> None:
    out = _run_page(tmp_path, "out.size = archiveSize(123456789);\n")

    assert out["size"] == "117.7 MB"


@needs_node
@pytest.mark.parametrize("stopped", [False, True])
def test_vault_yaml_is_blamed_only_for_what_it_stops(tmp_path: Path, stopped: bool) -> None:
    out = _run_page(
        tmp_path,
        f"const stopped = {json.dumps(stopped)};\n"
        + """
APP_STATE.readiness.vault_ready = true;
APP_STATE.vault_config_snapshot = { valid: false };
routes["/api/history"] = () => {
  if (stopped) throw new Error("no answer");
  return [500, { error: "boom" }];
};
routes["/api/backup/archives"] = () => [500, { error: "boom" }];
await click("btn-history-reload");
out.history = byId("history-output").textContent;
await loadBackupList().catch(() => {});
out.list = byId("backup-list-rows").textContent;
""",
    )

    blamed = companion_i18n_bundle("en")["app"]["config_invalid_page"]
    assert (blamed in out["history"]) is (not stopped)
    assert blamed not in out["list"]


@needs_node
def test_a_stopped_panel_no_longer_says_the_backup_is_up_to_date(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const badge = () => byId("backup-badge").hidden;
APP_STATE.backup = { state: "ok" };
renderBackup(APP_STATE.backup);
out.before = badge();
showPanelStopped();
out.stopped = badge();
renderBackup(APP_STATE.backup);
out.redrawn = badge();
hidePanelStopped();
out.after = badge();
""",
    )

    assert out == {"before": False, "stopped": True, "redrawn": True, "after": False}


@pytest.mark.parametrize(
    ("locale", "opening"), [("en", "According to its settings"), ("fr", "D'après ses réglages")]
)
def test_an_unrecorded_run_is_not_stated_as_a_fact(locale: str, opening: str) -> None:
    words = companion_i18n_bundle(locale)["home"]

    assert words["backup_docs_excluded"].startswith(opening)
    assert not words["backup_docs_left_out"].startswith(opening)
