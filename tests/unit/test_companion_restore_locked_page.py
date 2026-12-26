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
"""The restore card and a locked copy: its row, its words, and each refusal."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datacron.companion.api import companion_i18n_bundle
from datacron.companion.ui import render_companion_html

from .test_audit_20261221_companion import _run_page, needs_node

_LANGUAGES = ("en", "fr")
_SPOKEN = "qalpha qbravo qcedar qdelta qember qfable qgrove qharbor"

# The rows and answers of section 6 of the contract, and helpers.
_SETUP = r"""
RESTORE_POLL_MS = 1;
EMERGENCY_POLL_MS = 1;
LOCKED_POLL_MS = 1;
BACKUP_POLL_MS = 1;
const SPOKEN = "qalpha qbravo qcedar qdelta qember qfable qgrove qharbor";
const row = (more) => Object.assign({ path: "/stick/Datacron-locked-copy.zip",
  folder: "/stick", name: "Datacron-locked-copy.zip", disk: "BACKUP (H:)", kind: null,
  state: "locked", sheet: 4827, created: "2026-12-24T16:05:00+01:00", size: 2048,
  own_notes: null, incomplete: false, missing: 0, installer: null, explorer_opens: false,
  unreadable: false, plain_folders: [] }, more || {});
const real = (more) => row(Object.assign({ state: "ok", kind: "copy", own_notes: true },
  more || {}));
const second = () => row({ path: "/disk/other.zip", folder: "/disk", name: "other.zip",
  disk: "", sheet: 1234 });
let copies = () => [row()];
const listed = () => ({ blocked: "", copies: copies(), chosen: copies()[0].path,
  target: "/home/a/Datacron", looking: false, also: null, waiting: null,
  waiting_date: null, job: null });
const job = (more) => Object.assign({ kind: "restore", status: "running",
  step: "checking", done: 0, total: 0, can_stop: true, stopping: false,
  archive: "/stick/Datacron-locked-copy.zip", target: "/home/a/Datacron" }, more || {});
const failed = (reason, params) => job({ status: "failed", can_stop: false,
  reason: reason, params: params });
const finished = () => job({ status: "done", step: "finishing", done: 2, total: 2,
  can_stop: false, result: { folder: "/home/a/Datacron", vault: "/home/a/Datacron/notes",
    memory: null, files: 1, missing: { count: 0, names: [] },
    renamed: { count: 0, names: [] }, too_long: 0, aside: null } });
let unlocked = { ok: true, row: real() };
let started = [200, job()];
let progress = [finished()];
routes["/api/restore/look"] = () => [200, listed()];
routes["/api/restore/unlock"] = () => [200, unlocked];
routes["/api/restore/start"] = () => started;
routes["/api/restore/progress"] = () => [200,
  progress.length > 1 ? progress.shift() : progress[0]];
routes["/api/restore/close"] = () => [200, { status: "none" }];
const said = (id) => byId(id).textContent;
const shown = (id) => !byId(id).hidden;
const sent = (path) => calls.filter((c) => c[0] === path).map((c) => c[1]);
const rows = () => byId("restore-copy-rows").children.map((label) => ({
  text: label.children[1].textContent, checked: label.children[0].checked,
  disabled: label.children[0].disabled }));
const fire = async (id, type, event) => {
  (byId(id).listeners[type] || []).forEach((fn) => fn(event));
  await settle();
};
const type = async (id, value) => {
  byId(id).value = value;
  await fire(id, "input");
};
const card = () => ({ words: shown("restore-words"), label: said("restore-words-label"),
  target: shown("restore-target-box"), start: shown("btn-restore-start"),
  now: said("restore-now"), error: said("restore-words-error"), top: said("restore-error"),
  facts: said("restore-facts"),
  invalid: byId("inp-restore-words").attrs["aria-invalid"] || "" });
