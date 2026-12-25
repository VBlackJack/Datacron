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
import re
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
const enter = async () => {
  const event = { key: "Enter", preventDefault: () => {} };
  (byId("inp-restore-path").listeners.keydown || []).forEach((fn) => fn(event));
  await settle();
};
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
progress = [job()];
await click("btn-restore-start");
out.started = started_with();
await free();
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
await enter();
looks = [listed([row({ path: "/b.zip" })], { also: { path: "/b.zip", kind: "file" } })];
hold();
byId("inp-restore-path").value = "/b.zip";
await click("btn-restore-start");
const first = release;
hold();
await click("btn-restore-again");
first();
await settle();
await free();
out.first = started_with();
progress = [job()];
await click("btn-restore-start");
out.started = started_with();
progress = [done()];
await settle();
""",
    )

    assert out["first"] == []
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
await free();
out.first = started_with();
progress = [job()];
await click("btn-restore-start");
out.started = started_with();
progress = [done()];
await settle();
""",
    )

    changed = _fill(_words("en")["field_changed"], button=_words("en")["start"])
    assert out["during"] == [{"shown": True, "enabled": True}, changed]
    assert out["first"] == []
    assert out["started"] == ["/c.zip"]


@needs_node
def test_a_wrong_path_says_so_until_a_row_is_picked(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        """
await open();
looks = [listed([row(), older()], { chosen: null,
  also: { path: "/nowhere", kind: "missing" } })];
await type("inp-restore-path", "/nowhere");
await enter();
out.missing = start();
await pick(1);
out.picked = [byId("inp-restore-path").value, start(), screen().error];
looks = [listed([row(), older()])];
await click("btn-restore-again");
out.kept = rows().map((line) => line.checked);
""",
    )

    assert out["missing"] == {"shown": True, "enabled": False}
    assert out["picked"] == ["/nowhere", {"shown": True, "enabled": True}, ""]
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


# One rule says which copy starts: the drawing, the sentences and the press read it.

# A look that answers by what was typed, and a press of the mouse as a browser does it.
_BY_PATH = r"""
const answers = {};
routes["/api/restore/look"] = (body) => [200, copy(answers[(body || {}).also || ""])];
let changed = false;
const write = async (value) => {
  byId("inp-restore-path").value = value;
  changed = true;
  await fire("inp-restore-path", "input");
};
const press = async () => {
  let kept = false;
  const event = { preventDefault: () => { kept = true; } };
  (byId("btn-restore-start").listeners.mousedown || []).forEach((fn) => fn(event));
  if (!kept && changed) { changed = false; await fire("inp-restore-path", "change"); }
  if (!byId("btn-restore-start").disabled) await click("btn-restore-start");
  await settle();
};
const checked = () => rows().map((line) => line.checked);
const FIRST = "/disk/Datacron Backups/first.zip";
"""


@needs_node
def test_a_row_picked_while_a_path_is_looked_at_starts(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        _BY_PATH
        + """
answers[""] = listed([row(), older()]);
answers["/nowhere"] = listed([row(), older()], { chosen: null,
  also: { path: "/nowhere", kind: "missing" } });
await open();
hold();
await write("/nowhere");
await enter();
await pick(1);
out.picked = [start(), screen().error, checked()];
await free();
out.later = [start(), screen().error, checked()];
progress = [done()];
await press();
out.started = started_with();
""",
    )

    ready = [{"shown": True, "enabled": True}, "", [False, True]]
    assert out["picked"] == ready
    assert out["later"] == ready
    assert out["started"] == ["/disk/Datacron Backups/d.zip"]


@needs_node
def test_a_copy_picked_from_the_typed_folder_stays_after_a_failure(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        _BY_PATH
        + """
const newer = older({ path: FIRST, created: "2026-12-02T08:00:00+01:00" });
answers[""] = listed([row()]);
answers["/disk"] = listed([row(), newer, older()], { chosen: FIRST,
  also: { path: "/disk", kind: "folder" } });
started = failed("target", { path: "/home/a/Datacron" }, { archive: OLD });
await open();
await type("inp-restore-path", "/disk");
await enter();
await pick(2);
await press();
await settle();
out.kept = [byId("inp-restore-path").value, checked()];
await click("btn-restore-again");
out.again = checked();
await press();
out.started = started_with();
""",
    )

    assert out["kept"] == ["/disk", [False, False, True]]
    assert out["again"] == [False, False, True]
    assert out["started"] == ["/disk/Datacron Backups/d.zip"] * 2


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_typed_folder_without_a_copy_starts_nothing(tmp_path: Path, language: str) -> None:
    out = _run(
        tmp_path,
        language,
        _BY_PATH
        + """
answers[""] = listed([row()]);
answers["/empty"] = listed([row()], { chosen: null,
  also: { path: "/empty", kind: "folder" } });
await open();
await write("/empty");
await press();
out.said = [screen().error, start().enabled, checked(), started_with()];
await pick(0);
out.picked = [byId("inp-restore-path").value, screen().error, start().enabled];
await write("");
await press();
out.first = started_with();
progress = [done()];
await press();
out.started = started_with();
""",
    )
    words = _words(language)

    assert out["said"] == [_fill(words["also_empty"], path="/empty"), False, [False], []]
    assert out["picked"] == ["/empty", "", True]
    assert out["first"] == []
    assert out["started"] == ["/stick/Datacron 1/Datacron-copy.zip"]


