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
"""The page side of the locked copy: each screen of its card, and the life of the words."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from datacron.backup.locked_copy import NOTE_NAME
from datacron.companion import ui_locked
from datacron.companion.api import _COMPANION_I18N_SECTIONS, companion_i18n_bundle
from datacron.companion.ui import render_companion_html

from .test_audit_20261221_companion import _run_page, needs_node

_LANGUAGES = ("en", "fr")
_LOCALES = Path(__file__).resolve().parents[2] / "src" / "datacron" / "i18n" / "locales"
_WORDS = ("qalpha", "qbravo", "qcedar", "qdelta", "qember", "qfable", "qgrove", "qharbor")
_SPOKEN = " ".join(_WORDS)

# The answers of section 6 of the contract, and helpers.
_SETUP = r"""
LOCKED_POLL_MS = 1;
LOCKED_CHECK_MS = 1;
EMERGENCY_POLL_MS = 1;
RESTORE_POLL_MS = 1;
BACKUP_POLL_MS = 1;
let windows = false;
onWindows = () => windows;
const WORDS = ["qalpha", "qbravo", "qcedar", "qdelta", "qember", "qfable", "qgrove", "qharbor"];
const SPOKEN = WORDS.join(" ");
const place = (path, kind, label) => ({ path: path, kind: kind, label: label });
const ONE = place("C:/OneDrive/Datacron Locked Copies", "onedrive_personal", "OneDrive");
const DOWNLOADS = place("C:/Users/a/Downloads", "computer", "This computer, Downloads");
const looked = (more) => Object.assign({ blocked: "", message: "", detail: "",
  places: [ONE, DOWNLOADS], refused: null, example: "E:/Copies", looking: false,
  job: null }, more || {});
const folderSays = (more) => Object.assign({ folder: ONE.path, state: "ready", code: "",
  message: "", online: "no", fat32: false, readable: [] }, more || {});
const room = (short) => ({ needed: 4096, free: short ? 1024 : 10 ** 9, short: short });
const job = (more) => Object.assign({ kind: "locked", status: "running", step: "preparing",
  done: 0, total: 0, files: 0, seconds_left: null, stalled_seconds: 0, can_stop: true,
  stopping: false, folder: ONE.path, online: "no" }, more || {});
const done = (more) => job(Object.assign({ status: "done", step: "finishing",
  can_stop: false, name: "Datacron-locked-copy.zip", date: new Date().toISOString(),
  sheet: 4827, size: 2048,
  copied_files: 40, missing: [], missing_total: 0, checked: true, in_use: false,
  text: true, outside: [], current: true }, more || {}));
const failed = (reason, more) => job(Object.assign({ status: "failed", can_stop: false,
  reason: reason, message: "The copy was refused.", detail: "", needed: 0, free: 0,
  where: "", left: "nothing" }, more || {}));
let look = looked();
let folder = (body) => folderSays({ folder: body.folder });
let measure = { measured: true, files: 40, bytes: 2048, computer: room(false), place: null };
let drawn = { words: WORDS, sheet: 4827 };
let check = { ok: true, sheet: 4827 };
let started = [200, job()];
let progress = [done()];
routes["/api/locked/look"] = () => [200, look];
routes["/api/locked/folder"] = (body) => [200, folder(body)];
routes["/api/locked/measure"] = () => [200, measure];
routes["/api/locked/words"] = () => [200, drawn];
routes["/api/locked/check"] = () => [200, check];
routes["/api/locked/start"] = () => started;
routes["/api/locked/progress"] = () => [200,
  progress.length > 1 ? progress.shift() : progress[0]];
routes["/api/locked/cancel"] = () => [200, job({ stopping: true })];
routes["/api/locked/close"] = () => [200, { status: "none" }];
const said = (id) => byId(id).textContent;
const shown = (id) => !byId(id).hidden;
const sent = (path) => calls.filter((c) => c[0] === path).map((c) => c[1]);
const focused = [];
["locked-title", "locked-now", "locked-facts", "inp-locked-words", "btn-locked-open"]
  .forEach((id) => { byId(id).focus = () => focused.push(id); });
const fire = async (id, type, event) => {
  (byId(id).listeners[type] || []).forEach((fn) => fn(event));
  await settle();
};
const type = async (id, value) => {
  byId(id).value = value;
  await fire(id, "input");
};
const enter = async (id) => fire(id, "keydown", { key: "Enter", preventDefault() {} });
const radios = () => byId("locked-place-rows").children.map((label) => ({
  text: label.children[1].textContent, checked: label.children[0].checked }));
const pick = async (index) => {
  byId("locked-place-rows").children[index].children[0].listeners.change
    .forEach((fn) => fn());
  await settle();
};
const screen = () => ({ title: said("locked-title"), now: said("locked-now"),
  facts: said("locked-facts"), what: said("locked-type-what"),
  error: said("locked-error") });
