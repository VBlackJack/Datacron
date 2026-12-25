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
"""What the restore block does with each gesture: the row checked is the one that starts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from .test_audit_20261221_companion import needs_node
from .test_companion_restore_page import _fill, _page, _words

# The looks answer by the text asked for, and only when the scenario lets them. The focus
# is followed, and the events carry what a browser puts in them.
_GESTURES = r"""
const answers = {};
routes["/api/restore/look"] = (body) => [200, copy(answers[(body || {}).also || ""])];
const realCall = apiCall;
let holding = false;
let waiting = [];
apiCall = async (...args) => {
  if (holding && args[0] === "/api/restore/look") {
    await new Promise((resolve) => waiting.push(resolve));
  }
  return realCall(...args);
};
const hold = () => { holding = true; };
const free = async () => {
  holding = false;
  waiting.splice(0).forEach((resolve) => resolve());
  await settle();
};
const focusable = (el) => {
  el.focus = () => { document.activeElement = el; };
  return el;
};
["btn-restore-start", "restore-now", "restore-title", "inp-restore-target",
  "inp-restore-path"].forEach((id) => focusable(byId(id)));
const make = document.createElement;
document.createElement = (tag) => focusable(make(tag));
const ev = (more) => Object.assign({ preventDefault() { this.stopped = true; } }, more || {});
const send = async (el, name, event) => {
  (el.listeners[name] || []).forEach((fn) => fn(event));
  await settle();
};
// A release with no click ends at once, except where a test says otherwise.
RESTORE_CLICK_MS = 1;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const restoreCard = byId("restore-card");
// The window hears a click first, then the control under it.
const clickAfterRelease = async (el, seen) => {
  if (windowListeners.click) windowListeners.click(ev({ button: 0 }));
  if (seen) seen();
  if (el) (el.listeners.click || []).forEach((fn) => fn(ev({ detail: 1 })));
  await settle();
};
const write = (value) => {
  byId("inp-restore-path").value = value;
  return send(byId("inp-restore-path"), "input");
};
const enter = (more) => send(byId("inp-restore-path"), "keydown",
  ev(Object.assign({ key: "Enter" }, more || {})));
const press = async (event) => {
  if (!byId("btn-restore-start").disabled) await send(byId("btn-restore-start"), "click", event);
};
const radio = (index) => byId("restore-copy-rows").children[index].children[0];
const pick = async (index) => {
  const already = radio(index).checked;
  radio(index).checked = true;
  await send(radio(index), "click");
  if (!already) await send(radio(index), "change");
};
const marked = () => rows().map((line) => line.checked);
const starts = () => sent("/api/restore/start").map((body) => body.archive);
const looked = () => sent("/api/restore/look").map((body) => body.also || "");
const line = () => said("restore-now");
const NEW = "/stick/Datacron 1/Datacron-copy.zip";
answers[""] = listed([row(), older()]);
answers["/good.zip"] = listed([row(), older(), row({ path: "/good.zip" })],
  { chosen: "/good.zip", also: { path: "/good.zip", kind: "file" } });
answers["/two"] = listed([row(), older()], { also: { path: "/two", kind: "folder" } });
answers["/none"] = listed([row(), older()], { chosen: null,
  also: { path: "/none", kind: "folder" } });
answers["/nowhere"] = listed([row(), older()], { chosen: null,
  also: { path: "/nowhere", kind: "missing" } });
"""


def _run(tmp_path: Path, scenario: str, language: str = "en") -> dict[str, Any]:
    return _page(tmp_path, language, _GESTURES + scenario)


def _named(out: dict[str, Any], key: str = "start") -> str:
    """The sentence that names the checked copy, without the copy it names."""
    words = _words("en")
    head, tail = _fill(words["checked_now"], button=words[key]).split("{copy}")
    assert out["line"].startswith(head), out["line"]
    assert out["line"].endswith(tail), out["line"]
    return str(out["line"])[len(head) : -len(tail)]


@needs_node
def test_a_the_row_checked_at_the_press_is_the_one_that_starts(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await pick(1);
progress = [job()];
await press(ev({ detail: 1 }));
out.started = starts();
progress = [done()];
await settle();
""",
    )

    assert out["started"] == ["/disk/Datacron Backups/d.zip"]