@needs_node
def test_the_first_click_after_a_path_is_typed_looks_and_the_next_starts(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        _BY_PATH
        + """
answers[""] = listed([row()]);
answers["/c.zip"] = listed([row({ path: "/c.zip" })], { also: { path: "/c.zip", kind: "file" } });
answers["/nowhere"] = listed([row()], { chosen: null,
  also: { path: "/nowhere", kind: "missing" } });
await open();
await write("/nowhere");
await press();
out.nowhere = [sent("/api/restore/look").length, started_with(), screen().error];
await write("/c.zip");
out.typed = [start(), checked(), screen().now];
await press();
out.first = started_with();
progress = [done()];
await press();
out.started = started_with();
""",
    )
    words = _words("en")

    assert out["nowhere"] == [2, [], _fill(words["also_missing"], path="/nowhere")]
    assert out["typed"] == [
        {"shown": True, "enabled": True},
        [False],
        _fill(words["field_changed"], button=words["start"]),
    ]
    assert out["first"] == []
    assert out["started"] == ["/c.zip"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize(
    ("state", "failed", "sentence"),
    [("ok", True, "also_failed"), ("damaged", False, "also_unusable")],
)
def test_a_typed_copy_that_cannot_start_says_so(
    tmp_path: Path, language: str, state: str, failed: bool, sentence: str
) -> None:
    out = _run(
        tmp_path,
        language,
        _BY_PATH
        + f"""
answers[""] = listed([row()]);
const also = {{ path: "/c.zip", kind: "file" }};
if ({json.dumps(failed)}) also.failed = true;
answers["/c.zip"] = listed([row(), row({{ path: "/c.zip", state: "{state}" }})],
  {{ chosen: null, also: also }});
await open();
await write("/c.zip");
await press();
out.said = [screen().error, start().enabled, checked(), started_with()];
""",
    )

    words = _words(language)
    assert out["said"] == [
        _fill(words[sentence], path="/c.zip"),
        False,
        [False, False],
        [],
    ]


@needs_node
def test_a_folder_looked_at_by_the_press_is_shown_and_said(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        "en",
        _BY_PATH
        + """
answers[""] = listed([row()]);
answers["/disk"] = listed([row(), older()], { chosen: OLD,
  also: { path: "/disk", kind: "folder" } });
await open();
await write("/disk");
await press();
out.first = [started_with(), screen().now, checked()];
progress = [done()];
await press();
out.started = started_with();
""",
    )
    words = _words("en")

    head, tail = _fill(words["checked_now"], button=words["start"]).split("{copy}")
    assert out["first"][0] == []
    assert out["first"][1].startswith(head)
    assert out["first"][1].endswith(tail)
    assert "/disk/Datacron Backups" in out["first"][1]
    assert out["first"][2] == [False, True]
    assert out["started"] == ["/disk/Datacron Backups/d.zip"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_end_of_a_copy_of_the_assistants_speaks_of_no_notes(
    tmp_path: Path, language: str
) -> None:
    out = _run(
        tmp_path,
        language,
        """
progress = [job()];
await restore();
progress = [done({ own_notes: false, memory: "/home/a/Datacron/memory" })];
await settle();
out.facts = screen().facts;
""",
    )

    assert _words(language)["two_folders"] not in out["facts"]


@pytest.mark.parametrize(("language", "before"), [("en", r"\bon"), ("fr", r"\b(?:le|du)")])
def test_no_sentence_puts_a_word_before_a_date_that_brings_its_own(
    language: str, before: str
) -> None:
    bundle = companion_i18n_bundle(language)
    texts = [*bundle["restore"].values(), bundle["backups"]["restore_none_incomplete"]]

    assert [text for text in texts if re.search(before + r" \{date\}", text)] == []