const open = async () => { await click("btn-locked-open"); };
const toWords = async () => { await open(); await click("btn-locked-next"); };
const make = async () => {
  await toWords();
  await type("inp-locked-words", SPOKEN);
  await click("btn-locked-make");
};
const finish = async (end) => { progress = [end]; await make(); await settle(); };
// Everything the page holds, the variables of the three cards included.
const holds = (word) => {
  const seen = [JSON.stringify([LOCKED, RESTORE, EMERGENCY, APP_STATE])];
  const walk = (el) => {
    seen.push(el.own || "", el.value || "", JSON.stringify(el.attrs || {}));
    (el.children || []).forEach(walk);
  };
  Object.values(elements).forEach(walk);
  walk(document.body);
  return seen.join("\n").includes(word);
};
"""


def _words(language: str) -> dict[str, str]:
    return companion_i18n_bundle(language)["locked"]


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


def _html() -> str:
    return render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")


def test_the_card_sits_between_the_emergency_copy_and_the_restore() -> None:
    html = _html()
    card = html[html.index('id="locked-card"') : html.index('id="restore-card"')]

    assert html.index('id="emergency-card"') < html.index('id="locked-card"')
    assert 'aria-controls="locked-view" data-i18n="locked.open"' in card
    assert 'id="locked-now" class="verdict" role="status" tabindex="-1"' in card
    assert 'id="locked-error" class="field-error" role="alert"' in card
    buttons = re.findall(r"<button[^>]*>", card)
    assert buttons
    assert all('data-always="1"' in button for button in buttons)
    css = html[html.index("#locked-card {") : html.index("@media print")]
    assert not re.search(r"[^-]width: \d+px", css)


@pytest.mark.parametrize("field", ["inp-locked-words", "inp-restore-words"])
def test_the_words_are_typed_in_a_visible_field_the_browser_leaves_alone(field: str) -> None:
    tag = re.search(rf'<input[^>]*id="{field}"[^>]*>', _html())

    assert tag is not None
    for attribute in (
        'type="text"',
        'spellcheck="false"',
        'autocomplete="off"',
        'autocorrect="off"',
        'autocapitalize="off"',
        'writingsuggestions="false"',
    ):
        assert attribute in tag.group(0)


def test_only_the_sheet_is_printed_and_only_while_there_is_one() -> None:
    html = _html()
    css = html[html.index("@media print") : html.index("</style>")]

    assert "body[data-sheet] > :not(#locked-sheet) { display: none !important; }" in css
    assert "body[data-sheet] #locked-sheet { display: block" in css
    assert "#locked-sheet { display: none; }" in html
    assert html.index('<div id="locked-sheet">') > html.index('id="status-message"')


def test_the_script_keeps_nothing_in_the_storage_of_the_browser() -> None:
    assert "localStorage" not in ui_locked.LOCKED_JS
    assert "sessionStorage" not in ui_locked.LOCKED_JS


def test_every_key_of_the_card_exists_in_both_languages_in_the_same_order() -> None:
    listed = dict(_COMPANION_I18N_SECTIONS)["locked"]
    english, french = (
        json.loads((_LOCALES / f"{language}.json").read_text("utf-8"))["companion"]["locked"]
        for language in _LANGUAGES
    )
    assert list(listed) == list(english) == list(french)
    source = ui_locked.LOCKED_JS + ui_locked.LOCKED_CARD_HTML
    used = set(
        re.findall(
            r'"((?:locked|emergency|restore|backups)\.[a-z0-9_]+)"',
            source,
        )
    )
    plurals = {"locked.last", "locked.words_missing", "locked.words_extra", "locked.refused"}
    plurals |= {"locked.done_where", "locked.missing_more", "emergency.missing"}
    prefixes = {"locked.online_", "locked.readable_", "restore.unlock_"}
    prefixes |= {"locked.sheet_", "locked_other.sheet_"}
    for language in _LANGUAGES:
        bundle = companion_i18n_bundle(language)
        for dotted in sorted(used - prefixes):
            section, key = dotted.split(".", 1)
            names = [f"{key}_one", f"{key}_other"] if dotted in plurals else [key]
            assert all(name in bundle[section] for name in names), dotted


def test_the_sheet_prints_every_text_made_for_it() -> None:
    block = re.search(r"const LOCKED_SHEET_KEYS = \[(.*?)\];", ui_locked.LOCKED_JS, re.S)
    assert block is not None
    printed = re.findall(r'"(\w+)"', block.group(1))
    screen_only = {"sheet_good", "sheet_other_than_last", "sheet_other_than_new"}

    assert printed == [
        key for key in _words("en") if key.startswith("sheet_") and key not in screen_only
    ]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_labels_quoted_on_the_sheet_are_those_of_the_panel(language: str) -> None:
    bundle = companion_i18n_bundle(language)
    sheet = bundle["locked"]["sheet_with"]

    for label in (
        bundle["nav"]["home"],
        bundle["restore"]["open"],
        bundle["restore"]["unlock"],
        bundle["restore"]["start"],
        bundle["restore"]["use"],
    ):
        assert f'"{label}"' in sheet
    html = render_companion_html("t", i18n=bundle, nonce="n")
    button = re.search(r'id="btn-restore-unlock"[^>]*>([^<]*)<', html)
    assert button is not None
    assert button.group(1) == bundle["restore"]["unlock"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_closed_card_says_when_the_last_copy_was_made(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
out.never = shown("locked-last");
const ago = (days) => new Date(Date.now() - days * DAY_MS).toISOString();
for (const [name, days] of [["today", 0], ["one", 1], ["many", 12]]) {
  APP_STATE.locked = { job: null, last: { date: ago(days), folder: "E:/", sheet: 1234 } };
  renderLocked();
  out[name] = said("locked-last");
}
""",
    )

    words = _words(language)
    assert out["never"] is False
    assert out["today"] == _fill(words["last_today"], sheet=1234)
    assert out["one"] == _fill(words["last_one"], count=1, sheet=1234)
    assert out["many"] == _fill(words["last_other"], count=12, sheet=1234)


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_places_are_radios_with_the_first_checked_and_judged(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
folder = (body) => folderSays({ folder: body.folder, state: "missing", online: "yes",
  fat32: true, readable: [{ path: "C:/OneDrive/Notes", what: "notes" },
    { path: "C:/OneDrive/Backups", what: "backups" }] });
look = looked({ refused: { count: 2, roots: "D:/Allowed" } });
await open();
out.radios = radios();
out.screen = screen();
out.typed = shown("locked-folder-box");
out.folders = sent("/api/locked/folder");
out.focused = focused.slice();
""",
    )

    words = _words(language)
    emergency = companion_i18n_bundle(language)["emergency"]
    assert [row["checked"] for row in out["radios"]] == [True, False, False]
    assert out["radios"][2]["text"] == words["other_folder"]
    assert out["screen"]["title"] == words["place_title"]
    assert out["folders"] == [{"folder": "C:/OneDrive/Datacron Locked Copies"}]
    assert out["typed"] is False
    assert out["focused"] == ["locked-title"]
    facts = out["screen"]["facts"]
    for text in (
        _fill(words["refused_other"], count=2, roots="D:/Allowed"),
        words["folder_new"],
        emergency["may_fat32"],
        _fill(words["readable_notes"], path="C:/OneDrive/Notes"),
        _fill(words["readable_backups"], path="C:/OneDrive/Backups"),
    ):
        assert text in facts
    assert words["online_yes"].split("{")[0] in facts


@needs_node
def test_room_is_only_spoken_of_when_it_is_short(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await open();
out.enough = said("locked-facts");
measure = { measured: true, files: 1, bytes: 9, computer: room(true), place: room(true) };
await pick(1);
out.short = said("locked-facts");
""",
    )

    words = _words("en")
    assert out["enough"] == ""
    assert words["need_computer"].split(":")[0] in out["short"]
    assert words["need_place"].split(":")[0] in out["short"]


@needs_node
def test_a_typed_folder_is_judged_and_read_before_going_on(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await open();
await pick(2);
out.box = shown("locked-folder-box");
out.example = said("locked-folder-hint");
folder = (body) => folderSays({ folder: "E:/Copies", online: "maybe" });
await type("inp-locked-folder", "E:/Copies");
await enter("inp-locked-folder");
out.stayed = screen();
out.focused = focused.slice(-1);
await enter("inp-locked-folder");
out.gone = screen().title;
""",
    )

    words = _words("en")
    assert out["box"] is True
    assert out["example"] == _fill(words["path_example"], example="E:/Copies")
    assert out["stayed"]["title"] == words["place_title"]
    assert out["focused"] == ["locked-facts"]
    assert words["online_maybe"].split("{")[0] in out["stayed"]["facts"]
    assert out["gone"] == words["type_title"]


@needs_node
def test_a_refused_folder_says_why_and_does_not_go_on(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
folder = (body) => folderSays({ state: "refused", code: "inside_vault",
  message: "Inside your notes." });
await toWords();
out.screen = screen();
""",
    )

    assert out["screen"]["title"] == _words("en")["place_title"]
    assert out["screen"]["error"] == "Inside your notes."


@needs_node
def test_a_blocked_card_offers_to_choose_the_folders(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
look = looked({ blocked: "no_vault", message: "Choose your folders first.", places: [] });
await open();
out.screen = screen();
out.folders = shown("btn-locked-folders");
out.next = shown("btn-locked-next");
""",
    )

    assert out["screen"]["now"] == "Choose your folders first."
    assert out["folders"] is True
    assert out["next"] is False


@needs_node
def test_read_only_mode_offers_nothing(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
APP_STATE.read_only = true;
renderLocked();
out.open = shown("btn-locked-open");
out.why = shown("locked-read-only");
""",
    )

    assert out == {"open": False, "why": True}


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_first_time_new_words_come_first(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
await toWords();
out.screen = screen();
out.first = shown("btn-locked-new-first");
out.second = shown("btn-locked-new");
out.main = byId("btn-locked-make").className;
APP_STATE.locked = { job: null,
  last: { date: new Date().toISOString(), folder: "E:/", sheet: 1234 } };
renderLocked();
out.later = [shown("btn-locked-new-first"), shown("btn-locked-new"),
  byId("btn-locked-make").className, said("locked-facts"), said("locked-type-what")];
await type("inp-locked-words", SPOKEN);
await settle();
out.good = said("locked-now");
""",
    )

    words = _words(language)
    assert out["screen"]["title"] == words["type_title"]
    assert (out["screen"]["what"], out["screen"]["facts"]) == (words["type_first"], "")
    assert (out["first"], out["second"], out["main"]) == (True, False, "btn")
    assert out["later"] == [
        False,
        True,
        "btn btn-primary",
        "",
        _fill(words["type_last"], sheet=1234),
    ]
    assert out["good"] == " ".join(
        [
            _fill(words["sheet_good"], sheet=4827),
            _fill(words["sheet_other_than_last"], sheet=1234),
        ]
    )


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_new_words_are_shown_printed_copied_and_then_gone(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
windows = true;
const clipboard = [];
Object.defineProperty(globalThis, "navigator", { configurable: true,
  value: { clipboard: { writeText: async (text) => clipboard.push(text) } } });
let printed = 0;
window.print = () => { printed += 1; };
await toWords();
await click("btn-locked-new-first");
out.screen = screen();
out.number = said("locked-sheet-number");
out.list = byId("locked-words-list").children.map((row) => row.textContent);
out.sheet = byId("locked-sheet").children.map((page) =>
  ({ lang: page.attrs.lang, text: page.textContent }));
out.marked = "data-sheet" in document.body.attrs;
await click("btn-locked-print");
await click("btn-locked-copy");
out.printed = printed;
out.clipboard = clipboard;
out.copied = screen();
await click("btn-locked-kept");
out.after = screen();
out.marked_after = "data-sheet" in document.body.attrs;
out.sheet_after = byId("locked-sheet").children.length;
out.left = WORDS.filter(holds);
out.focused = focused.slice(-1);
await type("inp-locked-words", SPOKEN);
check = { ok: true, sheet: 1111 };
await type("inp-locked-words", SPOKEN);
await settle();
out.other = said("locked-now");
await click("btn-locked-make");
out.started = sent("/api/locked/start").length;
""",
    )

    words, other = _words(language), _words("fr" if language == "en" else "en")
    assert out["screen"]["title"] == words["new_title"]
    assert out["number"] == _fill(words["sheet_number"], sheet=4827)
    assert out["list"] == list(_WORDS)
    assert [page["lang"] for page in out["sheet"]] == [language, "fr" if language == "en" else "en"]
    for page, spoken in zip(out["sheet"], (words, other), strict=True):
        assert _fill(spoken["sheet_number"], sheet=4827) in page["text"]
        assert _SPOKEN in page["text"]
        where = _fill(spoken["sheet_where"], place="OneDrive")
        assert where in page["text"]
        assert "C:/OneDrive/Datacron Locked Copies" in page["text"]
        for key in (
            "sheet_risk",
            "sheet_copy_first",
            "sheet_windows",
            "sheet_no_prompt",
            "sheet_elsewhere",
        ):
            assert spoken[key] in page["text"]
    assert out["marked"] is True
    assert out["printed"] == 1
    assert out["clipboard"] == [_SPOKEN]
    assert out["copied"]["now"] == f"{words['copied']} {words['copied_windows']}"
    assert words["copied_windows"] not in out["copied"]["facts"]
    assert out["after"]["title"] == words["type_title"]
    assert (out["after"]["what"], out["after"]["facts"]) == (words["type_again"], "")
    assert (out["marked_after"], out["sheet_after"], out["left"]) == (False, 0, [])
    assert out["focused"] == ["locked-title"]
    assert out["other"] == _fill(words["sheet_other_than_new"], typed=1111, sheet=4827)
    # Said already: the next press starts.
    assert out["started"] == 1