const open = async () => { await click("btn-restore-open"); };
const unlock = async () => {
  await type("inp-restore-words", SPOKEN);
  await click("btn-restore-unlock");
};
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


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_locked_row_is_chosen_and_asks_for_its_words(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
await open();
out.rows = rows();
out.card = card();
copies = () => [row({ created: null }), row({ path: "/b.zip", state: "damaged" })];
await click("btn-restore-again");
out.other = rows().map((item) => [item.text, item.disabled]);
""",
    )

    words = _words(language)
    assert out["rows"][0]["checked"] is True
    assert out["rows"][0]["disabled"] is False
    assert out["rows"][0]["text"].startswith(words["row_locked"].split("{date}")[0][:10])
    assert "4827" in out["rows"][0]["text"]
    assert "BACKUP (H:)" in out["rows"][0]["text"]
    card = out["card"]
    assert card["words"] is True
    assert card["target"] is False
    assert card["start"] is False
    assert card["label"] == _fill(words["words_label"], sheet=4827)
    assert out["other"][0] == [
        _fill(
            words["row_locked_undated"],
            sheet=4827,
            name="Datacron-locked-copy.zip",
            place="BACKUP (H:)",
        ),
        False,
    ]
    assert out["other"][1][1] is True
    assert words["row_damaged"] in out["other"][1][0]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_words_open_the_copy_which_then_says_its_content(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
unlocked = { ok: true, row: real({ created: "2026-12-01T08:00:00+01:00", missing: 2 }) };
await open();
await unlock();
out.sent = sent("/api/restore/unlock");
out.card = card();
out.row = rows()[0];
await click("btn-restore-again");
out.kept = card().words;
await click("btn-restore-start");
out.start = sent("/api/restore/start");
await settle();
out.left = byId("inp-restore-words").value;
""",
    )

    words = _words(language)
    path = "/stick/Datacron-locked-copy.zip"
    assert out["sent"] == [{"archive": path, "words": _SPOKEN}]
    card = out["card"]
    assert card["words"] is False
    assert card["target"] is True
    assert card["start"] is True
    assert card["now"] == words["unlocked"]
    assert words["date_differs"].split("{")[0] in card["facts"]
    assert "4827" not in out["row"]["text"]
    assert out["row"]["checked"] is True
    assert out["kept"] is False
    assert out["start"] == [{"archive": path, "target": "/home/a/Datacron", "words": _SPOKEN}]
    assert out["left"] == ""


