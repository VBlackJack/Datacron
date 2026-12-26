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
"""The page side of the restore: each state of its block, in both languages."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from datacron.companion.api import _COMPANION_I18N_SECTIONS, companion_i18n_bundle
from datacron.companion.ui import render_companion_html

from .test_audit_20261221_companion import _run_page, needs_node

_LANGUAGES = ("en", "fr")
# Failed answers in a row before the page gives up (EMERGENCY_LOST_AFTER in the page).
_LOST_AFTER = 5
_LOCALES = Path(__file__).resolve().parents[2] / "src" / "datacron" / "i18n" / "locales"
# Dashes, curly quotes, the one-character ellipsis, French guillemets and ligatures.
_TYPOGRAPHIC = "[\u2013\u2014\u2018\u2019\u201c\u201d\u2026\u00ab\u00bb\u0153\u00e6]"

# The rows of the look, the job, the answers of the routes, and helpers.
_SETUP = r"""
RESTORE_POLL_MS = 1;
EMERGENCY_POLL_MS = 1;
BACKUP_POLL_MS = 1;
let windows = false;
onWindows = () => windows;
const row = (more) => Object.assign({ path: "/stick/Datacron 1/Datacron-copy.zip",
  folder: "/stick/Datacron 1", name: "Datacron-copy.zip", disk: "BACKUP (H:)", kind: "copy",
  state: "ok", created: "2026-12-24T16:05:00+01:00", size: 2048, own_notes: true,
  incomplete: false, missing: 0, with_history: true, layout: "single", version: "9.0.0",
  installer: null, explorer_opens: true, unreadable: false, plain_folders: [] }, more || {});
const older = (more) => row(Object.assign({ path: "/disk/Datacron Backups/d.zip",
  folder: "/disk/Datacron Backups", name: "d.zip", disk: "", kind: "backup",
  created: "2026-12-01T08:00:00+01:00" }, more || {}));
const listed = (copies, more) => Object.assign({ blocked: "", copies: copies,
  chosen: copies.filter((c) => c.state === "ok").length ? copies[0].path : null,
  target: "/home/a/Datacron", looking: false, also: null, waiting: null,
  waiting_date: null, job: null }, more || {});
const job = (more) => Object.assign({ kind: "restore", status: "running",
  step: "preparing", done: 0, total: 0, can_stop: true, stopping: false,
  archive: "/stick/Datacron 1/Datacron-copy.zip", target: "/home/a/Datacron" }, more || {});
const result = (more) => Object.assign({ folder: "/home/a/Datacron",
  vault: "/home/a/Datacron/notes", memory: null, files: 40,
  missing: { count: 0, names: [] }, renamed: { count: 0, names: [] }, too_long: 0,
  aside: null }, more || {});
const done = (more) => job({ status: "done", step: "finishing", done: 80, total: 80,
  can_stop: false, result: result(more) });
const failed = (reason, params, more) => job(Object.assign({ status: "failed",
  can_stop: false, reason: reason, params: params }, more || {}));
let looks = [listed([row()])];
let progress = [];
let started = job();
routes["/api/restore/look"] = () => [200, looks.length > 1 ? looks.shift() : looks[0]];
routes["/api/restore/start"] = () => [200, started];
routes["/api/restore/progress"] = () => [200,
  progress.length > 1 ? progress.shift() : progress[0]];
routes["/api/restore/cancel"] = () => [200, job({ stopping: true })];
routes["/api/restore/close"] = () => [200, { status: "none" }];
const said = (id) => byId(id).textContent;
const shown = (id) => !byId(id).hidden;
const sent = (path) => calls.filter((c) => c[0] === path).map((c) => c[1]);
const rows = () => byId("restore-copy-rows").children.map((label) => ({
  text: label.children[1].textContent, checked: label.children[0].checked,
  disabled: label.children[0].disabled }));
const fire = async (id, type) => {
  (byId(id).listeners[type] || []).forEach((fn) => fn());
  await settle();
};
const type = async (id, value) => {
  byId(id).value = value;
  await fire(id, "input");
  await fire(id, "change");
};
const start = () => ({ shown: shown("btn-restore-start"),
  enabled: !byId("btn-restore-start").disabled });
