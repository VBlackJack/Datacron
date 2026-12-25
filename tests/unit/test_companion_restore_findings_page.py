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
"""The restore block starts what was asked, and says what is true at each moment."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datacron.companion.api import companion_i18n_bundle

from .test_audit_20261221_companion import needs_node
from .test_companion_restore_page import _LANGUAGES, _SAVE, _fill, _page, _words

# A look that answers only when the scenario lets it, and the rows by their place.
_HELD = r"""
const realCall = apiCall;
let gate = null;
let release = null;
apiCall = async (...args) => {
  if (gate && args[0] === "/api/restore/look") await gate;
  return realCall(...args);
};
const hold = () => { gate = new Promise((resolve) => { release = resolve; }); };
const free = async () => { gate = null; release(); await settle(); };
const pick = async (index) => {
  const radio = byId("restore-copy-rows").children[index].children[0];
  radio.checked = true;
  (radio.listeners.change || []).forEach((fn) => fn());
  await settle();
};
const started_with = () => sent("/api/restore/start").map((body) => body.archive);
const STICK = "/stick/Datacron 1/Datacron-copy.zip";
const OLD = "/disk/Datacron Backups/d.zip";
"""


def _run(tmp_path: Path, language: str, scenario: str) -> dict[str, Any]:
    return _page(tmp_path, language, _HELD + scenario)


@needs_node
def test_a_press_during_a_look_starts_the_copy_that_was_checked(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
await open();
const newer = row({ path: "/h/Datacron 2/Datacron-copy.zip" });
looks = [listed([newer, row()])];
hold();
await click("btn-restore-again");
out.looking = [screen().now, start().enabled];
await click("btn-restore-start");
progress = [job()];
await free();
out.started = started_with();
progress = [done()];
await settle();
""",
    )

    assert out["looking"] == [_words("en")["looking"], True]
    assert out["started"] == ["/stick/Datacron 1/Datacron-copy.zip"]


@needs_node
def test_a_press_starts_the_path_of_the_field_and_no_other(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
await open();
looks = [listed([row({ path: "/a.zip" })], { also: { path: "/a.zip", kind: "file" } })];
await type("inp-restore-path", "/a.zip");
looks = [listed([row({ path: "/b.zip" })], { also: { path: "/b.zip", kind: "file" } })];
hold();
byId("inp-restore-path").value = "/b.zip";
await click("btn-restore-start");
const first = release;
hold();
await click("btn-restore-again");
progress = [job()];
first();
await settle();
await free();
out.started = started_with();
progress = [done()];
await settle();
""",
    )

    assert out["started"] == ["/b.zip"]


@needs_node
def test_a_folder_typed_and_pressed_at_once_waits_for_a_choice(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
await open();
looks = [listed([row(), older()], { chosen: OLD, also: { path: "/disk", kind: "folder" } })];
hold();
await type("inp-restore-path", "/disk");
await click("btn-restore-start");
await free();
out.started = started_with();
await click("btn-restore-start");
out.then = started_with();
progress = [done()];
await settle();
""",
    )

    assert out["started"] == []
    assert out["then"] == ["/disk/Datacron Backups/d.zip"]


