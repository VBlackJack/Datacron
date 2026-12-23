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
"""What the panel says of a check names the copy that was read, and never another."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from datacron.backup import runner
from datacron.companion import api, backups
from datacron.companion.api import companion_i18n_bundle
from datacron.companion.folders import CompanionRefusalError
from datacron.companion.ui import render_companion_html

from .test_audit_20261221_companion import _run_page, needs_node
from .test_companion_backups_2026_12 import (
    _FULL,
    _LIGHT,
    _LISTING,
    _OLD,
    _Machine,
    _manifest,
    _private_machine,
)
from .test_companion_backups_use_2026_12 import _LISTED, _change

__all__ = ["_private_machine"]


@pytest.fixture(name="machine")
def _machine(tmp_path: Path) -> _Machine:
    return _Machine(tmp_path)


def _join() -> None:
    for thread in list(backups._CHECKING.values()):
        thread.join(30)


def _long_check(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, name: str
) -> tuple[threading.Event, list[Path]]:
    """Start a check that outlasts its request; return what ends it and what was read."""
    release = threading.Event()
    reads: list[Path] = []

    def slow(path: Path) -> Any:
        reads.append(path)
        release.wait(30)
        return _manifest()

    monkeypatch.setattr(runner, "verify_archive", slow)
    monkeypatch.setattr(backups, "_VERIFY_SECONDS", 0.2)
    assert machine.verify(name) == {"status": "running"}
    return release, reads


def _asked(machine: _Machine, name: str) -> dict[str, Any]:
    return asyncio.run(
        backups.get_companion_backup_check({"name": name}, profile_path=machine.profile)
    )


# -- the copy that was read --------------------------------------------------------


def test_the_answer_the_poll_and_the_list_name_the_copy_that_was_read(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    release, _reads = _long_check(machine, monkeypatch, _FULL)
    release.set()
    _join()

    named = (_FULL, "2026-12-03T10:00:00+00:00", str(machine.local))
    for out in (_asked(machine, _FULL), machine.listed()["check"], machine.verify(_FULL)):
        assert (out["name"], out["date"], out["folder"]) == named


@needs_node
def test_a_drive_connected_after_a_check_does_not_make_it_about_the_offered_copy(
    machine: _Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = tmp_path / "drive"
    _change(machine, {_OLD: {"directory": str(drive)}, _FULL: {"complete": False, "problems": 1}})
    release, _reads = _long_check(machine, monkeypatch, _FULL)
    release.set()
    _join()
    _asked(machine, _FULL)
    drive.mkdir()
    (drive / _OLD).write_bytes(b"not an archive")

    view = machine.listed()

    assert (view["offered"]["name"], view["check"]["name"]) == (_OLD, _FULL)
    out = _run_page(
        tmp_path,
        f"const view = {json.dumps(view)};"
        + """
routes["/api/backup/archives"] = () => [200, view];
renderBackup({ state: "ok" });
await click("btn-backup-list");
out.verdict = byId("backup-verify-result").textContent;
""",
    )
    assert out["verdict"].startswith("The last copy was checked: ")
    assert "offered copy" not in out["verdict"]


_RUNS = """
const copyOf = (name, set, day) => Object.assign(rows(2)[1],
  { name: name, set: set, created: "2026-11-" + day + "T10:00:00+00:00" });
const said = (list, over) => {
  BACKUP_LIST = list;
  return verifyText(Object.assign({ status: "verified", files: 5 }, over));
};
const read = (row) => ({ name: row.name, date: row.created });
const newest = copyOf("new.zip", "n", "20");
const older = copyOf("old.zip", "o", "10");
const day = (row) => formatWhen(row.created);
"""


@needs_node
def test_the_sentence_of_a_check_is_decided_by_the_copy_that_was_read(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTING
        + _RUNS
        + """
const rows2 = [newest, older];
// The newest was read; an older one, which failed its check, is what a check would read now.
out.failedOlder = said({ rows: rows2, offered: null, newer: { why: "incomplete" },
  older_target: { date: older.created } }, read(newest));
// A backup ended during the check: the new copy is offered, the one read is older.
out.during = said({ rows: rows2, offered: { name: "new.zip" }, newer: null }, read(older));
out.passedOver = said({ rows: rows2, offered: { name: "old.zip" },
  newer: { why: "missing" } }, read(older));
out.other = said({ rows: rows2, offered: { name: "new.zip" },
  newer: { why: "missing" } }, read(older));