const screen = () => ({ title: said("restore-title"), now: said("restore-now"),
  facts: said("restore-facts"), error: said("restore-error") });
const open = async () => { await click("btn-restore-open"); };
const restore = async () => { await open(); await click("btn-restore-start"); };
"""


def _words(language: str) -> dict[str, str]:
    return companion_i18n_bundle(language)["restore"]


def _fill(text: str, **params: object) -> str:
    for name, value in params.items():
        text = text.replace("{" + name + "}", str(value))
    return text


def _page(tmp_path: Path, language: str, scenario: str) -> dict[str, Any]:
    speak = ""
    if language != "en":
        bundle = json.dumps(companion_i18n_bundle(language))
        speak = (
            f"STATE.i18n = {bundle};\n"
            f'STATE.profile_snapshot.profile.ui_language = "{language}";\n'
            'await click("btn-global-refresh");\n'
        )
    return _run_page(tmp_path, speak + _SETUP + scenario)


def test_the_block_is_in_the_page_and_is_named_for_a_screen_reader() -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    card = html[html.index('id="restore-card"') : html.index('id="backup-card"')]

    assert html.index('id="emergency-card"') < html.index('id="restore-card"')
    assert 'aria-controls="restore-view" data-i18n="restore.open"' in card
    assert 'id="restore-title" tabindex="-1"' in card
    assert 'id="restore-now" class="verdict" role="status" tabindex="-1"' in card
    assert 'id="restore-error" class="field-error" role="alert"' in card
    assert 'role="progressbar" aria-labelledby="restore-now"' in card
    assert '<legend data-i18n="restore.legend">' in card
    assert '<label for="inp-restore-path"' in card
    assert '<label for="inp-restore-target"' in card
    # The numbers move at every file: they are never announced.
    assert '<p id="restore-amount" hidden></p>' in card
    assert all('data-always="1"' in button for button in re.findall(r"<button[^>]*>", card))
    home = html[html.index('id="home-restore"') : html.index('id="emergency-card"')]
    assert 'data-i18n="restore.question"' in home
    assert 'data-i18n="restore.open"' in home
    css = html[html.index("#restore-card {") : html.index("#restore-title:focus-visible")]
    assert not re.search(r"width: \d+px", css)
    assert "#restore-card { overflow-wrap: anywhere; }" in css
    # The command of the backup list stays, closed.
    assert '<details id="backup-restore-line" hidden>' in html


def test_every_text_of_the_block_reaches_the_page_in_both_languages() -> None:
    listed = dict(_COMPANION_I18N_SECTIONS)["restore"]
    english, french = (
        json.loads((_LOCALES / f"{language}.json").read_text("utf-8"))["companion"]["restore"]
        for language in _LANGUAGES
    )

    assert list(listed) == list(english) == list(french)
    for key, text in english.items():
        assert set(re.findall(r"\{(\w+)\}", text)) == set(re.findall(r"\{(\w+)\}", french[key]))
        assert not re.search(_TYPOGRAPHIC, french[key]), key
        for word in ("archive", "vault", "manifest", "index"):
            assert word not in re.sub(r"\{\w+\}", "", f"{text} {french[key]}").lower(), key
    captions = ("open", "start", "use")
    assert [english[key] for key in captions] == [
        "Get my notes back from a copy",
        "Put my notes back",
        "Use these notes",
    ]
    assert [french[key] for key in captions] == [
        "Retrouver mes notes depuis une copie",
        "Remettre mes notes en place",
        "Utiliser ces notes",
    ]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_home_asks_only_when_there_is_no_note_to_show(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
const draw = (change) => {
  const state = copy(STATE);
  Object.assign(state.readiness, { vault_ready: true, vault_mode: "single",
    folder_missing: null, note_files: true });
  change(state);
  APP_STATE = state;
  renderHome(state);
  return shown("home-restore");
};
out.used = draw(() => {});
out.unknown = draw((s) => { s.readiness.note_files = null; });
out.empty = draw((s) => { s.readiness.note_files = false; });
out.unset = draw((s) => { s.readiness.vault_ready = false;
  s.readiness.vault_mode = "unconfigured"; s.readiness.note_files = null; });
out.gone = draw((s) => { s.readiness.folder_missing = { path: "/gone" };
  s.readiness.note_files = null; });
out.damaged = draw((s) => { s.profile_snapshot.valid = false; });
out.locked = draw((s) => { s.readiness.note_files = false; s.read_only = true; });
draw((s) => { s.readiness.note_files = false; });
let focused = 0;
byId("restore-title").focus = () => { focused += 1; };
await click("home-cta-restore");
out.opened = [shown("restore-view"), focused];
""",
    )

    assert (out["used"], out["unknown"], out["locked"]) == (False, False, False)
    assert (out["empty"], out["unset"], out["gone"], out["damaged"]) == (True,) * 4
    assert out["opened"] == [True, 1]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_copy_is_already_chosen_and_nothing_is_written_before_the_press(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
looks = [listed([row(), older({ missing: 3, incomplete: true, own_notes: false })])];
await open();
out.screen = screen();
out.rows = rows();
out.target = byId("inp-restore-target").value;
out.start = start();
out.sent = [sent("/api/restore/start").length, sent("/api/topology").length];
out.hint = said("restore-path-hint");
windows = true;
renderRestore();
out.hintWindows = said("restore-path-hint");
await click("btn-restore-close");
out.closed = [shown("btn-restore-open"), shown("restore-view")];
""",
    )
    words = _words(language)

    assert out["screen"]["title"] == words["choose_title"]
    assert out["screen"]["now"] == _fill(words["found_chosen_other"], count=2)
    assert [(item["checked"], item["disabled"]) for item in out["rows"]] == [
        (True, False),
        (False, False),
    ]
    assert "BACKUP (H:)" in out["rows"][0]["text"]
    assert "/disk/Datacron Backups" in out["rows"][1]["text"]
    assert out["rows"][1]["text"].startswith(words["row_backup"].split("{")[0])
    assert _fill(words["row_missing_other"], count=3) in out["rows"][1]["text"]
    assert words["row_memory_only"] in out["rows"][1]["text"]
    assert out["target"] == "/home/a/Datacron"
    assert out["start"] == {"shown": True, "enabled": True}
    assert out["sent"] == [0, 0]
    assert out["hint"] == words["path_hint"]
    assert out["hintWindows"] == words["path_hint_windows"]
    assert out["closed"] == [True, False]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_row_that_cannot_be_chosen_stays_with_its_reason(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
const bad = (state, more) => row(Object.assign({ state: state, path: "/x/" + state,
  folder: "/x" }, more || {}));
looks = [listed([bad("newer"), bad("newer", { path: "/x/n2",
  installer: "/x/Datacron-Setup.exe" }), bad("damaged"),
  bad("damaged", { path: "/x/u", unreadable: true, explorer_opens: false }),
  bad("plain", { kind: "plain", name: "Datacron-files.zip" }), bad("online"),
  bad("foreign", { kind: "other", created: null })], { chosen: null })];
await open();
out.screen = screen();
out.rows = rows();
out.start = start();
""",
    )
    words = _words(language)
    nav = companion_i18n_bundle(language)["nav"]
    texts = [item["text"] for item in out["rows"]]

    assert all(item["disabled"] and not item["checked"] for item in out["rows"])
    assert out["screen"]["now"] == words["none_usable"]
    assert out["start"]["enabled"] is False
    assert words["row_newer"].split("{")[0] in texts[0]
    assert "/x/Datacron-Setup.exe" in texts[1]
    assert words["row_damaged"] in texts[2]
    assert words["row_other_program"] not in texts[2]
    assert words["row_unreadable"] in texts[3]
    assert words["row_other_program"] in texts[3]
    plain = _fill(words["row_plain_way"], page=nav["vaults"], settings=nav["settings"])
    assert plain in texts[4]
    assert words["row_online"] in texts[5]
    assert words["row_foreign"] in texts[6]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_no_copy_a_slow_disk_and_no_folder_say_what_to_do(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
windows = true;
looks = [listed([], { target: "" })];
await open();
out.none = screen();
out.target = [byId("inp-restore-target").value, said("restore-target-hint")];
out.again = shown("btn-restore-again");
looks = [listed([], { looking: true })];
await click("btn-restore-again");
out.slow = screen();
looks = [listed([row()], { looking: true, target: "" })];
await click("btn-restore-again");
out.listed = said("restore-slow");
out.start = start();
await click("btn-restore-start");
out.pressed = [screen().error, sent("/api/restore/start").length];
await type("inp-restore-target", "/home/a/New");
out.typed = [start(), screen().error];
""",
    )
    words = _words(language)

    assert out["none"]["now"] == words["none"]
    assert out["none"]["facts"] == words["none_locked"]
    assert out["target"] == ["", words["target_none"]]
    assert out["again"] is True
    assert out["slow"]["now"] == words["slow"]
    assert out["slow"]["facts"] == ""
    assert out["listed"] == words["slow"]
    assert out["start"]["enabled"] is True
    assert out["pressed"] == [words["target_empty"], 0]
    assert out["typed"] == [{"shown": True, "enabled": True}, ""]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_typed_path_is_looked_at_and_a_folder_waits_for_a_choice(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
await open();
looks = [listed([row()], { chosen: null, also: { path: "/nowhere", kind: "missing" } })];
await type("inp-restore-path", "/nowhere");
await click("btn-restore-start");
out.missing = screen();
await click("btn-restore-start");
out.none = sent("/api/restore/start").length;
looks = [listed([row(), older()], { also: { path: "/disk", kind: "folder" } })];
byId("inp-restore-path").value = "/disk";
await click("btn-restore-start");
out.folder = sent("/api/restore/start").length;
looks = [listed([row(), older()], { chosen: "/disk/Datacron Backups/d.zip",
  also: { path: "/disk/Datacron Backups/d.zip", kind: "file" } })];
byId("inp-restore-path").value = "/disk/Datacron Backups/d.zip";
await click("btn-restore-start");
out.read = sent("/api/restore/start").length;
progress = [job()];
await click("btn-restore-start");
out.file = sent("/api/restore/start");
out.asked = sent("/api/restore/look").map((body) => body.also || "");
progress = [done()];
await settle();
""",
    )
    words = _words(language)

    assert out["missing"]["error"] == _fill(words["also_missing"], path="/nowhere")
    assert (out["none"], out["folder"], out["read"]) == (0, 0, 0)
    assert out["file"] == [
        {"archive": "/disk/Datacron Backups/d.zip", "target": "/home/a/Datacron"}
    ]
    assert out["asked"] == ["", "/nowhere", "/disk", "/disk/Datacron Backups/d.zip"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_running_restore_shows_its_step_and_its_files_and_can_be_cancelled(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
windows = true;
const running = () => ({ now: said("restore-now"), amount: said("restore-amount"),
  facts: said("restore-facts"), title: said("restore-title"),
  bar: [byId("restore-bar").getAttribute("aria-valuenow"),
    byId("restore-bar").getAttribute("aria-valuemax"), shown("restore-bar")],
  buttons: ["start", "use", "stop", "close", "again"]
    .map((name) => shown("btn-restore-" + name)) });
progress = [job()];
await restore();
out.preparing = running();
progress = [job({ step: "checking", done: 10, total: 80 })];
await settle();
out.checking = running();
progress = [job({ step: "writing", done: 50, total: 80 })];
await settle();
out.writing = running();
progress = [job({ step: "writing", done: 50, total: 80, stopping: true })];
await click("btn-restore-stop");
out.stopping = [said("btn-restore-stop"), byId("btn-restore-stop").disabled];
progress = [job({ status: "stopped", can_stop: false, left: "/home/a/Datacron" })];
await settle();
out.stopped = screen();
out.form = [shown("restore-form"), start().enabled];
out.status = said("status-message");
""",
    )
    words = _words(language)

    assert out["preparing"]["now"] == words["step_preparing"]
    assert out["preparing"]["title"] == words["running_title"]
    assert out["preparing"]["amount"] == ""
    assert out["preparing"]["bar"] == [None, None, True]
    assert out["preparing"]["facts"].split("\n") == [
        words["keep_open"],
        words["page_closed_windows"],
    ]
    assert out["preparing"]["buttons"] == [False, False, True, False, False]
    assert out["checking"]["now"] == words["step_checking"]
    assert out["checking"]["amount"] == _fill(words["amount"], done=10, total=40)
    assert out["writing"]["amount"] == _fill(words["amount"], done=10, total=40)
    assert out["writing"]["bar"] == ["50", "80", True]
    assert out["stopping"] == [words["cancelling"], True]
    assert out["stopped"]["now"] == words["stopped"]
    assert out["stopped"]["facts"].split("\n") == [
        words["nothing_changed"],
        _fill(words["left"], folder="/home/a/Datacron"),
    ]
    assert out["form"] == [True, True]
    assert out["status"] == words["stopped"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_restore_is_found_again_and_a_silent_panel_promises_nothing(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
STATE.restore = { job: job({ step: "writing", done: 3, total: 4 }) };
progress = [job({ step: "writing", done: 3, total: 4 })];
await click("btn-global-refresh");
out.found = [shown("restore-view"), said("restore-now")];
const before = sent("/api/restore/progress").length;
routes["/api/restore/progress"] = () => { throw new Error("gone"); };
await new Promise((resolve) => setTimeout(resolve, 200));
out.asked = sent("/api/restore/progress").length - before;
out.lost = screen();
out.buttons = [shown("restore-bar"), shown("btn-restore-stop"), shown("btn-restore-again")];
""",
    )
    words = _words(language)

    assert out["found"] == [True, words["step_writing"]]
    assert out["lost"]["now"] == words["lost"]
    assert out["lost"]["facts"] == ""
    assert out["buttons"] == [False, False, True]
    assert out["asked"] == _LOST_AFTER


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_end_screen_says_what_is_back_then_what_applies(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [job()];
await restore();
progress = [done({ memory: "/home/a/Datacron/memory",
  missing: { count: 3, names: ["a.md"] }, renamed: { count: 1, names: ["b.md"] },
  too_long: 2, aside: "/stick/Datacron 1/Datacron-files.zip" })];
await settle();
out.screen = screen();
out.status = said("status-message");
out.buttons = ["start", "use", "other", "close"].map((n) => shown("btn-restore-" + n));
out.saved = sent("/api/topology").length;
""",
    )
    words = _words(language)
    more = companion_i18n_bundle(language)["emergency"]["missing_more_other"]
    done = _fill(words["done_other"], count=40, folder="/home/a/Datacron")

    assert out["screen"]["title"] == words["end_title"]
    assert out["screen"]["now"] == done
    assert out["status"] == done
    assert out["screen"]["facts"].split("\n") == [
        words["two_folders"],
        _fill(words["missing_other"], count=3, names="a.md. " + _fill(more, count=2)),
        _fill(words["renamed_one"], count=1, names="b.md"),
        _fill(words["too_long_other"], count=2),
        _fill(words["aside"], file="/stick/Datacron 1/Datacron-files.zip"),
        _fill(words["use_hint"], button=words["use"]),
    ]
    assert out["buttons"] == [False, True, False, True]
    assert out["saved"] == 0


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_restore_never_used_shows_the_same_screen_with_its_date(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
looks = [listed([row()], { waiting: { folder: "/home/a/Datacron",
  vault: "/home/a/Datacron/notes", memory: null },
  waiting_date: "2026-12-20T10:00:00+01:00" })];
await open();
out.screen = screen();
out.date = formatWhen("2026-12-20T10:00:00+01:00");
out.buttons = [shown("btn-restore-use"), shown("btn-restore-start"),
  shown("btn-restore-other"), shown("restore-form")];
await click("btn-restore-other");
out.other = [screen().title, start(), shown("btn-restore-use")];
""",
    )
    words = _words(language)

    assert out["screen"]["title"] == words["end_title"]
    assert out["screen"]["now"] == _fill(
        words["waiting"], folder="/home/a/Datacron", date=out["date"]
    )
    assert out["screen"]["facts"] == _fill(words["use_hint"], button=words["use"])
    assert out["buttons"] == [True, False, True, False]
    assert out["other"] == [words["choose_title"], {"shown": True, "enabled": True}, False]


# The save of the folders: what the panel answers, and the update that follows it.
_SAVE = r"""
STATE.profile_snapshot.profile.memory_vault_path = "/old/memory";
await click("btn-global-refresh");
routes["/api/topology"] = (body) => {
  const state = copy(STATE);
  Object.assign(state.profile_snapshot.profile, body.profile);
  Object.assign(state.readiness, { vault_ready: true, folder_missing: null });
  return [200, state];
};
routes["/api/sync"] = () => {
  STATE.readiness.index_stats = { note_count: 12, chunk_count: 12, generation: 2 };
  STATE.readiness.vault_ready = true;
  STATE.mcp_targets = [];
  return [200, { status: "success", stats: {} }];
};
"""


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_use_these_notes_saves_both_fields_then_updates_and_says_what_is_next(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        _SAVE
        + """
progress = [done()];
await restore();
await settle();
byId("inp-vault").value = "typed";
await click("btn-restore-use");
await settle();
out.body = sent("/api/topology")[0];
out.updated = sent("/api/sync").length;
out.closed = sent("/api/restore/close").length;
out.screen = screen();
out.buttons = [shown("btn-restore-use"), shown("btn-restore-mcp"), shown("btn-restore-close")];
""",
    )
    words = _words(language)
    nav = companion_i18n_bundle(language)["nav"]

    assert out["body"]["profile"]["vault_path"] == "/home/a/Datacron/notes"
    assert out["body"]["profile"]["memory_vault_path"] == ""
    assert out["body"]["accept_settings"] == ["/home/a/Datacron/notes"]
    assert "reset_profile" not in out["body"]
    assert (out["updated"], out["closed"]) == (1, 1)
    assert out["screen"]["title"] == words["used_title"]
    assert out["screen"]["now"] == _fill(words["searchable_other"], count=12)
    assert out["screen"]["facts"] == _fill(words["connect"], page=nav["mcp"])
    assert out["buttons"] == [False, True, True]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_damaged_profile_is_replaced_only_after_the_yes(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        _SAVE
        + """
STATE.profile_snapshot.valid = false;
await click("btn-global-refresh");
progress = [done({ memory: "/home/a/Datacron/memory" })];
await restore();
await settle();
window.answer = false;
await click("btn-restore-use");
out.refused = [sent("/api/topology").length, shown("btn-restore-use")];
window.answer = true;
await click("btn-restore-use");
await settle();
out.body = sent("/api/topology")[0];
""",
    )

    assert out["refused"] == [0, True]
    assert out["body"]["reset_profile"] is True
    assert out["body"]["profile"]["memory_vault_path"] == "/home/a/Datacron/memory"
    assert out["body"]["accept_settings"] == [
        "/home/a/Datacron/notes",
        "/home/a/Datacron/memory",
    ]


# One case per reason: its parameters, the sentence, then what else is said.
_FAILURES: tuple[tuple[str, str, dict[str, Any], str, tuple[str, ...]], ...] = (
    ("gone", "gone", {"path": "/c.zip"}, "fail_gone", ()),
    ("online", "online", {"path": "/c.zip"}, "fail_online", ()),
    ("foreign", "foreign", {"path": "/c.zip"}, "fail_foreign", ()),
    ("target", "target", {"path": "/t"}, "fail_target", ()),
    ("policy", "target", {"path": "/t", "allowed": ["/a", "/b"]}, "fail_target", ("allowed",)),
    (
        "filled",
        "room",
        {"folder": "/t", "needed": 9, "free": 99, "filled": True},
        "fail_filled",
        (),
    ),
    (
        "newer",
        "newer",
        {
            "path": "/c.zip",
            "date": "",
            "version": "9.1",
            "current": "9.0",
            "installer": None,
            "url": "https://example.invalid/r",
        },
        "fail_newer",
        (),
    ),
    (
        "installer",
        "newer",
        {
            "path": "/c.zip",
            "date": "",
            "version": "9.1",
            "current": "9.0",
            "installer": "/s/Datacron-Setup.exe",
            "url": "u",
        },
        "fail_newer_installer",
        (),
    ),
    (
        "damaged",
        "damaged",
        {"path": "/c.zip", "file": "docs/x.md", "explorer_opens": True, "unreadable": False},
        "fail_damaged",
        ("damaged_file", "damaged_open"),
    ),
    (
        "long",
        "damaged",
        {"path": "/c.zip", "file": "", "explorer_opens": False, "unreadable": False},
        "fail_damaged",
        ("damaged_program",),
    ),
    (
        "unreadable",
        "damaged",
        {"path": "/c.zip", "file": "", "explorer_opens": True, "unreadable": True},
        "fail_unreadable",
        (),
    ),
    (
        "plain",
        "plain",
        {"path": "/p.zip", "target": "/t", "folders": ["/t/a", "/t/b"]},
        "fail_plain",
        ("plain_settings",),
    ),
    ("other", "other", {"detail": "Boom."}, "fail_other", ()),
)


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize(
    ("name", "reason", "params", "sentence", "extras"),
    _FAILURES,
    ids=[case[0] for case in _FAILURES],
)
def test_each_failure_says_what_to_do_then_that_nothing_changed(
    tmp_path: Path,
    language: str,
    name: str,
    reason: str,
    params: dict[str, Any],
    sentence: str,
    extras: tuple[str, ...],
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
started = failed({json.dumps(reason)}, {json.dumps(params)});
await restore();
await settle();
out.screen = screen();
out.detail = [shown("restore-detail"), said("restore-detail-text")];
out.status = said("status-error");
out.rows = rows().length;
out.start = start();
""",
    )
    words = _words(language)
    nav = companion_i18n_bundle(language)["nav"]
    values = {
        **params,
        "folders": ", ".join(params.get("folders", [])),
        "paths": ", ".join(params.get("allowed", [])),
    }
    pages = {"fail_plain": nav["vaults"], "plain_settings": nav["settings"]}

    expected = _fill(words[sentence], page=pages.get(sentence, ""), **values)
    assert out["screen"]["title"] == words["failed_title"], name
    assert out["screen"]["now"] == expected
    assert out["status"].endswith(expected)
    assert out["screen"]["facts"].split("\n") == [
        *(_fill(words[key], page=pages.get(key, ""), **values) for key in extras),
        words["nothing_changed"],
    ]
    assert out["detail"] == ([True, "Boom."] if reason == "other" else [False, ""])
    # Another copy is chosen without starting over.
    assert out["rows"] == 1
    assert out["start"] == {"shown": True, "enabled": True}


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_too_little_room_gives_the_figures(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
started = failed("room", { folder: "/t", needed: 3 * 1024 ** 2, free: 1024 ** 2,
  filled: false });
await restore();
await settle();
out.now = screen().now;
out.sizes = [archiveSize(3 * 1024 ** 2), archiveSize(1024 ** 2)];
""",
    )
    needed, free = out["sizes"]

    assert out["now"] == _fill(_words(language)["fail_room"], folder="/t", needed=needed, free=free)


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_another_running_job_is_named_and_shown(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
routes["/api/restore/start"] = () => [409, { code: "job_running", error: "Running." }];
progress = [{ status: "none" }];
const copying = { kind: "copy", status: "running", step: "preparing", done: 0, total: 0,
  files: 0, stalled_seconds: 0, can_stop: true, stopping: false, disk: "E:/",
  disk_label: "E", folder: "Datacron 1" };
routes["/api/emergency/progress"] = () => [200, copying];
await restore();
out.copy = [screen().error, shown("emergency-view")];
routes["/api/emergency/progress"] = () => [200, Object.assign(copying,
  { status: "stopped", left: "nothing" })];
progress = [job()];
await click("btn-restore-start");
out.restore = screen().title;
progress = [done()];
await settle();
""",
    )
    words = _words(language)
    card = companion_i18n_bundle(language)["emergency"]["title"]

    assert out["copy"] == ["Running. " + _fill(words["busy_copy"], card=card), True]
    assert out["restore"] == words["running_title"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_emergency_card_says_that_a_restore_runs_and_follows_no_copy(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
routes["/api/emergency/disks"] = () => [200, { blocked: "", message: "", folders: [],
  not_copied: [], disks: [{ id: "E:/", label: "E", free: 9, removable: true, refused: "" }],
  chosen: "E:/", looking: false, job: null }];
routes["/api/emergency/measure"] = () => [200, { measured: false, disks: [] }];
routes["/api/emergency/start"] = () => [409,
  { code: "restore_running", error: "Being put back." }];
await click("btn-emergency-open");
await click("btn-emergency-start");
out.error = said("emergency-error");
out.asked = sent("/api/emergency/progress").length;
""",
    )

    assert out == {"error": "Being put back.", "asked": 0}


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_read_only_mode_says_why_nothing_can_be_put_back(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
STATE.read_only = true;
STATE.read_only_source = "settings";
await click("btn-global-refresh");
out.card = [shown("btn-restore-open"), shown("restore-read-only"), shown("why-restore"),
  said("why-restore"), shown("restore-view"), shown("home-restore")];
""",
    )
    way = companion_i18n_bundle(language)["app"]["read_only_way_settings"]

    assert out["card"] == [False, True, True, way, False, False]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_backup_card_names_the_way_to_get_the_notes_back(tmp_path: Path, language: str) -> None:
    out = _page(tmp_path, language, 'out.way = said("backup-restore-way");\n')
    bundle = companion_i18n_bundle(language)

    assert out["way"] == _fill(bundle["home"]["backup_cli_only"], button=bundle["restore"]["open"])


# A folder that a drive uploads

_ONLINE = 'failed("target", { path: "/x/Dropbox/n", online: "/x/Dropbox" })'


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_refused_drive_folder_gives_way_to_the_proposed_one(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
await open();
await type("inp-restore-target", "/x/Dropbox/n");
progress = [{_ONLINE}];
await click("btn-restore-start");
await settle();
out.screen = screen();
out.field = byId("inp-restore-target").value;
started = job();
progress = [done()];
await click("btn-restore-start");
await settle();
out.sent = sent("/api/restore/start").map((body) => body.target);
""",
    )
    words = _words(language)

    assert out["screen"]["now"] == _fill(words["fail_target_online"], online="/x/Dropbox")
    assert out["screen"]["facts"] == words["nothing_changed"]
    assert out["field"] == "/home/a/Datacron"
    assert out["sent"] == ["/x/Dropbox/n", "/home/a/Datacron"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_with_no_proposal_a_refused_drive_folder_leaves_an_empty_field(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
looks = [listed([row()], {{ target: "" }})];
await open();
await type("inp-restore-target", "/x/Dropbox/n");
started = {_ONLINE};
await click("btn-restore-start");
await settle();
out.field = byId("inp-restore-target").value;
out.hint = said("restore-target-hint");
""",
    )

    assert out["field"] == ""
    assert out["hint"] == _words(language)["target_none"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_folder_refused_for_another_reason_stays_to_be_corrected(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
await open();
await type("inp-restore-target", "/x/typed");
started = failed("target", { path: "/x/typed" });
await click("btn-restore-start");
await settle();
out.field = byId("inp-restore-target").value;
started = failed("target", { path: "/x/typed", online: "/x", confined: true });
await click("btn-restore-start");
await settle();
out.now = screen().now;
""",
    )

    assert out["field"] == "/x/typed"
    assert out["now"] == _words(language)["confined"]