@needs_node
def test_the_first_press_after_a_paste_is_not_lost(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
looks = [listed([])];
await open();
looks = [listed([row({ path: "/c.zip" })], { also: { path: "/c.zip", kind: "file" } })];
hold();
await type("inp-restore-path", "/c.zip");
out.during = [start(), screen().now];
await click("btn-restore-start");
progress = [job()];
await free();
out.started = started_with();
progress = [done()];
await settle();
""",
    )

    assert out["during"] == [{"shown": True, "enabled": True}, _words("en")["looking"]]
    assert out["started"] == ["/c.zip"]


@needs_node
def test_a_wrong_path_says_so_and_a_picked_row_empties_it(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
await open();
looks = [listed([row(), older()], { chosen: null,
  also: { path: "/nowhere", kind: "missing" } })];
await type("inp-restore-path", "/nowhere");
out.missing = start();
await pick(1);
out.picked = [byId("inp-restore-path").value, start(), screen().error];
looks = [listed([row(), older()])];
await click("btn-restore-again");
out.kept = rows().map((line) => line.checked);
""",
    )

    assert out["missing"] == {"shown": True, "enabled": False}
    assert out["picked"] == ["", {"shown": True, "enabled": True}, ""]
    assert out["kept"] == [False, True]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_after_a_failure_a_new_look_is_said(tmp_path: Path, language: str) -> None:
    out = _run(
        tmp_path,
        language,
        """
started = failed("gone", { path: "/c.zip" });
await open();
hold();
await click("btn-restore-start");
await settle();
out.again = shown("btn-restore-again");
await free();
await click("btn-restore-again");
out.after = [screen().title, screen().now, sent("/api/restore/close").length];
""",
    )
    words = _words(language)

    assert out["again"] is True
    assert out["after"] == [
        words["choose_title"],
        _fill(words["found_chosen_one"], count=1),
        1,
    ]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_change_of_language_redraws_the_block(tmp_path: Path, language: str) -> None:
    other = "fr" if language == "en" else "en"
    bundle = json.dumps(companion_i18n_bundle(other))
    out = _run(
        tmp_path,
        language,
        f"""
await open();
await applyLanguage({{ i18n: {bundle},
  profile_snapshot: STATE.profile_snapshot }}, "{other}");
await settle();
out.screen = [screen().title, screen().now, said("backup-restore-way")];
""",
    )
    words = _words(other)
    home = companion_i18n_bundle(other)["home"]

    assert out["screen"] == [
        words["choose_title"],
        _fill(words["found_chosen_one"], count=1),
        _fill(home["backup_cli_only"], button=words["open"]),
    ]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_end_says_whose_notes_came_back_and_from_when(tmp_path: Path, language: str) -> None:
    out = _run(
        tmp_path,
        language,
        """
progress = [job()];
await restore();
progress = [done({ files: 2, own_notes: false, date: "2026-12-20T10:00:00+01:00",
  renamed: { count: 25, names: ["a.md"] }, too_long: 1 })];
await settle();
out.screen = screen();
out.status = said("status-message");
out.date = formatWhen("2026-12-20T10:00:00+01:00");
out.help = [shown("restore-help"), byId("restore-help-link").getAttribute("href")];
""",
    )
    words = _words(language)
    first = _fill(words["done_memory_other"], count=2, folder="/home/a/Datacron")
    names = "a.md, " + _fill(words["more_renamed_other"], count=24)

    assert out["screen"]["now"] == out["status"] == first
    facts = out["screen"]["facts"].split("\n")
    assert facts[0] == _fill(words["copy_date"], date=out["date"])
    assert facts[1] == _fill(words["renamed_other"], count=25, names=names)
    assert out["help"][0] is True
    assert f"/docs/{language}/backup-and-transfer.md#" in out["help"][1]


@needs_node
def test_a_restore_found_again_says_its_facts(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
looks = [listed([row()], { waiting: { folder: "/home/a/Datacron",
  vault: "/home/a/Datacron/notes", memory: null },
  waiting_date: "2026-12-20T10:00:00+01:00",
  waiting_result: result({ aside: "/stick/Datacron-files.zip" }) })];
await open();
out.facts = screen().facts;
""",
    )
    words = _words("en")

    assert out["facts"].split("\n") == [
        _fill(words["aside"], file="/stick/Datacron-files.zip"),
        _fill(words["use_hint"], button=words["use"]),
    ]


@needs_node
def test_a_cancel_is_said(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
progress = [job({ step: "writing", done: 3, total: 4 })];
await restore();
progress = [job({ step: "writing", done: 3, total: 4, stopping: true })];
await click("btn-restore-stop");
await settle();
out.now = screen().now;
progress = [done()];
await settle();
""",
    )

    assert out["now"] == _words("en")["cancelling"]