@needs_node
def test_a_a_double_click_and_a_repeated_key_are_not_a_press(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await press(ev({ detail: 2 }));
out.double = starts();
const repeated = ev({ key: "Enter", repeat: true });
await send(byId("btn-restore-start"), "keydown", repeated);
out.repeated = Boolean(repeated.stopped);
const tab = ev({ key: "Tab", repeat: true });
await send(byId("btn-restore-start"), "keydown", tab);
out.tab = Boolean(tab.stopped);
await send(byId("btn-restore-close"), "click", ev({ detail: 2 }));
out.open = shown("restore-view");
await enter({ repeat: true });
out.looks = looked().length;
""",
    )

    assert (out["double"], out["repeated"], out["tab"]) == ([], True, False)
    assert (out["open"], out["looks"]) == (True, 1)


@needs_node
def test_b_leaving_the_field_looks_at_nothing_and_enter_does(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await write("/two");
await send(byId("inp-restore-path"), "change");
await send(byId("inp-restore-path"), "blur");
out.left = looked();
await enter();
await enter();
out.entered = looked();
""",
    )

    assert out["left"] == [""]
    assert out["entered"] == ["", "/two", "/two"]


@needs_node
def test_b_after_a_look_that_failed_the_press_looks_again(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
const answer = routes["/api/restore/look"];
routes["/api/restore/look"] = () => [500, { error: "no" }];
await write("/good.zip");
await enter();
out.failed = [marked(), start().enabled];
routes["/api/restore/look"] = answer;
await press();
out.again = [looked(), starts(), marked()];
""",
    )

    assert out["failed"] == [[False, False], True]
    assert out["again"] == [["", "/good.zip", "/good.zip"], [], [False, False, True]]


@needs_node
def test_b_a_restore_closed_elsewhere_looks_again(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
progress = [done()];
await restore();
await settle();
progress = [{ status: "none" }];
STATE.restore = { job: null };
await click("btn-global-refresh");
await settle();
out.later = [screen().title, looked().length, marked()];
""",
    )

    assert out["later"] == [_words("en")["choose_title"], 2, [True, False]]


@needs_node
def test_c_the_press_that_looks_starts_nothing_and_names_the_copy(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await write("/good.zip");
await press();
out.line = line();
out.state = [starts(), marked()];
await pick(1);
out.picked = line();
await press();
out.started = starts();
""",
    )

    assert out["state"] == [[], [False, False, True]]
    assert "BACKUP (H:)" in _named(out)
    assert out["picked"] == _fill(_words("en")["found_chosen_other"], count=3)
    assert out["started"] == ["/disk/Datacron Backups/d.zip"]


@needs_node
def test_c_an_emptied_field_and_a_folder_wait_for_a_second_press(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await write("/two");
await press();
out.folder = [starts(), marked()];
out.line = line();
await write("");
await press();
out.emptied = [starts(), marked(), line()];
""",
    )

    assert out["folder"] == [[], [True, False]]
    _named(out)
    assert out["emptied"][:2] == [[], [True, False]]
    assert out["emptied"][2] == out["line"]


@needs_node
def test_c_another_row_checked_by_an_answer_is_named(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
answers[""] = listed([older()]);
await open();
answers[""] = listed([row(), older()]);
await click("btn-restore-again");
out.line = line();
await write("/x");
out.typed = line();
""",
    )

    assert "BACKUP (H:)" in _named(out)
    assert out["typed"] == _fill(_words("en")["field_changed"], button=_words("en")["start"])


@needs_node
def test_c_the_focus_of_the_button_goes_to_the_line_and_back(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
const at = () => document.activeElement && document.activeElement.id;
await open();
await write("/good.zip");
document.activeElement = byId("btn-restore-start");
hold();
await press();
out.during = at();
await free();
out.after = at();
await write("/none");
document.activeElement = byId("btn-restore-start");
await press();
out.none = at();
""",
    )

    assert (out["during"], out["after"]) == ("restore-now", "btn-restore-start")
    assert out["none"] == "restore-title"