@needs_node
def test_words_of_another_sheet_are_said_before_the_first_start(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await toWords();
await click("btn-locked-new-first");
await click("btn-locked-kept");
check = { ok: true, sheet: 1111 };
byId("inp-locked-words").value = SPOKEN;
await click("btn-locked-make");
out.first = [sent("/api/locked/start").length, said("locked-now")];
progress = [job()];
await click("btn-locked-make");
out.second = sent("/api/locked/start").length;
progress = [done()];
await settle();
""",
    )

    words = _words("en")
    assert out["first"] == [0, _fill(words["sheet_other_than_new"], typed=1111, sheet=4827)]
    assert out["second"] == 1


@needs_node
def test_a_computer_place_leaves_a_blank_on_the_paper(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
look = looked({ places: [DOWNLOADS] });
await toWords();
await click("btn-locked-new-first");
out.sheet = said("locked-sheet");
""",
    )

    words = _words("en")
    assert words["sheet_where_blank"] in out["sheet"]
    # The path of the place is nowhere, in either language of the paper.
    assert "C:/Users/a/Downloads" not in out["sheet"]
    # Only the instructions name the Downloads folder, where the copy is to be opened.
    rest = out["sheet"]
    for key in ("sheet_copy_first", "sheet_windows"):
        assert words[key] in rest
        rest = rest.replace(words[key], "")
    assert "Downloads" not in rest


_PROBLEMS: tuple[tuple[str, dict[str, Any], str, dict[str, Any]], ...] = (
    ("empty", {}, "words_empty", {}),
    ("unknown", {"position": 3, "word": "velour"}, "words_unknown", {}),
    ("unknown", {"position": 3, "word": "velour", "near": "velours"}, "words_unknown_near", {}),
    ("missing", {"count": 7}, "words_missing_one", {"typed": 7}),
    ("missing", {"count": 5}, "words_missing_other", {"typed": 5}),
    ("extra", {"count": 9}, "words_extra_one", {"typed": 9}),
    ("extra", {"count": 11}, "words_extra_other", {"typed": 11}),
    ("order", {}, "words_order", {}),
)


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_each_problem_of_the_words_is_said_and_nothing_starts(
    tmp_path: Path, language: str
) -> None:
    answers = [
        {"ok": False, "problem": problem, "position": 0, "count": 0, "word": "", "near": "", **more}
        for problem, more, _key, _params in _PROBLEMS
    ]
    out = _page(
        tmp_path,
        language,
        f"""
await toWords();
out.said = [];
for (const answer of {json.dumps(answers)}) {{
  check = answer;
  await click("btn-locked-make");
  out.said.push(said("locked-error"));
}}
out.started = sent("/api/locked/start").length;
""",
    )

    words = _words(language)
    expected = [
        _fill(words[key], **{**more, **params}) for _problem, more, key, params in _PROBLEMS
    ]
    assert out["said"] == expected
    assert out["started"] == 0


@needs_node
def test_a_start_refused_for_its_words_says_the_problem(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
started = [400, { error: "no", code: "words", ok: false, problem: "order", position: 0,
  count: 8, word: "", near: "" }];
await make();
out.screen = screen();
out.kept = byId("inp-locked-words").value;
""",
    )

    words = _words("en")
    assert out["screen"]["title"] == words["type_title"]
    assert out["screen"]["error"] == words["words_order"]
    assert out["kept"] == _SPOKEN


@needs_node
@pytest.mark.parametrize(
    ("status", "code"),
    [(409, "fat32"), (409, "full"), (400, "folder_absent")],
)
def test_a_place_that_cannot_take_the_copy_is_chosen_again(
    tmp_path: Path, status: int, code: str
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
started = [{status}, {{ error: "Not here.", code: "{code}" }}];
await make();
out.screen = screen();
out.kept = byId("inp-locked-words").value;
""",
    )

    assert out["screen"]["title"] == _words("en")["place_title"]
    assert out["screen"]["error"] == "Not here."
    assert out["kept"] == _SPOKEN


@needs_node
def test_a_read_only_refusal_is_said_where_the_words_are(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
started = [403, { error: "Read-only.", code: "read_only" }];
await make();
out.screen = screen();
""",
    )

    assert out["screen"]["error"] == "Read-only."


@needs_node
def test_its_own_copy_already_running_is_followed(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
started = [409, { error: "Already.", code: "job_running" }];
progress = [job({ step: "writing" })];
await make();
out.screen = screen();
progress = [done()];
await settle();
""",
    )

    words = _words("en")
    assert out["screen"]["title"] == words["running_title"]
    assert out["screen"]["now"] == words["step_writing"]