@needs_node
def test_a_job_used_elsewhere_and_an_ended_refusal_leave_the_screen(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
routes["/api/restore/start"] = () => [409, { code: "job_running", error: "Running." }];
progress = [{ status: "none" }];
const copying = { kind: "copy", status: "running", step: "preparing", done: 0, total: 0,
  files: 0, stalled_seconds: 0, can_stop: true, stopping: false, disk: "E:/",
  disk_label: "E", folder: "Datacron 1" };
routes["/api/emergency/progress"] = () => [200, copying];
await restore();
routes["/api/emergency/progress"] = () => [200, Object.assign(copying,
  { status: "stopped", left: "nothing" })];
await settle();
await settle();
out.error = screen().error;
routes["/api/restore/start"] = () => [200, done()];
await click("btn-restore-start");
out.ended = screen().title;
STATE.restore = { job: null };
await click("btn-global-refresh");
await settle();
out.later = [screen().title, shown("btn-restore-use")];
""",
    )
    words = _words("en")

    assert out["error"] == ""
    assert out["ended"] == words["end_title"]
    assert out["later"] == [words["choose_title"], False]


@needs_node
def test_the_count_of_notes_follows_the_index(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        _SAVE
        + """
routes["/api/sync"] = () => [500, { error: "no" }];
progress = [done()];
await restore();
await settle();
await click("btn-restore-use");
await settle();
out.before = screen().now;
STATE.profile_snapshot.profile.vault_path = "/home/a/Datacron/notes";
STATE.readiness.index_stats = { note_count: 34, chunk_count: 34, generation: 2 };
await click("btn-global-refresh");
out.after = screen().now;
routes["/api/state"] = () => [500, { error: "gone" }];
await refreshState().catch(() => {});
STATE_OLD = true;
renderRestore();
out.old = screen().now;
""",
    )
    words = _words("en")

    assert out["before"].startswith("Your notes are in use, but the search")
    assert out["after"] == _fill(words["searchable_other"], count=34)
    assert out["old"] == words["used_unread"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_damaged_profile_asks_about_the_new_folder(tmp_path: Path, language: str) -> None:
    out = _run(
        tmp_path,
        language,
        _SAVE
        + """
STATE.profile_snapshot.valid = false;
await click("btn-global-refresh");
progress = [done()];
await restore();
await settle();
window.answer = false;
await click("btn-restore-use");
await settle();
out.asked = window.asked[window.asked.length - 1];
out.error = screen().error;
""",
    )
    words = _words(language)

    assert out["asked"] == _fill(words["profile_reset"], folder="/home/a/Datacron/notes")
    assert out["error"] == words["not_changed"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_rows_and_the_hint_say_what_each_case_needs(tmp_path: Path, language: str) -> None:
    out = _run(
        tmp_path,
        language,
        """
const plain = row({ path: "/p/Datacron-files.zip", kind: "plain", state: "plain",
  plain_folders: ["docs", "memory"] });
const aside = row({ path: "/a/Datacron-files.zip", kind: "plain", state: "aside" });
looks = [listed([row({ failed: true }), plain, aside, older()],
  { chosen: OLD, target: "", confined: true })];
looks[0].target = "/home/a/Datacron";
await open();
out.rows = rows().map((line) => [line.text, line.checked]);
out.hint = said("restore-target-hint");
""",
    )
    words = _words(language)
    nav = companion_i18n_bundle(language)["nav"]
    lines = [text for text, _ in out["rows"]]

    assert words["row_failed"] in lines[0]
    assert lines[1].endswith(
        _fill(
            words["row_plain_two"],
            target="/home/a/Datacron",
            page=nav["vaults"],
            settings=nav["settings"],
            notes="/home/a/Datacron/docs",
            memory="/home/a/Datacron/memory",
        )
    )
    assert lines[2].endswith(words["row_aside"])
    assert [checked for _, checked in out["rows"]] == [False, False, False, True]
    assert out["hint"] == words["confined"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_backup_card_keeps_the_way_open_for_an_incomplete_backup(
    tmp_path: Path, language: str
) -> None:
    out = _run(
        tmp_path,
        language,
        """
const date = "2026-12-20T10:00:00+01:00";
BACKUP_LIST = { last: {}, offered: null, restore: null, older: false, holding: null,
  newer: { date: date, why: "incomplete" }, archives: [] };
renderBackupList();
out.hint = said("backup-restore-hint");
out.date = formatWhen(date);
""",
    )
    bundle = companion_i18n_bundle(language)

    assert out["hint"].startswith(
        _fill(
            bundle["backups"]["restore_none_incomplete"],
            date=out["date"],
            button=bundle["restore"]["open"],
        )
    )