@needs_node
def test_d_a_look_for_a_new_text_checks_no_row(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
hold();
await write("/good.zip");
await enter();
out.looking = [marked(), start().enabled, line()];
await write("/two");
out.typed = [start().enabled, line()];
await press();
await free();
out.replaced = [looked(), marked(), starts()];
""",
    )
    words = _words("en")

    assert out["looking"] == [[False, False], False, words["looking"]]
    assert out["typed"] == [True, _fill(words["field_changed"], button=words["start"])]
    assert out["replaced"] == [["", "/good.zip", "/two"], [True, False], []]


@needs_node
def test_d_a_press_during_a_look_for_the_same_text_starts_at_once(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
hold();
await click("btn-restore-again");
out.looking = [marked(), start().enabled, line()];
progress = [job()];
await press();
out.started = starts();
await free();
out.later = screen().title;
progress = [done()];
await settle();
""",
    )
    words = _words("en")

    assert out["looking"] == [[True, False], True, words["looking"]]
    assert out["started"] == ["/stick/Datacron 1/Datacron-copy.zip"]
    assert out["later"] == words["running_title"]


@needs_node
def test_d2_the_failure_stays_while_datacron_looks(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
started = failed("gone", { path: "/c.zip" });
await open();
hold();
await press();
out.during = [line(), screen().facts, shown("restore-form"), shown("btn-restore-start")];
await free();
out.after = [screen().facts, shown("restore-form"), shown("btn-restore-start")];
""",
    )
    words = _words("en")
    failure = _fill(words["fail_gone"], path="/c.zip")

    assert out["during"] == [
        failure,
        words["nothing_changed"] + "\n" + words["looking"],
        False,
        False,
    ]
    assert out["after"] == [words["nothing_changed"], True, True]


@needs_node
def test_e_the_row_picked_by_hand_stays_checked(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await write("/two");
await enter();
await pick(1);
await click("btn-restore-again");
out.again = marked();
started = failed("target", { path: "/t" }, { archive: "/disk/Datacron Backups/d.zip" });
await press();
await settle();
out.failed = marked();
await write("/good.zip");
await enter();
out.forgotten = marked();
""",
    )

    assert out["again"] == [False, True]
    assert out["failed"] == [False, True]
    assert out["forgotten"] == [False, False, True]


@needs_node
def test_e_a_picked_copy_that_left_checks_no_other(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await pick(1);
answers[""] = listed([row()]);
await click("btn-restore-again");
out.gone = [marked(), start().enabled, screen().error];
answers[""] = listed([row(), older()]);
await click("btn-restore-again");
out.back = marked();
""",
    )

    words = _words("en")
    assert out["gone"] == [[False], False, words["chosen_gone"]]
    assert "Nothing" not in words["chosen_gone"]
    assert "rien" not in _words("fr")["chosen_gone"].lower()
    assert out["back"] == [False, True]


@needs_node
def test_e_a_disk_that_has_not_answered_checks_nothing(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
answers["/sleep"] = listed([row()], { looking: true, also: null });
await open();
await write("/sleep");
await enter();
out.slow = [marked(), start().enabled, screen().error];
""",
    )

    assert out["slow"] == [[False], False, _words("en")["slow"]]


@needs_node
def test_e2_a_later_look_never_replaces_the_list_with_an_unused_restore(
    tmp_path: Path,
) -> None:
    out = _run(
        tmp_path,
        """
await open();
answers["/good.zip"].waiting = { folder: "/t", vault: "/t/notes", memory: null };
await write("/good.zip");
await press();
out.screen = [screen().title, shown("btn-restore-use"), shown("btn-restore-start")];
""",
    )

    assert out["screen"] == [_words("en")["choose_title"], False, True]


@needs_node
def test_f_the_checked_row_picked_again_answers_the_text_of_the_field(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await write("/nowhere");
await pick(0);
out.picked = [byId("inp-restore-path").value, screen().error, line()];
progress = [job()];
await press();
out.started = [starts(), looked()];
progress = [done()];
await settle();
""",
    )

    assert out["picked"] == ["/nowhere", "", _fill(_words("en")["found_chosen_other"], count=2)]
    assert out["started"] == [["/stick/Datacron 1/Datacron-copy.zip"], [""]]


@needs_node
def test_g_typing_keeps_the_row_and_hides_the_former_sentence(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await write("/nowhere");
await enter();
out.wrong = screen().error;
await write("/nowher");
out.typed = [screen().error, line()];
await pick(1);
await write("/other");
out.row = marked();
answers[""] = listed([]);
await write("");
await enter();
await write("/x");
out.empty = line();
""",
    )
    words = _words("en")
    changed = _fill(words["field_changed"], button=words["start"])

    assert out["wrong"] == _fill(words["also_missing"], path="/nowhere")
    assert out["typed"] == ["", changed]
    assert out["row"] == [False, True]
    assert out["empty"] == changed
    assert words["also_missing"].endswith("then choose Look again.")
    assert words["also_empty"].endswith("then choose Look again.")