@needs_node
@pytest.mark.parametrize(
    ("code", "route", "sentence", "card", "now"),
    [
        ("copy_running", "emergency", "busy_copy", "emergency", "emergency-view"),
        ("restore_running", "restore", "busy_restore", "restore", "restore-view"),
    ],
)
def test_another_job_is_named_and_followed(
    tmp_path: Path, code: str, route: str, sentence: str, card: str, now: str
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
started = [409, {{ error: "Busy.", code: "{code}" }}];
const other = {{ status: "running", step: "preparing", done: 0, total: 0, files: 0,
  seconds_left: null, stalled_seconds: 0, can_stop: false, stopping: false }};
routes["/api/{route}/progress"] = () => [200, other];
await make();
out.error = said("locked-error");
out.other = shown("{now}");
other.status = "none";
await settle();
await settle();
out.after = said("locked-error");
""",
    )

    bundle = companion_i18n_bundle("en")
    named = _fill(bundle["restore"][sentence], card=bundle[card]["title"])
    assert out["error"] == f"Busy. {named}"
    assert out["other"] is True
    # Once the other job is over, the card no longer says that it runs.
    assert out["after"] == ""


@needs_node
@pytest.mark.parametrize(
    ("route", "button", "error"),
    [("emergency", "btn-emergency-start", "emergency-error"), ("restore", "", "restore-error")],
)
def test_the_two_other_cards_name_the_locked_copy_and_follow_it(
    tmp_path: Path, route: str, button: str, error: str
) -> None:
    press = (
        """
await click("btn-emergency-open");
await click("btn-emergency-start");
"""
        if button
        else """
await click("btn-restore-open");
await click("btn-restore-start");
"""
    )
    out = _page(
        tmp_path,
        "en",
        f"""
routes["/api/emergency/disks"] = () => [200, {{ blocked: "", message: "",
  folders: [{{ path: "C:/Notes", missing: false }}], not_copied: [], chosen: "E:/",
  disks: [{{ id: "E:/", label: "Stick", name: "", letter: "E:", system: "NTFS",
    free: 1e9, removable: true, refused: "" }}], looking: false, job: null }}];
routes["/api/emergency/measure"] = () => [200, {{ measured: false }}];
routes["/api/restore/look"] = () => [200, {{ blocked: "", chosen: "/a.zip",
  copies: [{{ path: "/a.zip", folder: "/", name: "a.zip", disk: "", kind: "copy",
    state: "ok", created: null, plain_folders: [] }}], target: "/home/a/D",
  looking: false, also: null, waiting: null, waiting_date: null, job: null }}];
routes["/api/{route}/start"] = () => [409, {{ error: "Held.", code: "locked_running" }}];
progress = [job()];
{press}
out.error = said("{error}");
out.title = said("locked-title");
progress = [done()];
await settle();
await settle();
out.after = said("{error}");
""",
    )

    bundle = companion_i18n_bundle("en")
    named = _fill(bundle["restore"]["busy_copy"], card=bundle["locked"]["title"])
    assert out["error"] == f"Held. {named}"
    assert out["title"] == bundle["locked"]["running_title"]
    assert out["after"] == ""


@needs_node
def test_a_running_copy_says_its_step_and_can_be_stopped(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
progress = [job({ step: "checking", done: 1024, total: 2048, stalled_seconds: 9 })];
await make();
await settle();
out.screen = screen();
out.stalled = said("locked-stalled");
out.close = shown("btn-locked-close");
await click("btn-locked-stop");
progress = [job({ status: "stopped", can_stop: false, left: "nothing" })];
await settle();
out.end = screen();
out.kept = byId("inp-locked-words").value;
out.left = WORDS.filter(holds);
""",
    )

    words = _words("en")
    emergency = companion_i18n_bundle("en")["emergency"]
    assert out["screen"]["now"] == words["step_checking"]
    assert out["screen"]["facts"] == words["keep_open"]
    assert out["stalled"] == words["stalled"]
    assert out["close"] is False
    assert out["end"]["now"] == emergency["stopped"]
    assert out["end"]["facts"] == words["left_nothing"]
    assert (out["kept"], out["left"]) == ("", [])


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_finished_copy_says_everything_and_forgets_the_words(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
folder = (body) => folderSays({ folder: body.folder, online: "yes" });
await finish(done({ online: "yes", missing_total: 23, in_use: true, outside: ["D:/x"],
  missing: [{ name: "a.pdf", folder: false }, { name: "old", folder: true }] }));
out.screen = screen();
out.missing = [said("locked-missing-title"),
  byId("locked-missing").children.map((row) => row.textContent)];
out.left = WORDS.filter(holds);
out.close = shown("btn-locked-close");
await click("btn-locked-close");
out.last = said("locked-last");
""",
    )

    words = _words(language)
    emergency = companion_i18n_bundle(language)["emergency"]
    assert out["screen"]["now"] == words["done_incomplete"]
    facts = out["screen"]["facts"]
    for text in (
        _fill(words["done"], name="Datacron-locked-copy.zip", sheet=4827),
        words["wait_upload"],
        _fill(emergency["open_text"], file=NOTE_NAME),
        emergency["unlocked"],
        _fill(emergency["outside"], paths="D:/x"),
        words["keep_sheet"],
        _fill(words["missing_emergency"], card=emergency["title"]),
    ):
        assert text in facts
    assert out["missing"][1][-1] == _fill(words["missing_more_other"], count=21)
    assert out["left"] == []
    assert out["close"] is True
    assert out["last"] == _fill(words["last_today"], sheet=4827)


@needs_node
def test_a_copy_in_downloads_is_to_be_sent(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
look = looked({ places: [DOWNLOADS] });
await finish(done({ folder: DOWNLOADS.path, online: "maybe", checked: false }));
out.screen = screen();
""",
    )

    words = _words("en")
    assert out["screen"]["now"] == _fill(
        words["done_unchecked"], name="Datacron-locked-copy.zip", sheet=4827
    )
    assert words["send_now"] in out["screen"]["facts"]
    assert _fill(words["send_text"], file=NOTE_NAME) in out["screen"]["facts"]
    assert words["wait_upload_maybe"] not in out["screen"]["facts"]


@needs_node
def test_a_failed_copy_keeps_the_typed_words_for_the_next_try(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await finish(failed("full", { where: "computer", needed: 4096, free: 1024,
  left: "partial" }));
out.screen = screen();
await click("btn-locked-retry");
out.retry = screen().title;
await click("btn-locked-next");
out.kept = byId("inp-locked-words").value;
""",
    )

    words = _words("en")
    assert out["screen"]["title"] == words["failed_title"]
    assert out["screen"]["now"] == "The copy was refused."
    assert words["full_need_computer"].split("{")[0] in out["screen"]["facts"]
    assert words["left_partial"].split("{")[0] in out["screen"]["facts"]
    assert out["retry"] == words["place_title"]
    assert out["kept"] == _SPOKEN


@needs_node
def test_closing_the_card_and_leaving_the_page_take_the_words(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await toWords();
await click("btn-locked-new-first");
windowListeners.pagehide();
await settle();
out.leaving = WORDS.filter(holds);
await type("inp-locked-words", SPOKEN);
await click("btn-locked-close");
out.closed = WORDS.filter(holds);
out.focused = focused.slice(-1);
""",
    )

    assert out == {"leaving": [], "closed": [], "focused": ["btn-locked-open"]}


@needs_node
def test_a_silent_panel_is_said_to_be_lost(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
routes["/api/locked/progress"] = () => { throw new Error("gone"); };
await make();
for (let i = 0; i < 10; i += 1) await settle();
out.screen = screen();
out.again = shown("btn-locked-again");
""",
    )

    assert out["screen"]["now"] == _words("en")["lost"]
    assert out["again"] is True


@needs_node
def test_the_keyboard_alone_goes_through_every_screen(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await open();
await pick(2);
await type("inp-locked-folder", "E:/Copies");
folder = () => folderSays({ folder: "E:/Copies" });
await enter("inp-locked-folder");
out.words = screen().title;
progress = [done({ folder: "E:/Copies" })];
await type("inp-locked-words", SPOKEN);
await enter("inp-locked-words");
await settle();
out.sent = sent("/api/locked/start");
out.focused = focused;
""",
    )

    assert out["words"] == _words("en")["type_title"]
    assert out["sent"] == [{"folder": "E:/Copies", "words": _SPOKEN}]
    assert out["focused"][:2] == ["locked-title", "locked-title"]
    assert "locked-now" in out["focused"]


# Two looks: a slow folder of last time arrives second, at the head of the places.
_SLOW_LOOK = r"""
const LAST = place("//nas/online/last", "last", "Same as last time");
let looks = 0;
let release = null;
routes["/api/locked/look"] = () => {
  looks += 1;
  return [200, looks === 1 ? looked({ looking: true }) :
    looked({ places: [LAST, ONE, DOWNLOADS] })];
};
"""


@needs_node
def test_a_later_look_never_moves_the_place_shown(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _SLOW_LOOK
        + r"""
LOCKED_POLL_MS = 60;
await open();
await new Promise((resolve) => setTimeout(resolve, 100));
out.radios = radios();
await click("btn-locked-next");
await type("inp-locked-words", SPOKEN);
await click("btn-locked-make");
out.sent = sent("/api/locked/start");
out.looks = looks;
""",
    )

    assert [row["checked"] for row in out["radios"]] == [False, True, False, False]
    assert out["looks"] == 2
    assert out["sent"] == [{"folder": "C:/OneDrive/Datacron Locked Copies", "words": _SPOKEN}]