@needs_node
def test_a_date_within_a_day_of_the_label_says_nothing(tmp_path: Path) -> None:
    out = _page(tmp_path, "en", "await open();\nawait unlock();\nout.card = card();\n")

    assert _words("en")["date_differs"].split("{")[0] not in out["card"]["facts"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_each_refusal_of_the_words_is_said(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
await open();
const answers = [{ problem: "sheet", sheet: 4827, typed: 1234 }, { problem: "refused" },
  { problem: "damaged" }, { problem: "not_ours" }, { problem: "newer" },
  { problem: "gone" }, { problem: "online" }, { problem: "slow" }, { problem: "order" },
  { problem: "missing", count: 7 }];
out.said = [];
out.top = [];
out.invalid = [];
for (const answer of answers) {
  unlocked = Object.assign({ ok: false }, answer);
  await unlock();
  out.said.push(said("restore-words-error"));
  out.top.push(said("restore-error"));
  out.invalid.push(card().invalid);
}
out.card = card();
""",
    )

    words = _words(language)
    locked = companion_i18n_bundle(language)["locked"]
    said = out["said"]
    assert said[0] == _fill(words["unlock_sheet"], sheet=4827, typed=1234)
    assert said[1:4] == [
        words["unlock_refused"],
        words["unlock_damaged"],
        words["unlock_not_ours"],
    ]
    assert said[4].startswith(words["row_newer"].split("{")[0])
    assert said[5] == _fill(words["fail_gone"], path="/stick/Datacron-locked-copy.zip")
    assert said[6:8] == [words["row_online"], words["unlock_slow"]]
    assert said[8] == locked["words_order"]
    assert said[9] == _fill(locked["words_missing_one"], typed=7)
    # Under the field only, and the field is wrong only when the words are.
    assert out["top"] == [""] * len(said)
    assert out["invalid"] == ["true", "true"] + [""] * 6 + ["true", "true"]
    assert out["card"]["words"] is True
    assert out["card"]["target"] is False


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_copy_that_could_not_be_read_is_not_called_damaged(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
await open();
unlocked = { ok: false, problem: "damaged", unreadable: true };
await unlock();
out.unreadable = said("restore-words-error");
unlocked = { ok: false, problem: "damaged" };
await unlock();
out.damaged = said("restore-words-error");
out.card = card();
""",
    )

    words = _words(language)
    path = "/stick/Datacron-locked-copy.zip"
    assert out["unreadable"] == _fill(words["fail_unreadable"], path=path)
    assert out["damaged"] == words["unlock_damaged"]
    assert out["card"]["words"] is True
    assert out["card"]["target"] is False


@needs_node
def test_a_start_refused_for_its_words_shows_the_locked_row_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
started = [400, { error: "no", code: "words", ok: false, problem: "empty", position: 0,
  count: 0, word: "", near: "" }];
await open();
await unlock();
await click("btn-restore-start");
out.card = card();
""",
    )

    assert out["card"]["error"] == companion_i18n_bundle("en")["locked"]["words_empty"]
    assert out["card"]["top"] == ""
    assert out["card"]["invalid"] == "true"
    assert out["card"]["words"] is True
    assert out["card"]["start"] is False


@needs_node
@pytest.mark.parametrize(
    ("reason", "params", "line", "fact"),
    [
        ("words", {"path": "/x.zip"}, "fail_words", None),
        ("not_ours", {"path": "/x.zip"}, "unlock_not_ours", None),
        (
            "damaged",
            {
                "path": "/x.zip",
                "file": "",
                "explorer_opens": False,
                "unreadable": False,
                "locked": True,
            },
            "fail_damaged",
            "damaged_locked",
        ),
    ],
)
def test_a_restore_the_lock_refuses_says_why(
    tmp_path: Path, reason: str, params: dict[str, Any], line: str, fact: str | None
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
started = [200, failed("{reason}", {json.dumps(params)})];
await open();
await unlock();
await click("btn-restore-start");
await settle();
out.card = card();
out.kept = byId("inp-restore-words").value;
""",
    )

    words = _words("en")
    assert out["card"]["now"] == _fill(words[line], path="/x.zip")
    if fact:
        assert words[fact] in out["card"]["facts"]
        assert words["damaged_program"] not in out["card"]["facts"]
    else:
        # The same copy is chosen again: its words are still typed.
        assert out["kept"] == _SPOKEN


@needs_node
def test_another_row_or_a_closed_card_takes_the_words(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
copies = () => [row(), second()];
await open();
await type("inp-restore-words", SPOKEN);
byId("restore-copy-rows").children[1].children[0].listeners.change.forEach((fn) => fn());
await settle();
out.picked = [byId("inp-restore-words").value, said("restore-words-label")];
await type("inp-restore-words", SPOKEN);
await click("btn-restore-close");
out.closed = byId("inp-restore-words").value;
await open();
await type("inp-restore-words", SPOKEN);
windowListeners.pagehide();
out.left = byId("inp-restore-words").value;
""",
    )

    label = _fill(_words("en")["words_label"], sheet=1234)
    assert out == {"picked": ["", label], "closed": "", "left": ""}


@needs_node
def test_enter_in_the_words_field_opens_the_copy(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await open();
await type("inp-restore-words", SPOKEN);
await fire("inp-restore-words", "keydown", { key: "Enter", preventDefault() {} });
out.sent = sent("/api/restore/unlock").length;
out.card = card();
""",
    )

    assert out["sent"] == 1
    assert out["card"]["start"] is True


