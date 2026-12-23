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
    reset_settings_cache()
    yield
    reset_settings_cache()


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
            self._record(self.copies, "old.zip", 1, "a", KIND_DESTINATION),
            self._record(self.copies, "new.zip", 2, "b", KIND_DESTINATION, problems=2),
            self._record(self.local, "new.zip", 3, "b", KIND_LOCAL),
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
    (machine.copies / "old.zip").unlink()

    view = machine.listed()

    assert view["state"] == "listed"
    assert view["last"] == "new.zip"
    assert [
        (row["name"], row["size"], row["complete"], row["only_local"], row["presence"])
        for row in view["rows"]
    ] == [
        ("new.zip", 1_500_000, True, True, "present"),
        ("new.zip", 1_500_000, False, False, "present"),
        ("old.zip", 1_500_000, True, False, "missing"),
    ]
    assert view["restore"] == {
        "archive": f"'{machine.copies / 'new.zip'}'",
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

    monkeypatch.setattr(backups, "_look_at", slow)
    monkeypatch.setattr(backups, "_PRESENCE_SECONDS", 0.5)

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

    for name in (str(outside), str(machine.copies / "new.zip"), "../copies/new.zip", None, 3):
        with pytest.raises(CompanionRefusalError) as refused:
            machine.verify(name)
        assert refused.value.code == "unknown_archive"

    assert opened == []


def test_checking_passes_the_path_of_the_record_and_records_the_result(
    machine: _Machine,
) -> None:
    out = machine.verify("new.zip")

    assert out["status"] == "failed"
    assert out["reason"]
    # The record that was checked is marked, with its copy of the same name, as
    # ``backup verify`` does; the older archive is untouched.
    assert machine.verified_flags() == [True, False, False]
    assert machine.listed()["rows"][1]["failed_check"] is True


def test_an_archive_that_is_gone_is_not_called_damaged(machine: _Machine) -> None:
    (machine.copies / "old.zip").unlink()

    assert machine.verify("old.zip") == {"status": "missing"}
    assert machine.verified_flags() == [True, True, True]


def test_a_sound_archive_is_reported_as_verified(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Manifest:
        files = (1, 2, 3)
        incomplete = False

    seen: list[Path] = []

    def verify(target: str) -> tuple[Path, Manifest]:
        seen.append(Path(target))
        return Path(target), Manifest()

    monkeypatch.setattr(backups, "verify_named_archive", verify)

    assert machine.verify("new.zip") == {"status": "verified", "files": 3, "incomplete": False}
    assert seen == [machine.copies / "new.zip"]


def test_a_long_check_is_waited_for_a_set_time(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow(_path: Path) -> SimpleNamespace:
        release.wait(30)
        return SimpleNamespace(files=(), incomplete=False)

    monkeypatch.setattr(runner, "verify_archive", slow)
    monkeypatch.setattr(backups, "_VERIFY_SECONDS", 0.5)

    try:
        first = machine.verify("new.zip")
        second = machine.verify("new.zip")
    finally:
        release.set()
    for thread in backups._CHECKING.values():
        thread.join(30)

    assert first == second == {"status": "running"}


def test_read_only_mode_lists_but_does_not_check(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    assert machine.listed()["state"] == "listed"
    with pytest.raises(ReadOnlyModeError):
        machine.verify("new.zip")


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
            ["new.zip", "new.zip", "old.zip"],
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
out.command = byId("backup-restore-command").textContent;
await click("btn-backup-list");
out.closed = [byId("backup-list-view").hidden, asked];
renderBackup({ state: "none" });
out.none = byId("row-backup-list").hidden;
""",
    )

    assert out["loaded"] == 0
    assert out["offered"] is False
    assert out["opened"] == [1, False, 5, False, "7 archives listed."]
    assert "2.5 MB" in out["first"]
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
    keys = [f"check_{name}" for name in ("failed", "missing", "unreachable", "unknown", "running")]
    keys += [f"presence_{name}" for name in ("present", "missing", "unreachable", "unknown")]
    keys += [f"state_{name}" for name in ("no_vault", "none", "moved", "unreadable")]

    assert not [key for key in keys if not words.get(key)]