@needs_node
def test_the_look_stops_once_the_place_is_accepted(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _SLOW_LOOK
        + r"""
LOCKED_POLL_MS = 200;
await open();
await click("btn-locked-next");
await new Promise((resolve) => setTimeout(resolve, 300));
out.looks = looks;
await click("btn-locked-new-first");
out.sheet = said("locked-sheet");
""",
    )

    assert out["looks"] == 1
    assert "C:/OneDrive/Datacron Locked Copies" in out["sheet"]
    assert "//nas/online/last" not in out["sheet"]


@needs_node
def test_a_folder_typed_stays_the_choice_when_places_arrive(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
let looks = 0;
routes["/api/locked/look"] = () => {
  looks += 1;
  return [200, looks === 1 ? looked({ looking: true, places: [] }) : looked()];
};
LOCKED_POLL_MS = 100;
await open();
await type("inp-locked-folder", "E:/Copies");
await new Promise((resolve) => setTimeout(resolve, 200));
out.radios = radios().map((row) => row.checked);
out.box = [shown("locked-folder-box"), byId("inp-locked-folder").value];
""",
    )

    assert out == {"radios": [False, False, True], "box": [True, "E:/Copies"]}


@needs_node
def test_the_screen_of_a_start_under_way_offers_nothing_else(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
let answer = null;
const real = fetch;
await toWords();
await click("btn-locked-new-first");
await click("btn-locked-kept");
await type("inp-locked-words", SPOKEN);
const held = new Promise((resolve) => { answer = resolve; });
routes["/api/locked/check"] = () => [200, { ok: true, sheet: 4827 }];
routes["/api/locked/start"] = () => [200, held];
const reply = apiCall;
apiCall = async (path, ...rest) => {
  if (path !== "/api/locked/start") return reply(path, ...rest);
  calls.push([path, rest[1]]);
  return held;
};
focused.length = 0;
await click("btn-locked-make");
out.now = said("locked-now");
out.disabled = ["btn-locked-make", "btn-locked-new", "btn-locked-new-first"]
  .map((id) => byId(id).disabled);
out.focused = focused.slice();
await click("btn-locked-new");
out.drawn = sent("/api/locked/words").length;
progress = [job()];
answer(job());
await settle();
out.title = screen().title;
progress = [done()];
await settle();
""",
    )

    assert out["now"] == companion_i18n_bundle("en")["emergency"]["step_preparing"]
    assert out["disabled"] == [True, True, True]
    assert out["focused"] == ["locked-now"]
    assert out["drawn"] == 1
    assert out["title"] == _words("en")["running_title"]


@needs_node
def test_new_words_leave_the_page_when_a_copy_takes_the_card(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await toWords();
await click("btn-locked-new-first");
adoptLockedJob(job());
out.words = LOCKED.words;
out.left = WORDS.filter(holds);
progress = [done()];
await settle();
""",
    )

    assert out == {"words": None, "left": []}


@needs_node
@pytest.mark.parametrize(
    ("answer", "check"),
    [
        ("check = { ok: true, sheet: 4827 };", 'await type("inp-locked-words", SPOKEN);'),
        ("", "readLockedPlaces();"),
    ],
)
def test_an_answer_waits_for_a_held_click(tmp_path: Path, answer: str, check: str) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
await toWords();
{answer}
await fire("locked-card", "pointerdown", {{ button: 0 }});
const before = byId("locked-view").textContent;
look = looked({{ places: [DOWNLOADS] }});
{check}
await settle();
out.held = [said("locked-now"), LOCKED.look.places.length];
RESTORE.release();
await settle();
out.released = [said("locked-now"), LOCKED.look.places.length];
""",
    )

    if answer:
        assert out["held"] == ["", 2]
        assert out["released"][0] == _fill(_words("en")["sheet_good"], sheet=4827)
    else:
        assert out["held"][1] == 2
        assert out["released"][1] == 1


@needs_node
def test_a_double_click_and_a_held_key_are_not_a_press(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
byId("btn-locked-open").listeners.click.forEach((fn) => fn({ detail: 2 }));
await settle();
out.double = shown("locked-view");
let stopped = 0;
const press = (repeat) => fire("btn-locked-open", "keydown",
  { key: "Enter", repeat: repeat, preventDefault() { stopped += 1; } });
await press(false);
out.once = stopped;
await press(true);
out.repeated = stopped;
""",
    )

    assert out == {"double": False, "once": 0, "repeated": 1}


@needs_node
def test_a_reload_shows_the_running_copy_and_then_the_ended_one(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
progress = [job({ step: "writing" })];
STATE.locked = { job: job({ step: "writing" }), last: null };
await click("btn-global-refresh");
out.running = screen();
progress = [done()];
await settle();
await settle();
out.ended = screen().now;
forgetLocked();
renderLocked();
STATE.locked = { job: done({ folder: DOWNLOADS.path, online: "maybe" }), last: null };
await click("btn-global-refresh");
await settle();
out.reloaded = screen();
""",
    )

    words = _words("en")
    assert out["running"]["title"] == words["running_title"]
    assert out["running"]["now"] == words["step_writing"]
    done_line = _fill(words["done"], name="Datacron-locked-copy.zip", sheet=4827)
    assert out["ended"] == done_line
    assert out["reloaded"]["now"] == done_line
    assert words["send_now"] in out["reloaded"]["facts"]


@needs_node
def test_the_place_of_last_time_is_offered_first_and_sent(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
look = looked({ places: [place("D:/Last", "last", "Same as last time"), ONE] });
folder = (body) => folderSays({ folder: body.folder });
await make();
out.sent = sent("/api/locked/start");
progress = [done()];
await settle();
""",
    )

    assert out["sent"] == [{"folder": "D:/Last", "words": _SPOKEN}]


@needs_node
def test_a_silent_panel_that_comes_back_is_followed_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
routes["/api/locked/progress"] = () => { throw new Error("gone"); };
await make();
for (let i = 0; i < 10; i += 1) await settle();
routes["/api/locked/progress"] = () => [200, done()];
await click("btn-locked-again");
await settle();
out.now = screen().now;
out.again = shown("btn-locked-again");
""",
    )

    words = _words("en")
    assert out["now"] == _fill(words["done"], name="Datacron-locked-copy.zip", sheet=4827)
    assert out["again"] is False


@needs_node
def test_the_warnings_of_a_place_are_read_aloud(tmp_path: Path) -> None:
    html = _html()
    assert 'aria-describedby="locked-facts" data-i18n="locked.next"' in html
    assert '<p id="locked-said" role="status"></p>' in html

    out = _page(
        tmp_path,
        "en",
        r"""
await open();
out.quiet = said("locked-said");
const heard = [];
let line = "";
Object.defineProperty(byId("locked-said"), "textContent", { configurable: true,
  get: () => line,
  set: (text) => { line = text; if (text) heard.push(text); } });
folder = (body) => folderSays({ folder: body.folder, online: "yes",
  readable: [{ path: "C:/OneDrive/Notes", what: "notes" }] });
await pick(1);
out.said = heard.join(" ");
await click("btn-locked-next");
out.after = said("locked-said");
""",
    )

    words = _words("en")
    assert out["quiet"] == ""
    assert words["online_yes_unmeasured"] in out["said"]
    assert words["online_yes"].split("{")[0].split(". ")[1] in out["said"]
    assert _fill(words["readable_notes"], path="C:/OneDrive/Notes") in out["said"]
    assert out["after"] == ""


@needs_node
def test_a_redraw_of_the_places_gives_the_focus_back(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await open();
const radio = () => byId("locked-place-rows").children.map((label) => label.children[0])
  .find((one) => one.value === ONE.path);
const old = radio();
document.activeElement = old;
const made = document.createElement;
let back = [];
document.createElement = (tag) => {
  const el = made(tag);
  el.focus = () => back.push(el.value);
  return el;
};
LOCKED.look.places = [place("D:/New", "disk", "New disk"), ONE, DOWNLOADS];
renderLocked();
document.createElement = made;
out.back = back;
""",
    )

    assert out["back"] == ["C:/OneDrive/Datacron Locked Copies"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_copy_already_running_keeps_the_refusal_and_names_its_folder(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
started = [409, { error: "Already.", code: "job_running" }];
progress = [job({ step: "writing", folder: "F:/Other" })];
focused.length = 0;
await make();
await settle();
out.facts = screen().facts;
out.focused = focused.slice(-1);
progress = [done()];
await settle();
""",
    )

    words = _words(language)
    assert "Already." in out["facts"]
    assert _fill(words["running_folder"], folder="F:/Other") in out["facts"]
    assert words["keep_open"] in out["facts"]
    # The focus reads the notice: the live line only says the step.
    assert out["focused"] == ["locked-facts"]