out.unlisted = said(null, read(older));
out.days = [day(older)];
""",
    )

    (date,) = out["days"]
    dated = f"The copy of an older backup ({date}) was checked: 5 files read back as written."
    assert out["failedOlder"] == "The last copy was checked: 5 files read back as written."
    assert out["during"] == dated
    assert out["passedOver"] == "The offered copy was checked: 5 files read back as written."
    assert out["other"] == dated
    assert out["unlisted"] == f"The copy of {date} was checked: 5 files read back as written."


# -- no check while a backup runs --------------------------------------------------


@pytest.mark.parametrize(
    ("language", "sentence"),
    [
        ("en", "A backup of this vault is running: check again when it has ended."),
        (
            "fr",
            "Une sauvegarde de ce vault est en cours : vérifiez à nouveau quand elle sera "
            "terminée.",
        ),
    ],
)
def test_no_check_starts_while_a_backup_of_the_vault_runs(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, language: str, sentence: str
) -> None:
    profile = json.loads(machine.profile.read_text("utf-8"))
    machine.profile.write_text(json.dumps({**profile, "ui_language": language}), "utf-8")
    started, release = threading.Event(), threading.Event()
    reads: list[Path] = []

    def run(_key: str, _settings: Any) -> None:
        started.set()
        release.wait(30)
        raise OSError("stopped by the test")

    def read(path: Path) -> Any:
        reads.append(path)
        return _manifest()

    monkeypatch.setattr(api, "run_backup", run)
    monkeypatch.setattr(runner, "verify_archive", read)
    errors: list[BaseException] = []

    def backup() -> None:
        try:
            asyncio.run(api.run_companion_backup({}, profile_path=machine.profile))
        except ValueError as exc:
            errors.append(exc)

    thread = threading.Thread(target=backup)
    thread.start()
    try:
        assert started.wait(30)
        with pytest.raises(CompanionRefusalError) as refused:
            machine.verify(_FULL)
    finally:
        release.set()
        thread.join(30)

    assert (refused.value.code, refused.value.http_status) == ("busy", HTTPStatus.CONFLICT)
    assert str(refused.value) == sentence
    assert reads == []
    assert len(errors) == 1
    # The run is over, however it ended: a check reads again.
    assert machine.verify(_FULL)["status"] == "verified"


@needs_node
def test_the_page_locks_the_check_while_it_backs_up_and_says_a_refusal(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
await open(two());
let release;
const real = apiCall;
apiCall = async (path, ...rest) => {
  if (path === "/api/backup") await new Promise((resolve) => { release = resolve; });
  return real(path, ...rest);
};
routes["/api/backup"] = () => [200, { status: "success" }];
await click("btn-backup-run");
out.during = [byId("backup-list-view").hidden, BUSY];
await click("btn-backup-verify");
out.sent = calls.filter((c) => c[0] === "/api/backup/verify").length;
release();
await settle();
apiCall = real;
// A backup started from another window of the panel.
await open(two());
routes["/api/backup/verify"] = () => [409, { error: "A backup is running.", code: "busy" }];
await click("btn-backup-verify");
out.bar = byId("status-error").textContent;
out.locked = byId("btn-backup-run").disabled;
""",
    )

    assert out["during"] == [True, True]
    assert out["sent"] == 0
    assert "A backup is running." in out["bar"]
    assert out["locked"] is False


# -- the way out of a failed check -------------------------------------------------


_FAILED_ROW = (
    _LISTED
    + """
const marked = two();
marked.rows[1].failed_check = true;
const walk = (node) => [node, ...node.children.flatMap(walk)];
const checks = () => walk(byId("backup-list-rows"))
  .filter((node) => node.textContent === "Check this copy");
const press = async (node) => { node.listeners.click.forEach((fn) => fn()); await settle(); };
"""
)


@needs_node
def test_a_copy_whose_check_failed_can_be_checked_again_from_its_row(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _FAILED_ROW
        + """
await open(marked);
out.count = checks().length;
out.label = checks()[0].getAttribute("aria-label");
out.expected = "Check this copy: " + formatWhen(marked.rows[1].created) + ", in D:/copies";
routes["/api/backup/verify"] = () => [200, { status: "verified", files: 5,
  name: "light.zip", date: marked.rows[1].created, folder: "D:/copies" }];
routes["/api/backup/archives"] = () => [200, two()];
await press(checks()[0]);
await settle();
out.sent = calls.filter((c) => c[0] === "/api/backup/verify")[0][1];
out.left = checks().length;
out.verdict = byId("backup-verify-result").textContent;
""",
    )

    assert out["count"] == 1
    assert out["label"] == out["expected"]
    assert out["sent"] == {"name": "light.zip", "only": True}
    assert out["left"] == 0
    assert out["verdict"] == "The last copy was checked: 5 files read back as written."


@needs_node
def test_the_check_of_a_row_is_locked_as_the_other_one(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _FAILED_ROW
        + """
await open(marked);
BACKUP_CHECKING = true;
refreshActionAvailability();
out.checking = checks()[0].disabled;
BACKUP_CHECKING = false;
refreshActionAvailability();
out.free = checks()[0].disabled;
APP_STATE.read_only = true;
renderBackupList();
out.readOnly = checks()[0].disabled;
""",
    )

    assert out == {"checking": True, "free": False, "readOnly": True}