@needs_node
def test_h_an_answer_waits_for_the_release(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
answers[""] = listed([older()]);
await open();
answers[""] = listed([row(), older()]);
const card = byId("restore-card");
for (const [down, up, event] of [["pointerdown", "pointerup", ev({ button: 0 })],
  ["pointerdown", "pointercancel", ev({ button: 0 })],
  ["keydown", "keyup", ev({ type: "keydown", key: " " })]]) {
  const before = rows().length;
  await send(card, down, event);
  await click("btn-restore-again");
  out[up] = [rows().length === before];
  windowListeners[up](ev({ button: 0, key: " " }));
  await settle();
  out[up].push(rows().length);
  answers[""] = listed(rows().length === 2 ? [older()] : [row(), older()]);
}
""",
    )

    assert out["pointerup"] == [True, 2]
    assert out["pointercancel"] == [True, 1]
    assert out["keyup"] == [True, 2]


@needs_node
def test_h_a_release_that_never_comes_is_not_waited_for_and_a_dropped_answer_stays_dropped(
    tmp_path: Path,
) -> None:
    out = _run(
        tmp_path,
        """
RESTORE_HOLD_MS = 200;
await open();
await send(byId("restore-card"), "pointerdown", ev({ button: 0 }));
await write("/good.zip");
await enter();
out.held = rows().length;
await new Promise((resolve) => setTimeout(resolve, 220));
out.later = rows().length;
await send(byId("restore-card"), "pointerdown", ev({ button: 0 }));
await write("/two");
await enter();
await pick(1);
windowListeners.pointerup(ev({ button: 0 }));
await settle();
out.dropped = [rows().length, marked()];
""",
    )

    assert (out["held"], out["later"]) == (2, 3)
    assert out["dropped"] == [3, [False, True, False]]


@needs_node
@pytest.mark.parametrize("pointer", ["mouse", "touch"])
def test_h_an_answer_is_drawn_after_the_click_has_been_delivered(
    tmp_path: Path, pointer: str
) -> None:
    out = _run(
        tmp_path,
        """
RESTORE_CLICK_MS = 500;
const pointer = ev({ button: 0, pointerType: "POINTER" });
answers[""] = listed([older()]);
await open();
answers[""] = listed([row(), older()]);
hold();
await click("btn-restore-again");
await send(restoreCard, "pointerdown", pointer);
await free();
out.held = rows().length;
windowListeners.pointerup(pointer);
// A finger: the click comes some milliseconds after the release.
await sleep(10);
out.released = rows().length;
await clickAfterRelease(null, () => { out.delivered = rows().length; });
out.after = rows().length;
""".replace("POINTER", pointer),
    )

    assert (out["held"], out["released"], out["delivered"], out["after"]) == (1, 1, 1, 2)


@needs_node
def test_h_a_release_with_no_click_is_waited_for_a_short_time_only(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
RESTORE_CLICK_MS = 100;
answers[""] = listed([older()]);
await open();
const lookWhileHeld = async (copies) => {
  answers[""] = listed(copies);
  hold();
  await click("btn-restore-again");
  await send(restoreCard, "pointerdown", ev({ button: 0 }));
  await free();
};
await lookWhileHeld([row(), older()]);
windowListeners.pointerup(ev({ button: 0 }));
await sleep(10);
out.soon = rows().length;
await sleep(150);
out.later = rows().length;
await lookWhileHeld([older()]);
windowListeners.pointercancel(ev({ button: 0 }));
await sleep(10);
out.cancelled = rows().length;
// Pressed again before the click came: the answer waits for this press too.
await lookWhileHeld([row(), older()]);
windowListeners.pointerup(ev({ button: 0 }));
await send(restoreCard, "pointerdown", ev({ button: 0 }));
await sleep(150);
out.again = rows().length;
windowListeners.pointerup(ev({ button: 0 }));
await clickAfterRelease(null);
out.end = rows().length;
""",
    )

    assert (out["soon"], out["later"]) == (1, 2)
    assert out["cancelled"] == 1
    assert (out["again"], out["end"]) == (1, 2)