@needs_node
def test_a_copy_left_and_picked_again_asks_for_its_words_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
copies = () => [row(), second()];
await open();
await unlock();
const pickRow = async (index) => {
  byId("restore-copy-rows").children[index].children[0].listeners.change
    .forEach((fn) => fn());
  await settle();
};
await pickRow(1);
await pickRow(0);
out.card = card();
out.row = rows()[0].text;
""",
    )

    assert out["card"]["words"] is True
    assert out["card"]["start"] is False
    assert out["card"]["target"] is False
    assert "4827" in out["row"]


@needs_node
def test_a_start_refused_for_its_words_goes_back_to_the_field(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
started = [400, { error: "no", code: "words", ok: false, problem: "order", position: 0,
  count: 8, word: "", near: "" }];
const focused = [];
["inp-restore-words", "restore-title"]
  .forEach((id) => { byId(id).focus = () => focused.push(id); });
await open();
await unlock();
await click("btn-restore-start");
out.card = card();
out.focused = focused.slice(-1);
""",
    )

    assert out["card"]["words"] is True
    assert out["focused"] == ["inp-restore-words"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_opening_a_copy_again_after_a_failure_speaks_of_the_words(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
unlocked = { ok: true, row: real({ created: "2026-12-01T08:00:00+01:00" }) };
started = [200, failed("room", { folder: "/home/a", needed: 4096, free: 1024 })];
await open();
await unlock();
await click("btn-restore-start");
await settle();
out.failed = card();
let answer = null;
const reply = apiCall;
apiCall = async (path, ...rest) => {
  if (path !== "/api/restore/unlock") return reply(path, ...rest);
  await new Promise((resolve) => { answer = resolve; });
  return reply(path, ...rest);
};
await click("btn-restore-unlock");
out.busy = card().now;
answer();
await settle();
out.card = card();
out.closed = sent("/api/restore/close").length;
""",
    )

    words = _words(language)
    assert out["failed"]["words"] is True
    assert out["busy"] == words["step_preparing"]
    assert out["card"]["now"] == words["unlocked"]
    assert words["date_differs"].split("{")[0] in out["card"]["facts"]
    assert words["nothing_changed"] not in out["card"]["facts"]
    assert out["closed"] == 1


def test_the_words_field_has_its_own_line_for_what_is_wrong() -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    field = html.index('id="inp-restore-words"')
    line = html.index('<p id="restore-words-error" class="field-error" role="alert">')

    assert field < line < html.index('id="restore-words-hint"')
    assert 'aria-describedby="restore-words-error restore-words-hint"' in html


@needs_node
def test_typing_again_takes_the_refusal_of_the_words_away(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
unlocked = { ok: false, problem: "refused" };
await open();
await unlock();
out.said = card();
await type("inp-restore-words", SPOKEN + " x");
out.typed = card();
""",
    )

    assert out["said"]["error"] == _words("en")["unlock_refused"]
    assert (out["typed"]["error"], out["typed"]["invalid"]) == ("", "")


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_locked_copy_found_damaged_says_it_failed(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
copies = () => [row({ failed: true }), second()];
await open();
out.rows = rows().map((item) => item.text);
""",
    )

    words = _words(language)
    assert words["row_failed"] in out["rows"][0]
    assert words["row_failed"] not in out["rows"][1]


@needs_node
def test_two_undated_copies_of_one_sheet_are_told_apart(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
copies = () => [row({ created: null }),
  row({ created: null, path: "/stick/other.zip", name: "other.zip" })];
await open();
out.rows = rows().map((item) => item.text);
""",
    )

    assert "(Datacron-locked-copy.zip)" in out["rows"][0]
    assert "(other.zip)" in out["rows"][1]


@needs_node
@pytest.mark.parametrize(("state", "moved"), [("locked", True), ("ok", False)])
def test_a_locked_copy_found_with_enter_takes_the_focus_to_its_words(
    tmp_path: Path, state: str, moved: bool
) -> None:
    out = _page(
        tmp_path,
        "en",
        f"""
await open();
copies = () => [{"row()" if state == "locked" else "real()"}];
routes["/api/restore/look"] = () => [200, Object.assign(listed(),
  {{ also: {{ path: "/stick", kind: "folder", failed: false }} }})];
const focused = [];
byId("inp-restore-words").focus = () => focused.push("words");
byId("inp-restore-path").value = "/stick";
document.activeElement = byId("inp-restore-path");
await fire("inp-restore-path", "keydown", {{ key: "Enter", preventDefault() {{}} }});
await settle();
out.focused = focused;
""",
    )

    assert out["focused"] == (["words"] if moved else [])


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_damaged_locked_row_says_to_open_it_in_downloads(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
const ordinary = () => {
  const made = row({ path: "/c.zip", state: "damaged" });
  delete made.sheet;
  return made;
};
copies = () => [row({ state: "damaged" }),
  row({ path: "/b.zip", state: "damaged", unreadable: true }), ordinary()];
await open();
out.rows = rows().map((item) => item.text);
""",
    )

    words = _words(language)
    locked, unreadable, ordinary = out["rows"]
    assert words["damaged_locked"] in locked
    assert words["row_other_program"] not in locked
    assert words["row_unreadable"] in unreadable
    assert words["damaged_locked"] not in unreadable
    assert words["row_other_program"] not in unreadable
    assert words["row_damaged"] in ordinary
    assert words["row_other_program"] in ordinary
    assert words["damaged_locked"] not in ordinary


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_changed_copy_is_never_said_to_be_opened(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
copies = () => [row({ state: "damaged", not_ours: true })];
await open();
out.row = rows()[0];
""",
    )

    words = _words(language)
    text = out["row"]["text"]
    assert out["row"]["disabled"] is True
    assert words["unlock_not_ours"] in text
    for key in ("row_damaged", "damaged_locked", "row_other_program"):
        assert words[key] not in text


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_copy_the_disk_refused_is_not_advised_to_be_opened(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        r"""
started = [200, failed("damaged", { path: "/x.zip", file: "", explorer_opens: false,
  unreadable: true, locked: true })];
await open();
await unlock();
await click("btn-restore-start");
await settle();
out.card = card();
""",
    )

    words = _words(language)
    assert out["card"]["now"] == _fill(words["fail_unreadable"], path="/x.zip")
    assert words["damaged_locked"] not in out["card"]["facts"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize(
    ("reason", "params", "told"),
    [
        ("target", {"path": "/t", "online": "/x/Dropbox"}, True),
        ("target", {"path": "/t"}, True),
        ("room", {"folder": "/t", "needed": 2, "free": 1, "filled": False}, True),
        ("target", {"path": "/t", "confined": True}, False),
        ("gone", {"path": "/t"}, False),
    ],
    ids=["online", "refused", "room", "confined", "gone"],
)
def test_a_hidden_folder_field_is_said_to_come_back_with_the_words(
    tmp_path: Path, language: str, reason: str, params: dict[str, Any], told: bool
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
const ended = failed({json.dumps(reason)}, {json.dumps(params)});
routes["/api/restore/look"] = () => [200, Object.assign(listed(), {{ job: ended }})];
await open();
await settle();
out.hidden = card();
""",
    )
    words = _words(language)
    facts = out["hidden"]["facts"].split("\n")

    assert out["hidden"]["target"] is False
    expected = [words["target_after_words"]] if told else []
    assert facts == [*expected, words["nothing_changed"]]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_shown_folder_field_needs_no_word_on_how_to_get_it(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
copies = () => [real()];
const ended = failed("target", { path: "/t" });
routes["/api/restore/look"] = () => [200, Object.assign(listed(), { job: ended })];
await open();
await settle();
out.card = card();
""",
    )

    assert out["card"]["target"] is True
    assert out["card"]["facts"] == _words(language)["nothing_changed"]