@needs_node
@pytest.mark.parametrize(
    ("where", "section", "key"),
    [("computer", "locked", "full_need_computer"), ("place", "emergency", "full_need")],
)
def test_a_start_refused_for_room_says_how_much(
    tmp_path: Path, where: str, section: str, key: str
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
started = [409, {{ error: "No room.", code: "full", where: "{where}",
  needed: 4096, free: 1024 }}];
await make();
out.error = said("locked-error");
out.sizes = [archiveSize(4096), archiveSize(1024)];
""",
    )

    needed, free = out["sizes"]
    text = companion_i18n_bundle("en")[section][key]
    assert out["error"] == "No room. " + _fill(text, needed=needed, free=free)


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_press_that_stays_says_to_press_again(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
await open();
await pick(2);
folder = () => folderSays({ folder: "E:/Copies", state: "missing" });
await type("inp-locked-folder", "E:/Copies");
out.before = screen().facts;
await click("btn-locked-next");
out.stayed = screen().facts;
await type("inp-locked-folder", "E:/Other");
out.typed = screen().facts;
""",
    )

    words = _words(language)
    again = _fill(words["press_again"], button=words["next"])
    assert again not in out["before"]
    assert again in out["stayed"]
    assert again not in out["typed"]


def test_the_sheet_is_laid_out_to_hold_on_one_page() -> None:
    css = ui_locked.LOCKED_CSS

    assert "@page locked-sheet { margin: 15mm; }" in css
    assert ":root:has(body[data-sheet]) { color-scheme: light; background: #fff; }" in css
    assert "columns: 2;" in css
    assert "font-size: 10.25pt;" in css
    assert "font-size: 15pt;" in css


@needs_node
def test_each_page_of_the_sheet_ends_with_its_number(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await toWords();
await click("btn-locked-new-first");
out.feet = byId("locked-sheet").children.map((page) => {
  const last = page.children[page.children.length - 1];
  return [last.className, last.textContent];
});
""",
    )

    assert out["feet"] == [
        ["sheet-foot", _fill(_words(language)["sheet_number"], sheet=4827)]
        for language in ("en", "fr")
    ]


def test_the_sentence_of_the_third_screen_comes_before_its_field() -> None:
    html = _html()

    assert html.index('id="locked-type-what"') < html.index('id="inp-locked-words"')
    assert 'aria-describedby="locked-type-what locked-words-hint"' in html


def test_the_question_of_the_places_is_seen_once_and_hints_clear_the_focus_ring() -> None:
    css = ui_locked.LOCKED_CSS

    assert "#locked-said, #locked-places > legend {\n  position: absolute;" in css
    assert "#locked-folder-hint, #locked-words-hint { margin-top: 6px; }" in css


@needs_node
def test_nothing_is_counted_while_a_copy_is_finished(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
const running = { files: 616, total: 0, done: 0, seconds_left: null, stalled_seconds: 0 };
const at = (step, more, bar) =>
  emergencyProgress(Object.assign({}, running, { step: step }, more), bar);
out.finishing = ["locked-bar", "emergency-bar"].map((bar) => [at("finishing", {}, bar),
  at("finishing", { done: 2048, total: 2048 }, bar)]);
out.preparing = at("preparing", {}, "locked-bar");
out.packing = at("packing", { done: 1024, total: 4096 }, "locked-bar");
out.bar = [byId("locked-bar").attrs.value, byId("locked-bar").attrs.max];
progress = [job({ step: "finishing", files: 616 })];
await make();
out.card = said("locked-amount");
progress = [done()];
await settle();
""",
    )

    assert out["finishing"] == [["", ""], ["", ""]]
    assert "616" in out["preparing"]
    assert out["card"] == ""
    emergency = companion_i18n_bundle("en")["emergency"]
    assert out["packing"].startswith(emergency["amount"].split("{")[0])
    assert out["bar"] == ["1024", "4096"]


@needs_node
@pytest.mark.parametrize(("drawn_here", "kept"), [(True, True), (False, False)])
def test_the_sheet_is_to_be_put_away_after_every_copy_with_new_words(
    tmp_path: Path, drawn_here: bool, kept: bool
) -> None:
    draw = 'await click("btn-locked-new");\nawait click("btn-locked-kept");' if drawn_here else ""
    out = _page(
        tmp_path,
        "en",
        f"""
APP_STATE.locked = {{ job: null,
  last: {{ date: new Date().toISOString(), folder: "E:/", sheet: 1234 }} }};
await toWords();
{draw}
await type("inp-locked-words", SPOKEN);
await click("btn-locked-make");
await settle();
out.facts = said("locked-facts");
""",
    )

    assert (_words("en")["keep_sheet"] in out["facts"]) is kept