@needs_node
def test_h_an_erased_folder_comes_back_after_the_click(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
RESTORE_CLICK_MS = 500;
const target = byId("inp-restore-target");
const leave = async () => {
  target.value = "";
  await send(target, "input");
  await send(restoreCard, "pointerdown", ev({ button: 0 }));
  document.activeElement = null;
  await send(target, "blur");
};
const release = async () => {
  windowListeners.pointerup(ev({ button: 0 }));
  await sleep(10);
};
await open();
await leave();
out.held = target.value;
await release();
await clickAfterRelease(null, () => { out.delivered = target.value; });
out.after = target.value;
await leave();
target.focus();
await release();
await clickAfterRelease(null);
out.focused = target.value;
""",
    )

    assert (out["held"], out["delivered"], out["after"]) == ("", "", "/home/a/Datacron")
    assert out["focused"] == ""


@needs_node
@pytest.mark.parametrize("pointer", ["mouse", "touch"])
def test_h_the_redraw_of_a_running_restore_keeps_the_click_on_cancel(
    tmp_path: Path, pointer: str
) -> None:
    out = _run(
        tmp_path,
        """
RESTORE_CLICK_MS = 500;
const pointer = ev({ button: 0, pointerType: "POINTER" });
await open();
progress = [job()];
await press();
await send(restoreCard, "pointerdown", pointer);
const before = line();
progress = [job({ step: "writing" })];
await settle();
windowListeners.pointerup(pointer);
await sleep(10);
out.held = line() === before;
await clickAfterRelease(byId("btn-restore-stop"), () => { out.delivered = line() === before; });
out.cancelled = sent("/api/restore/cancel").length;
out.redrawn = line() !== before;
progress = [done()];
await settle();
""".replace("POINTER", pointer),
    )

    assert (out["held"], out["delivered"], out["redrawn"]) == (True, True, True)
    assert out["cancelled"] == 1


@needs_node
def test_h_the_redraw_of_a_running_emergency_copy_waits_too(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
RESTORE_CLICK_MS = 500;
const running = (step) => ({ kind: "copy", status: "running", step: step, done: 0,
  total: 0, files: 0, seconds_left: null, stalled_seconds: 0, can_stop: true,
  stopping: false, disk: "E:/", disk_label: "USB stick (E:)", folder: "Datacron 1" });
let step = "preparing";
routes["/api/emergency/progress"] = () => [200, running(step)];
adoptEmergencyJob(running(step));
await settle();
const before = said("emergency-now");
await send(byId("emergency-card"), "pointerdown", ev({ button: 0 }));
step = "writing";
await settle();
windowListeners.pointerup(ev({ button: 0 }));
await sleep(10);
out.held = said("emergency-now") === before;
await clickAfterRelease(null);
out.redrawn = said("emergency-now") !== before;
routes["/api/emergency/progress"] = () => [200, { status: "none" }];
await settle();
""",
    )

    assert (out["held"], out["redrawn"]) == (True, True)


@needs_node
def test_h_the_focus_goes_back_to_the_row_or_to_the_title(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
const at = () => document.activeElement.value || document.activeElement.id;
await open();
const lookAgain = async (copies) => {
  answers[""] = listed(copies);
  hold();
  await click("btn-restore-again");
  radio(1).focus();
  await free();
  return at();
};
out.back = await lookAgain([row({ missing: 1 }), older()]);
out.gone = await lookAgain([row()]);
""",
    )

    assert out["back"] == "/disk/Datacron Backups/d.zip"
    assert out["gone"] == "restore-title"


@needs_node
def test_i_a_damaged_row_is_unchecked_wherever_the_restore_was_started(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
await open();
await pick(0);
STATE.restore = { job: failed("damaged", { path: NEW, file: "", explorer_opens: true,
  unreadable: false }) };
await click("btn-global-refresh");
await settle();
out.shown = [marked(), start().enabled, line()];
await pick(0);
await click("btn-global-refresh");
out.again = marked();
""",
    )

    assert out["shown"][:2] == [[False, False], False]
    assert out["again"] == [True, False]