def test_an_untold_result_of_the_other_copy_does_not_answer_for_the_one_asked(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    release, reads = _long_check(machine, monkeypatch, _LIGHT)
    release.set()
    _join()

    out = machine.verify(_FULL)

    assert out["name"] == _FULL
    assert reads == [machine.copies / _LIGHT, machine.local / _FULL]


def test_a_row_never_has_another_copy_read_in_place_of_its_own(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[Path] = []

    def read(path: Path) -> Any:
        reads.append(path)
        return _manifest()

    monkeypatch.setattr(runner, "verify_archive", read)
    (machine.local / _FULL).unlink()

    out = asyncio.run(
        backups.verify_companion_backup({"name": _FULL, "only": True}, profile_path=machine.profile)
    )

    assert out == {"status": "missing"}
    assert reads == []


# -- the words ---------------------------------------------------------------------


@needs_node
def test_a_check_that_starts_does_not_repeat_the_verdict_of_the_list(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
await open(two({ check: { status: "missing" } }));
let release;
const real = apiCall;
apiCall = async (path, ...rest) => {
  if (path === "/api/backup/verify") await new Promise((resolve) => { release = resolve; });
  return real(path, ...rest);
};
routes["/api/backup/verify"] = () => [200, { status: "missing" }];
await click("btn-backup-verify");
out.during = byId("backup-verify-result").textContent;
release();
await settle();
""",
    )

    assert out["during"] == "Checking the copy: the whole archive is read..."


@needs_node
@pytest.mark.parametrize("polling", [False, True])
def test_a_program_that_stops_during_a_check_is_said_in_plain_words(
    tmp_path: Path, polling: bool
) -> None:
    out = _run_page(
        tmp_path,
        f"const polling = {json.dumps(polling)};"
        + _LISTED
        + """
await open(two());
BACKUP_POLL_MS = 5;
const gone = () => { throw new TypeError("Failed to fetch"); };
routes["/api/backup/verify"] = polling ? () => [200, { status: "running" }] : gone;
routes["/api/backup/check"] = gone;
await click("btn-backup-verify");
await settle();
out.bar = byId("status-error").textContent;
out.expected = i18nText("app.no_answer");
""",
    )

    assert out["expected"] in out["bar"]
    assert "Failed to fetch" not in out["bar"]


@needs_node
@pytest.mark.parametrize(
    ("language", "opening", "light"),
    [
        (
            "en",
            "Older complete copy: ",
            "on this computer, in E:/here. A copy without the change history is also in F:/sync.",
        ),
        (
            "fr",
            "Copie complète plus ancienne : ",
            "sur cet ordinateur, dans E:/here. Une copie sans l'historique des changements est "
            "aussi dans F:/sync.",
        ),
    ],
)
def test_an_older_copy_in_two_places_names_both(
    tmp_path: Path, language: str, opening: str, light: str
) -> None:
    out = _run_page(
        tmp_path,
        f"APP_STATE.i18n = {json.dumps(companion_i18n_bundle(language))};"
        + """
out.card = backupLastCopy({ state: "ok", last_copy: { date: "2026-11-10T10:00:00+00:00",
  folder: "E:/here", only_local: true, older: true, light_folder: "F:/sync" } });
""",
    )

    assert out["card"].startswith(opening)
    assert out["card"].endswith(light)


@needs_node
def test_a_reread_state_keeps_the_words_of_the_check_button(tmp_path: Path) -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    translated = [
        (found.group(1), re.search(r'data-i18n="([^"]+)"', tag))
        for tag in re.findall(r"<[^>]+>", html)
        if (found := re.search(r'\sid="([^"]+)"', tag))
    ]
    marked = {name: key.group(1) for name, key in translated if key}
    assert marked["btn-backup-list-refresh"] == "backups.refresh"

    out = _run_page(
        tmp_path,
        f"const marked = {json.dumps(marked)};"
        + _LISTED
        + """
Object.entries(marked).forEach(([id, key]) => byId(id).setAttribute("data-i18n", key));
document.querySelectorAll = (selector) => selector === "[data-i18n]"
  ? Object.keys(marked).map(byId) : [];
await open(two({ offered: { name: "full.zip" }, newer: { why: "missing",
  date: "2026-11-20T10:00:00+00:00" } }));
await click("btn-global-refresh");
routes["/api/backup/archives"] = () => [200, BACKUP_LIST];
applyTranslations(APP_STATE.i18n, "en");
out.button = byId("btn-backup-verify").textContent;
""",
    )

    assert out["button"] == "Check the offered copy"