@needs_node
@pytest.mark.parametrize(
    ("kind", "named"),
    [("disk", True), ("onedrive_company", True), ("onedrive", True), ("last", False)],
)
def test_the_sheet_names_an_account_or_a_disk_above_its_path(
    tmp_path: Path, kind: str, named: bool
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
look = looked({{ places: [place("E:/Copies", "{kind}", "STICK (E:)")] }});
await toWords();
await click("btn-locked-new-first");
out.lines = byId("locked-sheet").children[0].children.map((line) => line.textContent);
""",
    )

    where = _words("en")["sheet_where"]
    lines = out["lines"]
    if named:
        at = lines.index(_fill(where, place="STICK (E:)"))
        assert lines[at + 1] == "E:/Copies"
    else:
        assert _fill(where, place="E:/Copies") in lines
        assert "E:/Copies" not in lines


@needs_node
def test_a_refused_folder_is_asked_for_again_at_the_next_press(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
folder = () => folderSays({ state: "refused", code: "absent", message: "Not found." });
await toWords();
await click("btn-locked-next");
out.still = [screen().error, sent("/api/locked/folder").length];
folder = (body) => folderSays({ folder: body.folder });
await click("btn-locked-next");
out.gone = screen().title;
""",
    )

    assert out["still"] == ["Not found.", 3]
    assert out["gone"] == _words("en")["type_title"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_missing_files_are_not_said_to_leave_nothing_beside_the_copy(
    tmp_path: Path, language: str
) -> None:
    text = _words(language)["missing_emergency"]

    assert text.startswith(
        {"en": "These files are not put beside", "fr": "Ces fichiers ne sont pas mis"}[language]
    )


@needs_node
def test_the_later_of_the_two_last_copies_is_shown(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
const at = (days) => new Date(Date.now() - days * DAY_MS).toISOString();
LOCKED.made = { date: at(3), folder: "E:/", sheet: 4827 };
APP_STATE.locked = { job: null, last: { date: at(1), folder: "F:/", sheet: 1234 } };
out.later = lockedLast().sheet;
LOCKED.made.date = at(0);
out.mine = lockedLast().sheet;
APP_STATE.locked.last = null;
out.alone = lockedLast().sheet;
""",
    )

    assert out == {"later": 1234, "mine": 4827, "alone": 4827}


@needs_node
def test_other_folders_forget_the_copy_made_even_with_a_copy_shown(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await finish(done());
out.before = Boolean(LOCKED.made);
STATE.locked = { job: done(), last: null };
STATE.profile_snapshot.profile.vault_path = "D:/Elsewhere";
await click("btn-global-refresh");
await settle();
out.after = [Boolean(LOCKED.made), Boolean(LOCKED.job)];
""",
    )

    assert out == {"before": True, "after": [False, True]}


@needs_node
def test_another_look_is_offered_beside_the_places(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await open();
out.again = shown("btn-locked-again");
look = looked({ places: [place("E:/Copies", "disk", "STICK"), ONE, DOWNLOADS] });
await click("btn-locked-again");
out.radios = radios().length;
""",
    )

    assert out == {"again": True, "radios": 4}


@needs_node
def test_a_new_press_or_new_words_keep_the_next_refusal(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await toWords();
LOCKED.busy = true;
await type("inp-locked-words", "x");
out.typed = LOCKED.busy;
LOCKED.busy = true;
check = { ok: false, problem: "order", position: 0, count: 8, word: "", near: "" };
await click("btn-locked-make");
out.pressed = [LOCKED.busy, screen().error];
routes["/api/restore/progress"] = () => [200, { status: "none" }];
started = [409, { error: "Busy.", code: "restore_running" }];
check = { ok: true, sheet: 4827 };
await click("btn-locked-make");
out.over = [LOCKED.busy, screen().error.startsWith("Busy.")];
""",
    )

    assert out["typed"] is False
    assert out["pressed"] == [False, _words("en")["words_order"]]
    assert out["over"] == [False, True]


# Every text the live line of the places is given, in order.
_HEARD = r"""
const heard = [];
let line = "";
Object.defineProperty(byId("locked-said"), "textContent", { configurable: true,
  get: () => line,
  set: (text) => { line = text; if (text) heard.push(text); } });
"""


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize("online", ["yes", "maybe"])
def test_the_size_of_a_folder_adds_only_the_new_sentence(
    tmp_path: Path, language: str, online: str
) -> None:
    out = _page(
        tmp_path,
        language,
        _HEARD
        + f"""
folder = (body) => folderSays({{ folder: body.folder, online: "{online}" }});
await open();
await settle();
out.heard = heard.slice();
out.size = archiveSize(2048);
""",
    )

    words = _words(language)
    bare = words[f"online_{online}_unmeasured"]
    full = _fill(words[f"online_{online}"], size=out["size"])
    assert out["heard"][0] == bare
    assert len(out["heard"]) == 2
    assert out["heard"][1] != full
    assert out["size"] in out["heard"][1]
    assert full.endswith(out["heard"][1])


@needs_node
def test_what_the_focus_reads_is_not_said_by_the_live_line_too(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _HEARD
        + r"""
await open();
await pick(2);
folder = () => folderSays({ folder: "E:/Copies", state: "missing" });
await type("inp-locked-folder", "E:/Copies");
heard.length = 0;
await click("btn-locked-next");
await settle();
out.heard = heard.slice();
out.facts = screen().facts;
out.focused = focused.slice(-1);
""",
    )

    assert _words("en")["folder_new"] in out["facts"]
    assert out["focused"] == ["locked-facts"]
    assert out["heard"] == []


@needs_node
def test_places_all_refused_are_said_when_no_place_is_chosen(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
look = looked({ places: [], refused: { count: 3, roots: "D:/Allowed" } });
await open();
out.said = said("locked-said");
""",
    )

    assert out["said"] == _fill(_words("en")["refused_other"], count=3, roots="D:/Allowed")


@needs_node
@pytest.mark.parametrize(("status", "moved"), [("done()", True), ('failed("disk")', False)])
def test_an_ended_copy_found_by_the_look_keeps_the_focus_in_the_card(
    tmp_path: Path, status: str, moved: bool
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
look = looked({{ job: {status} }});
document.activeElement = byId("locked-title");
await open();
out.focused = focused.includes("locked-now");
""",
    )

    assert out["focused"] is moved


@needs_node
def test_a_check_made_while_typing_does_not_skip_the_warning(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await toWords();
await click("btn-locked-new-first");
await click("btn-locked-kept");
byId("inp-locked-words").value = SPOKEN;
const reply = apiCall;
const waiting = [];
apiCall = (path, ...rest) => path !== "/api/locked/check" ? reply(path, ...rest)
  : new Promise((resolve) => waiting.push(resolve));
checkTypedWords();
await click("btn-locked-make");
waiting[0]({ ok: true, sheet: 1111 });
await settle();
waiting[1]({ ok: true, sheet: 1111 });
await settle();
out.started = sent("/api/locked/start").length;
out.now = said("locked-now");
""",
    )

    words = _words("en")
    assert out["started"] == 0
    assert out["now"] == _fill(words["sheet_other_than_new"], typed=1111, sheet=4827)


@needs_node
@pytest.mark.parametrize(
    ("same", "named"), [('"OneDrive, folder X"', True), ('""', False), ("undefined", False)]
)
def test_the_sheet_names_the_place_of_last_time_by_what_it_is(
    tmp_path: Path, same: str, named: bool
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
look = looked({{ places: [Object.assign(place("E:/Copies", "last", "Same as last time"),
  {{ same: {same} }})] }});
await toWords();
await click("btn-locked-new-first");
out.lines = byId("locked-sheet").children[0].children.map((line) => line.textContent);
""",
    )

    where = _words("en")["sheet_where"]
    lines = out["lines"]
    if named:
        at = lines.index(_fill(where, place="OneDrive, folder X"))
        assert lines[at + 1] == "E:/Copies"
    else:
        assert _fill(where, place="E:/Copies") in lines
        assert "E:/Copies" not in lines


@needs_node
def test_a_folder_chosen_again_after_a_refused_one_is_said_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
folder = (body) => body.folder === ONE.path ? folderSays({ folder: body.folder, online: "yes" })
  : folderSays({ state: "refused", message: "No." });
await open();
out.first = said("locked-said") !== "";
await pick(1);
out.refused = said("locked-said");
await pick(0);
out.again = said("locked-said") !== "";
""",
    )

    assert out == {"first": True, "refused": "", "again": True}


@needs_node
def test_a_panel_lost_under_the_focused_facts_keeps_the_focus_in_the_card(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
started = [409, { error: "Already.", code: "job_running" }];
progress = [job({ step: "writing" })];
await make();
document.activeElement = byId("locked-facts");
focused.length = 0;
LOCKED.lost = true;
renderLocked();
out.focused = focused.slice();
progress = [done()];
await settle();
""",
    )

    assert out["focused"] == ["locked-now"]


@needs_node
@pytest.mark.parametrize("press", ["close", "new"])
def test_a_refusal_for_another_job_does_not_outlive_the_next_press(
    tmp_path: Path, press: str
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
await toWords();
// A restore holds the panel until after the next press.
RESTORE.job = {{ status: "running" }};
LOCKED.busy = true;
routes["/api/locked/look"] = () => [500, {{ error: "Look failed." }}];
routes["/api/locked/words"] = () => [500, {{ error: "No words now." }}];
if ("{press}" === "close") {{
  await click("btn-locked-close");
  await open();
}} else {{
  await click("btn-locked-new-first");
}}
RESTORE.job = null;
renderLocked();
out.error = screen().error;
""",
    )

    assert out["error"] == ("Look failed." if press == "close" else "No words now.")


@needs_node
def test_an_ended_copy_found_by_the_look_is_the_last_one(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
look = looked({ job: done() });
await open();
await settle();
await click("btn-locked-close");
out.last = said("locked-last");
""",
    )

    assert out["last"] == _fill(_words("en")["last_today"], sheet=4827)


@needs_node
def test_an_ended_copy_found_days_later_keeps_its_own_date(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
const made = new Date(Date.now() - 2 * DAY_MS).toISOString();
look = looked({ job: done({ date: made }) });
await open();
await settle();
await click("btn-locked-close");
out.last = said("locked-last");
""",
    )

    assert out["last"] == _fill(_words("en")["last_other"], count=2, sheet=4827)


@needs_node
@pytest.mark.parametrize("when", ["running", "starting"])
def test_a_copy_of_former_folders_is_not_the_last_one_of_the_new_ones(
    tmp_path: Path, when: str
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
const elsewhere = async () => {{
  STATE.profile_snapshot.profile.vault_path = "D:/Elsewhere";
  await click("btn-global-refresh");
}};
progress = [job({{ step: "writing" }})];
if ("{when}" === "starting") {{
  await toWords();
  await type("inp-locked-words", SPOKEN);
  const reply = apiCall;
  let answer = null;
  apiCall = (path, ...rest) => path !== "/api/locked/start" ? reply(path, ...rest)
    : new Promise((resolve) => {{ answer = resolve; }});
  await click("btn-locked-make");
  await elsewhere();
  answer(job());
  await settle();
}} else {{
  await make();
  await elsewhere();
}}
progress = [done({{ current: false }})];
await settle();
out.ended = LOCKED.job.status;
out.made = LOCKED.made;
""",
    )

    assert out == {"ended": "done", "made": None}