@needs_node
def test_j_an_empty_new_folder_starts_nothing_and_says_so(tmp_path: Path) -> None:
    out = _run(
        tmp_path,
        """
const target = byId("inp-restore-target");
const erase = async () => { target.value = ""; await send(target, "input"); };
await open();
target.focus();
await erase();
out.enabled = start().enabled;
document.activeElement = null;
await press();
out.said = [starts(), screen().error, document.activeElement === target];
document.activeElement = null;
await send(target, "blur");
out.back = [target.value, screen().error];
await erase();
await write("/good.zip");
await press();
out.looked = [looked(), starts(), marked()];
const guard = ev();
await send(byId("btn-restore-start"), "mousedown", guard);
out.guard = Boolean(guard.stopped);
""",
    )

    words = _words("en")
    assert out["enabled"] is True
    assert out["said"] == [[], words["target_empty"], True]
    assert out["back"] == ["/home/a/Datacron", ""]
    assert out["looked"] == [["", "/good.zip"], [], [False, False, True]]
    assert out["guard"] is True


# Every order of up to four gestures, with looks that answer at once or one gesture later.
_TABLE = r"""
// Nothing here starts a timer: a turn of node would let the simulated clock go to the next one.
const tick = () => new Promise((resolve) => setImmediate(resolve));
// Dates are formatted at every drawing and cost most of the time.
formatWhen = (value) => String(value);
routes["/api/restore/start"] = () => [500, { error: "refused" }];
routes["/api/restore/close"] = () => [200, { status: "none" }];
const run = async (el, name, event) => {
  (el.listeners[name] || []).forEach((fn) => fn(event));
  await tick();
};
const text = (value) => {
  byId("inp-restore-path").value = value;
  return run(byId("inp-restore-path"), "input");
};
const onScreen = () => rows().filter((one) => one.checked).length ?
  radio(rows().findIndex((one) => one.checked)).value : null;
const wrong = [];
let begun = 0;
const pressed = async (order) => {
  RESTORE.error = "";
  renderRestore();
  const button = byId("btn-restore-start");
  const offered = shown("btn-restore-start") && !button.disabled;
  const checked = onScreen();
  const before = starts().length;
  if (offered) await run(button, "click");
  const after = starts();
  if (after.length > before) {
    begun += 1;
    if (after[after.length - 1] !== checked) wrong.push([order, "started", checked, after]);
  } else if (!said("restore-now") && !said("restore-error")) {
    wrong.push([order, "silent", checked]);
  }
};
const GESTURES = {
  good: () => text("/good.zip"), two: () => text("/two"), none: () => text("/none"),
  empty: () => text(""),
  enter: () => run(byId("inp-restore-path"), "keydown", ev({ key: "Enter" })),
  older: async () => {
    const at = rows().findIndex((one) => one.text.includes("Datacron Backups"));
    if (at < 0 || rows()[at].disabled) return;
    radio(at).checked = true;
    await run(radio(at), "click");
    await run(radio(at), "change");
  },
  again: async () => {
    if (shown("btn-restore-again")) await run(byId("btn-restore-again"), "click");
  },
  press: null
};
const names = Object.keys(GESTURES);
let orders = [[]];
let count = 0;
for (let length = 1; length <= 4; length += 1) {
  orders = orders.flatMap((order) => names.map((name) => order.concat(name)));
  for (const order of orders) {
    for (const later of [false, true]) {
      count += 1;
      const label = order.join(" ") + (later ? " (later)" : "");
      await run(byId("btn-restore-close"), "click");
      calls.length = 0;
      holding = later;
      await run(byId("btn-restore-open"), "click");
      for (const name of order) {
        const due = waiting.splice(0);
        if (name === "press") await pressed(label);
        else await GESTURES[name]();
        due.forEach((resolve) => resolve());
        await tick();
      }
      holding = false;
      waiting.splice(0).forEach((resolve) => resolve());
      await tick();
      // Nothing is left to answer: one more press starts or says why not.
      await pressed(label + " then press");
    }
  }
}
out.count = count;
out.begun = begun;
out.wrong = wrong.slice(0, 5);
"""


@needs_node
def test_every_order_of_four_gestures_starts_the_checked_row_or_says_why(tmp_path: Path) -> None:
    out = _run(tmp_path, _TABLE)

    assert out["count"] == 2 * (8 + 8**2 + 8**3 + 8**4)
    assert out["wrong"] == []
    # The table is not passed by a button that never starts anything.
    assert out["begun"] > out["count"] // 2