def _switch(language: str) -> str:
    """Script of a change of language: the panel then writes its texts in the other one."""
    bundle = json.dumps(companion_i18n_bundle(language))
    return f"""
const toOther = async () => {{
  await applyLanguage({{ i18n: {bundle},
    profile_snapshot: STATE.profile_snapshot }}, "{language}");
  await settle();
}};
"""


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_change_of_language_redraws_the_closed_card(tmp_path: Path, language: str) -> None:
    other = "fr" if language == "en" else "en"
    out = _page(
        tmp_path,
        language,
        _switch(other)
        + r"""
STATE.locked = APP_STATE.locked = { job: null,
  last: { date: new Date().toISOString(), folder: "E:/", sheet: 3401 } };
renderLocked();
await toOther();
out.last = said("locked-last");
out.looks = sent("/api/locked/look").length;
""",
    )

    assert out == {"last": _fill(_words(other)["last_today"], sheet=3401), "looks": 0}


@needs_node
def test_a_change_of_language_reads_the_places_again_and_keeps_the_choice(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + r"""
folder = (body) => folderSays({ folder: body.folder, online: "yes" });
await open();
await pick(1);
focused.length = 0;
look = looked({ places: [ONE, place(DOWNLOADS.path, "computer", "Cet ordinateur")] });
await toOther();
out.radios = radios();
out.facts = said("locked-facts");
out.spoken = said("locked-said");
out.focused = focused.slice();
out.looks = sent("/api/locked/look").length;
""",
    )

    assert [row["text"] for row in out["radios"]][1] == "Cet ordinateur"
    assert [row["checked"] for row in out["radios"]] == [False, True, False]
    assert _words("fr")["online_yes"].split("{")[0] in out["facts"]
    assert out["spoken"] == ""
    assert out["focused"] == []
    assert out["looks"] == 2


@needs_node
def test_a_change_of_language_asks_again_for_the_sentence_of_a_refused_folder(
    tmp_path: Path,
) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + r"""
let why = "Not this one.";
folder = (body) => folderSays({ folder: body.folder, state: "refused", message: why });
look = looked({ places: [] });
await open();
await type("inp-locked-folder", "D:/Typed");
await enter("inp-locked-folder");
out.before = said("locked-error");
why = "Pas celui-ci.";
await toOther();
out.after = said("locked-error");
out.typed = byId("inp-locked-folder").value;
""",
    )

    assert out == {"before": "Not this one.", "after": "Pas celui-ci.", "typed": "D:/Typed"}


@needs_node
def test_a_change_of_language_keeps_the_typed_words_and_sends_nothing_of_them(
    tmp_path: Path,
) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + r"""
await toWords();
await type("inp-locked-words", SPOKEN);
await new Promise((resolve) => setTimeout(resolve, 20));
await settle();
const before = calls.length;
await toOther();
out.field = byId("inp-locked-words").value === SPOKEN;
out.now = said("locked-now");
out.sent = calls.slice(before)
  .filter((c) => JSON.stringify(c[1] || null).includes(WORDS[0])).length;
out.paths = calls.slice(before).map((c) => c[0])
  .filter((path) => path.startsWith("/api/locked/"));
""",
    )

    assert out == {
        "field": True,
        "now": _fill(_words("fr")["sheet_good"], sheet=4827),
        "sent": 0,
        "paths": ["/api/locked/look"],
    }


@needs_node
def test_a_change_of_language_keeps_the_drawn_words_and_their_sheet(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + r"""
await toWords();
await click("btn-locked-new-first");
await toOther();
out.words = byId("locked-words-list").children.map((row) => row.textContent);
out.number = said("locked-sheet-number");
out.draws = sent("/api/locked/words").length;
""",
    )

    assert out == {
        "words": list(_WORDS),
        "number": _fill(_words("fr")["sheet_number"], sheet=4827),
        "draws": 1,
    }


@needs_node
def test_a_change_of_language_redraws_a_running_copy_without_a_new_look(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + r"""
// No answer of the progress comes: only the change of language redraws the card.
const reply = apiCall;
apiCall = (path, ...rest) => path === "/api/locked/progress" && LOCKED.job
  ? new Promise(() => {}) : reply(path, ...rest);
started = [409, { error: "Already.", code: "job_running" }];
progress = [job({ step: "writing" })];
await toWords();
await type("inp-locked-words", SPOKEN);
LOCKED.job = null;
apiCall = reply;
routes["/api/locked/progress"] = () => {
  apiCall = (path, ...rest) => path === "/api/locked/progress"
    ? new Promise(() => {}) : reply(path, ...rest);
  return [200, job({ step: "writing" })];
};
await click("btn-locked-make");
const before = sent("/api/locked/look").length;
await toOther();
out.title = said("locked-title");
out.now = said("locked-now");
out.facts = said("locked-facts");
out.looks = sent("/api/locked/look").length - before;
""",
    )

    words = _words("fr")
    assert out["title"] == words["running_title"]
    assert out["now"] == words["step_writing"]
    assert (
        _fill(words["running_folder"], folder="C:/OneDrive/Datacron Locked Copies")
        in (out["facts"])
    )
    assert "Already." not in out["facts"]
    assert out["looks"] == 0


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_folders_only_read_are_named_before_and_after_the_copy(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
look = looked({ not_copied: ["D:/Reference", "D:/Books"] });
folder = (body) => folderSays({ folder: body.folder, online: "yes" });
// Every line the live region takes, once: the same text written again is not said again.
const heard = [];
const write = sayLine;
sayLine = (id, text) => {
  if (id === "locked-said" && text && heard[heard.length - 1] !== text) heard.push(text);
  write(id, text);
};
await open();
await settle();
out.before = said("locked-facts");
await pick(1);
out.second = said("locked-facts");
out.heard = heard;
await click("btn-locked-next");
await click("btn-locked-next");
progress = [done({ not_copied: ["D:/Reference", "D:/Books"] })];
await type("inp-locked-words", SPOKEN);
await click("btn-locked-make");
await settle();
out.end = said("locked-facts");
""",
    )

    sentence = _fill(
        companion_i18n_bundle(language)["emergency"]["not_copied"],
        folders="D:/Reference, D:/Books",
    )
    assert sentence in out["before"]
    assert sentence in out["second"]
    assert sum(line.count(sentence) for line in out["heard"]) == 1
    assert sentence in out["end"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_folders_only_read_are_said_after_the_files_left_out(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
await finish(done({ missing_total: 1, not_copied: ["D:/Reference"],
  missing: [{ name: "a.pdf", folder: false }] }));
out.facts = screen().facts;
""",
    )

    emergency = companion_i18n_bundle(language)["emergency"]
    missing = _fill(_words(language)["missing_emergency"], card=emergency["title"])
    sentence = _fill(emergency["not_copied"], folders="D:/Reference")
    facts = out["facts"]
    assert missing in facts
    assert facts.index(missing) < facts.index(sentence)
    assert facts.endswith(sentence)


@needs_node
def test_a_change_of_language_takes_the_reason_of_a_failed_copy_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + r"""
await finish(failed("gone", { message: "The disk left." }));
out.before = said("locked-now");
focused.length = 0;
STATE.locked = { job: failed("gone", { message: "Le disque est parti." }), last: null };
await toOther();
out.after = said("locked-now");
out.focused = focused.slice();
STATE.locked = { job: null, last: null };
await toOther();
out.gone = [said("locked-now"), shown("locked-view")];
""",
    )

    assert out == {
        "before": "The disk left.",
        "after": "Le disque est parti.",
        "focused": [],
        "gone": ["Le disque est parti.", True],
    }


@needs_node
def test_a_copy_of_other_folders_found_after_a_reload_is_not_the_last_one(
    tmp_path: Path,
) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
progress = [done({ current: false })];
STATE.locked = { job: job({ step: "writing" }), last: null };
await click("btn-global-refresh");
await settle();
await settle();
out.ended = LOCKED.job.status;
STATE.locked = { job: null, last: null };
await click("btn-locked-close");
out.last = said("locked-last");
""",
    )

    assert out == {"ended": "done", "last": ""}
