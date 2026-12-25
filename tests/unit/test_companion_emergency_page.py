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
"""The page side of the emergency copy: each state of its card, in both languages."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from datacron.backup.emergency import INSTALLER_NAME, README_NAME
from datacron.companion.api import _COMPANION_I18N_SECTIONS, companion_i18n_bundle
from datacron.companion.ui import render_companion_html

from .test_audit_20261221_companion import _run_page, needs_node

_LANGUAGES = ("en", "fr")
# Failed answers in a row before the page gives up (EMERGENCY_LOST_AFTER in the page).
_LOST_AFTER = 5
_LOCALES = Path(__file__).resolve().parents[2] / "src" / "datacron" / "i18n" / "locales"
# Dashes, curly quotes, the one-character ellipsis and French guillemets.
_TYPOGRAPHIC = "[\u2013\u2014\u2018\u2019\u201c\u201d\u2026\u00ab\u00bb\u0153\u00e6]"

# A stick, a disk perhaps inside the computer, the answers of the routes, and helpers.
_SETUP = r"""
EMERGENCY_POLL_MS = 1;
BACKUP_POLL_MS = 1;
const stick = (more) => Object.assign({ id: "E:/", label: "USB stick (E:)", name: "",
  letter: "E:", system: "FAT32", free: 8 * 1024 ** 3, removable: true, refused: "" },
more || {});
const other = (more) => stick(Object.assign({ id: "H:/", label: "SAVE (H:)", name: "SAVE",
  letter: "H:", system: "NTFS" }, more || {}));
const listed = (disks, more) => {
  const takeable = disks.filter((d) => d.removable && !d.refused);
  return Object.assign({ blocked: "", message: "",
    folders: [{ path: "C:/Notes", missing: false }], not_copied: [], disks: disks,
    chosen: takeable.length === 1 ? takeable[0].id : null, looking: false, job: null },
  more || {});
};
const measured = (more) => Object.assign({ measured: true, files: 40, bytes: 2048,
  minutes: null, temp: { folder: "C:/Temp", free: 10 ** 9, needed: 4096, short: false },
  installer: true, disks: [] }, more || {});
const job = (more) => Object.assign({ kind: "copy", status: "running", step: "preparing",
  done: 0, total: 0, files: 0, seconds_left: null, stalled_seconds: 0, can_stop: true,
  stopping: false, disk: "E:/", disk_label: "USB stick (E:)",
  folder: "Datacron 2026-12-24 16h05" }, more || {});
const done = (more) => job(Object.assign({ status: "done", step: "finishing",
  can_stop: false, archive: "Datacron-copy.zip", plain: false, checked: true,
  unlocked: false, installer: true, text: true, size: 2048, copied_files: 40,
  missing: [], missing_total: 0, outside: [], detail: "" }, more || {}));
let disks = [listed([stick()])];
let progress = [];
routes["/api/emergency/disks"] = () => [200, disks.length > 1 ? disks.shift() : disks[0]];
routes["/api/emergency/measure"] = () => [200, measured()];
routes["/api/emergency/start"] = () => [200, job()];
routes["/api/emergency/progress"] = () => [200,
  progress.length > 1 ? progress.shift() : progress[0]];
routes["/api/emergency/cancel"] = () => [200, job({ stopping: true })];
routes["/api/emergency/close"] = () => [200, { status: "none" }];
const said = (id) => byId(id).textContent;
const shown = (id) => !byId(id).hidden;
const sent = (path) => calls.filter((c) => c[0] === path).map((c) => c[1]);
const pick = async (index) => {
  byId("emergency-disk-rows").children[index].children[0].listeners.change
    .forEach((fn) => fn());
  await settle();
};
const radios = () => byId("emergency-disk-rows").children.map((label) => ({
  text: label.children[1].textContent, checked: label.children[0].checked,
  disabled: label.children[0].disabled }));
const screen = () => ({ now: said("emergency-now"), facts: said("emergency-facts"),
  start: shown("btn-emergency-start") && !byId("btn-emergency-start").disabled });
const copying = async () => {
  await click("btn-emergency-open");
  await click("btn-emergency-start");
};
"""


def _words(language: str) -> dict[str, str]:
    return companion_i18n_bundle(language)["emergency"]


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


def test_the_card_is_in_the_page_before_any_state_and_is_named_for_a_screen_reader() -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    card = html[html.index('id="emergency-card"') : html.index('id="locked-card"')]

    assert '<div class="card" id="emergency-card">' in html
    assert 'aria-controls="emergency-view" data-i18n="emergency.open"' in card
    assert 'id="emergency-now" class="verdict" role="status" tabindex="-1"' in card
    assert 'id="emergency-stalled" role="status"' in card
    assert 'id="emergency-error" class="field-error" role="alert"' in card
    assert 'aria-labelledby="emergency-now"' in card
    assert '<legend data-i18n="emergency.disks_legend">' in card
    # The numbers move every second: they are never announced.
    assert '<p id="emergency-amount" hidden></p>' in card
    buttons = re.findall(r"<button[^>]*>", card)
    assert len(buttons) == 7
    # No other action of the panel disables them.
    assert all('data-always="1"' in button for button in buttons)
    # Nothing of the card has a width that 400 px cannot hold.
    css = html[html.index("#emergency-card {") : html.index("#emergency-title:focus-visible")]
    assert not re.search(r"width: \d+px", css)
    assert "#emergency-card { overflow-wrap: anywhere; }" in css


def test_every_text_of_the_card_reaches_the_page_in_both_languages() -> None:
    listed = dict(_COMPANION_I18N_SECTIONS)["emergency"]
    english, french = (
        json.loads((_LOCALES / f"{language}.json").read_text("utf-8"))["companion"]["emergency"]
        for language in _LANGUAGES
    )

    assert list(listed) == list(english) == list(french)
    for key, text in english.items():
        assert set(re.findall(r"\{(\w+)\}", text)) == set(re.findall(r"\{(\w+)\}", french[key]))
        assert not re.search(_TYPOGRAPHIC, french[key]), key
        for word in ("archive", "vault", "manifest", " git"):
            assert word not in f"{text} {french[key]}".lower(), key


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_guide_names_the_controls_as_the_card_does(language: str) -> None:
    guide = (_LOCALES.parents[3] / "docs" / language / "backup-and-transfer.md").read_text("utf-8")
    words = _words(language)

    for key in ("title", "open", "disks_legend", "start"):
        assert f"**{words[key]}**" in guide, key
    assert README_NAME in guide


def test_the_installer_keeps_a_copy_of_itself_where_the_copy_looks_for_it() -> None:
    script = _LOCALES.parents[3] / "packaging" / "windows" / "datacron-installer.iss"
    lines = script.read_text("utf-8").split("\n")
    (kept,) = [line for line in lines if line.startswith('Source: "{srcexe}"')]

    assert f'DestDir: "{{app}}"; DestName: "{INSTALLER_NAME}"' in kept
    assert "external" in kept
    assert "Check: InstallerRunsFromElsewhere" in kept
    assert any(line.startswith("function InstallerRunsFromElsewhere") for line in lines)


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_with_no_disk_the_card_says_what_to_do(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
disks = [listed([])];
await click("btn-emergency-open");
out.screen = screen();
out.buttons = [shown("btn-emergency-open"), shown("btn-emergency-start"),
  shown("btn-emergency-again"), shown("btn-emergency-close")];
disks = [listed([stick()])];
await click("btn-emergency-again");
out.after = screen();
await click("btn-emergency-close");
out.closed = [shown("btn-emergency-open"), shown("emergency-view")];
""",
    )
    words = _words(language)

    assert out["screen"]["now"] == words["none"]
    assert out["screen"]["facts"] == words["none_hint"]
    assert out["screen"]["start"] is False
    assert out["buttons"] == [False, False, True, True]
    assert out["after"]["start"] is True
    assert out["closed"] == [True, False]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_one_disk_is_chosen_and_a_small_copy_stays_small(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
out.focus = [];
byId("emergency-title").focus = () => out.focus.push("title");
byId("emergency-now").focus = () => out.focus.push("now");
progress = [job()];
await click("btn-emergency-open");
out.title = said("emergency-title");
out.radios = radios();
out.screen = screen();
await click("btn-emergency-start");
out.sent = sent("/api/emergency/start");
progress = [done()];
await settle();
""",
    )
    words = _words(language)

    assert out["title"] == words["choose_title"]
    assert [(row["checked"], row["disabled"]) for row in out["radios"]] == [(True, False)]
    assert "USB stick (E:)" in out["radios"][0]["text"]
    facts = out["screen"]["facts"].split("\n")
    assert facts[0] == words["what"]
    assert words["open_to_all"] in facts
    assert words["password"] in facts
    assert out["screen"]["start"] is True
    # One folder, under a minute, room everywhere: nothing of that is said.
    for key in ("two_folders", "duration", "duration_about", "temp_short", "not_copied"):
        start = words[key].split("{")[0]
        assert not [fact for fact in facts if fact.startswith(start)], key
    assert out["sent"] == [{"disk": "E:/"}]
    assert out["focus"] == ["title", "now"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_with_several_disks_the_person_chooses_and_reads_what_is_true_of_it(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
disks = [listed([stick(), other(), other({ id: "D:/", letter: "D:", label: "Data (D:)",
  removable: false }), other({ id: "C:/", removable: false, refused: "vault" })],
  { folders: [{ path: "C:/Notes", missing: false }, { path: "C:/Memory", missing: false }],
    not_copied: ["C:/Reference"] })];
routes["/api/emergency/measure"] = () => [200, measured({ files: 25000,
  bytes: 3 * 1024 ** 3, minutes: [3, 14],
  temp: { folder: "C:/Temp", free: 1024, needed: 6 * 1024 ** 3, short: true },
  disks: [{ id: "E:/", may_not_fit: "fat32", usual: null },
    { id: "H:/", may_not_fit: "", usual: { date: "2026-12-21T10:00:00+01:00",
      age_days: 3, name: "x.zip", folder: "H:/Datacron Backups",
      opens_in_explorer: true } }] })];
await click("btn-emergency-open");
out.radios = radios();
out.before = screen();
await pick(1);
out.chosen = screen();
out.radio = radios()[1].checked;
await pick(0);
out.stick = screen();
progress = [done()];
await click("btn-emergency-start");
out.sent = sent("/api/emergency/start");
""",
    )
    words = _words(language)

    assert len(out["radios"]) == 3, "a disk inside that cannot receive is not listed"
    assert not any(row["checked"] for row in out["radios"])
    inside = words["disk_inside"].replace("{row}", "")
    assert inside in out["radios"][2]["text"]
    assert inside not in out["radios"][0]["text"]
    assert out["before"]["start"] is False
    before = out["before"]["facts"]
    assert words["two_folders"].replace("{folders}", "C:/Notes, C:/Memory") in before
    assert words["not_copied"].replace("{folders}", "C:/Reference") in before
    assert words["duration"].replace("{low}", "3").replace("{high}", "14") in before
    assert words["temp_short"].split("{")[0] in before
    assert words["may_fat32"] not in before
    assert (out["chosen"]["start"], out["radio"]) == (True, True)
    assert words["usual_take"] in out["chosen"]["facts"]
    assert words["may_fat32"] in out["stick"]["facts"]
    assert words["usual_take"] not in out["stick"]["facts"]
    assert out["sent"] == [{"disk": "E:/"}]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_slow_disk_or_a_slow_measure_never_holds_the_start(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
const real = apiCall;
apiCall = (path, ...rest) => path === "/api/emergency/measure"
  ? new Promise(() => {}) : real(path, ...rest);
EMERGENCY_POLL_MS = 100;
disks = [listed([], { looking: true }), listed([stick()])];
await click("btn-emergency-open");
out.looking = screen();
await new Promise((resolve) => setTimeout(resolve, 200));
out.found = screen();
out.asked = sent("/api/emergency/disks").length;
""",
    )
    words = _words(language)

    assert out["looking"] == {"now": words["looking"], "facts": "", "start": False}
    assert out["found"]["start"] is True
    assert words["measuring"] in out["found"]["facts"]
    assert out["asked"] == 2


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_while_it_copies_the_step_is_said_and_the_numbers_stay_quiet(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
const running = () => ({ now: said("emergency-now"), amount: said("emergency-amount"),
  stalled: said("emergency-stalled"), facts: said("emergency-facts"),
  bar: [byId("emergency-bar").getAttribute("value"),
    byId("emergency-bar").getAttribute("max"), shown("emergency-bar")],
  buttons: ["open", "start", "stop", "close", "retry", "again"]
    .map((name) => shown("btn-emergency-" + name)) });
progress = [job({ files: 12 })];
await copying();
out.gathering = running();
out.title = shown("emergency-title");
progress = [job({ step: "writing", done: 1024, total: 4096, seconds_left: 150 })];
await settle();
out.writing = running();
progress = [job({ step: "checking", done: 1024, total: 4096, seconds_left: 20,
  stalled_seconds: 45 })];
await settle();
out.stalled = running();
progress = [done()];
await settle();
""",
    )
    words = _words(language)
    gathering, writing, stalled = out["gathering"], out["writing"], out["stalled"]

    assert out["title"] is False
    assert gathering["now"] == words["step_preparing"]
    assert gathering["amount"] == words["files_other"].replace("{count}", "12")
    assert gathering["bar"] == [None, None, True]
    assert gathering["facts"] == words["keep_open"]
    assert gathering["buttons"] == [False, False, True, False, False, False]
    assert writing["now"] == words["step_writing"].replace("{disk}", "USB stick (E:)")
    assert writing["bar"] == ["1024", "4096", True]
    assert words["left_other"].replace("{count}", "3") in writing["amount"]
    assert writing["stalled"] == ""
    assert stalled["stalled"] == words["stalled"]
    assert stalled["amount"] == words["stalled_for"].replace("{seconds}", "45")


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_cancelled_copy_says_what_is_left_and_can_be_tried_again(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [job()];
await copying();
progress = [job({ stopping: true })];
out.focus = [];
byId("emergency-now").focus = () => out.focus.push("now");
await click("btn-emergency-stop");
out.kept = out.focus.slice();
out.stopping = [said("btn-emergency-stop"), byId("btn-emergency-stop").disabled];
progress = [job({ status: "stopped", left: "nothing", can_stop: false })];
await settle();
out.stopped = screen();
out.buttons = [shown("btn-emergency-stop"), shown("btn-emergency-retry"),
  shown("btn-emergency-close")];
out.status = said("status-message");
await click("btn-emergency-retry");
out.again = screen();
out.closed = sent("/api/emergency/close").length;
""",
    )
    words = _words(language)

    assert out["stopping"] == [words["cancelling"], True]
    assert out["stopped"]["now"] == words["stopped"]
    assert out["stopped"]["facts"] == words["left_nothing"]
    assert out["kept"] == ["now"]
    assert out["buttons"] == [False, True, True]
    assert out["status"] == words["stopped"]
    assert out["again"]["start"] is True
    assert out["closed"] == 1


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_complete_copy_says_so_then_how_to_take_the_disk(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
out.focus = [];
progress = [job()];
await copying();
byId("emergency-now").focus = () => out.focus.push("now");
progress = [done()];
await settle();
out.outside = out.focus.splice(0);
out.screen = screen();
out.status = said("status-message");
out.missing = shown("emergency-missing");
await click("btn-emergency-close");
byId("emergency-card").contains = () => true;
progress = [job()];
await copying();
out.focus.length = 0;
progress = [done()];
await settle();
out.inside = out.focus;
""",
    )
    words = _words(language)

    assert out["screen"]["now"] == words["done"]
    facts = out["screen"]["facts"].split("\n")
    assert "Datacron 2026-12-24 16h05" in facts[0]
    assert words["open_text"].replace("{file}", README_NAME) in facts
    assert words["eject"] in facts
    assert words["open_to_all"] in facts
    assert words["no_installer"] not in facts
    assert out["status"] == words["done"]
    assert out["missing"] is False
    # The focus is left where the person is, unless that is in the card.
    assert out["outside"] == []
    assert out["inside"] == ["now"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_copy_that_is_not_complete_says_it_first_and_names_what_is_missing(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [done({ missing_total: 22, checked: false, unlocked: true, installer: false,
  text: false, outside: ["D:/Elsewhere"],
  missing: [{ name: "docs/a.md", folder: false }, { name: "docs/photos", folder: true }] })];
await copying();
await settle();
out.screen = screen();
out.missing = byId("emergency-missing").children.map((line) => line.textContent);
out.status = said("status-error");
out.title = said("emergency-missing-title");
""",
    )
    words = _words(language)

    assert out["title"] == words["missing_other"].replace("{count}", "22")
    assert out["screen"]["now"] == words["done_incomplete"]
    assert out["status"].endswith(words["done_incomplete"])
    assert out["missing"] == [
        "docs/a.md",
        words["missing_folder"].replace("{name}", "docs/photos"),
        words["missing_more_other"].replace("{count}", "20"),
    ]
    facts = out["screen"]["facts"].split("\n")
    assert facts[0] == words["done_unchecked"]
    assert words["unlocked"] in facts
    assert words["no_installer"] in facts
    assert words["no_text"].replace("{file}", "Datacron-copy.zip") in facts
    assert words["outside"].replace("{paths}", "D:/Elsewhere") in facts


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_plain_zip_is_said_as_such(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [done({ plain: true, archive: "Datacron-files.zip", detail: "VAULT.yaml" })];
await copying();
await settle();
out.screen = screen();
out.detail = [shown("emergency-detail"), said("emergency-detail-text")];
""",
    )
    words = _words(language)

    assert words["plain"].replace("{file}", "Datacron-files.zip") in out["screen"]["facts"]
    assert out["detail"] == [True, "VAULT.yaml"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize(
    ("reason", "needed", "free", "left"),
    [("gone", 0, 0, "folder"), ("full", 3 * 1024**2, 1024**2, "nothing")],
)
def test_a_copy_that_failed_says_why_and_what_is_left(
    tmp_path: Path, language: str, reason: str, needed: int, free: int, left: str
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
progress = [job({{ status: "failed", reason: "{reason}", message: "Said by the server.",
  detail: "refused", needed: {needed}, free: {free}, left: "{left}", can_stop: false }})];
await copying();
await settle();
out.screen = screen();
out.error = said("status-error");
out.retry = [shown("btn-emergency-retry"), shown("emergency-detail")];
""",
    )
    words = _words(language)

    assert out["screen"]["now"] == "Said by the server."
    assert out["error"].endswith("Said by the server.")
    facts = out["screen"]["facts"].split("\n")
    assert facts[-1] == words[f"left_{left}"].replace("{folder}", "Datacron 2026-12-24 16h05")
    assert (len(facts) == 2) is bool(needed)
    assert out["retry"] == [True, False]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_disk_refused_by_the_organisation_says_who_can_help(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
disks = [listed([stick({ refused: "policy" })])];
await click("btn-emergency-open");
out.radios = radios();
out.screen = screen();
""",
    )
    words = _words(language)

    assert words["refused_policy"] in out["radios"][0]["text"]
    assert out["radios"][0]["disabled"] is True
    assert words["policy_help"] in out["screen"]["facts"]
    assert out["screen"]["start"] is False


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_disk_that_left_is_said_and_the_disks_are_read_again(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
routes["/api/emergency/start"] = () => [409, { code: "disk_left", error: "Gone." }];
await click("btn-emergency-open");
disks = [listed([])];
await click("btn-emergency-start");
out.error = said("emergency-error");
out.screen = screen();
""",
    )

    assert out["error"] == "Gone."
    assert out["screen"]["start"] is False
    assert out["screen"]["now"] == _words(language)["none"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_read_only_mode_hides_the_button_and_says_the_way_out(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
STATE.read_only = true;
STATE.read_only_source = "settings";
await click("btn-global-refresh");
out.card = [shown("btn-emergency-open"), shown("emergency-read-only"),
  shown("why-emergency"), said("why-emergency"), shown("emergency-view")];
""",
    )
    way = companion_i18n_bundle(language)["app"]["read_only_way_settings"]

    assert out["card"] == [False, True, True, way, False]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_copy_works_when_the_state_cannot_be_read(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
routes["/api/state"] = () => [503, { error: "The index is locked." }];
await click("btn-global-refresh");
out.open = shown("btn-emergency-open");
progress = [done()];
await copying();
await settle();
out.screen = screen();
""",
    )

    assert out["open"] is True
    assert out["screen"]["now"] == _words(language)["done"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_another_action_never_holds_the_copy_back(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
const real = apiCall;
let release;
apiCall = (path, ...rest) => path === "/api/backup"
  ? new Promise((resolve) => { release = resolve; }) : real(path, ...rest);
const all = ["btn-backup-run", "btn-emergency-open", "btn-emergency-start",
  "btn-emergency-stop", "btn-emergency-close"];
// As the markup marks them; this DOM does not read it.
all.slice(1).forEach((id) => { byId(id).dataset.always = "1"; });
document.querySelectorAll = (s) => (s === "button.btn" ? all.map(byId) : []);
await click("btn-backup-run");
progress = [job()];
await copying();
out.disabled = all.map((id) => byId(id).disabled);
out.now = said("emergency-now");
out.busy = BUSY;
progress = [done()];
await settle();
out.end = said("emergency-now");
// The end is said in the status bar once the other action has said its own.
release({ status: "done", problems: 0, notices: [] });
await settle();
out.status = said("status-message");
""",
    )
    words = _words(language)

    assert out["status"] == words["done"]
    assert out["busy"] is True
    assert out["disabled"] == [True, False, False, False, False]
    assert out["now"] == words["step_preparing"]
    assert out["end"] == words["done"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_copy_under_way_is_shown_again_after_a_reload(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
STATE.emergency = { job: job({ step: "packing" }) };
progress = [job({ step: "packing" })];
await click("btn-global-refresh");
out.screen = [said("emergency-now"), shown("btn-emergency-open"), shown("emergency-view")];
progress = [done()];
await settle();
out.end = said("emergency-now");
""",
    )
    words = _words(language)

    assert out["screen"] == [words["step_packing"], False, True]
    assert out["end"] == words["done"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_copy_started_elsewhere_is_followed(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
routes["/api/emergency/start"] = () => [409, { code: "job_running", error: "Running." }];
await click("btn-emergency-open");
disks = [listed([stick()], { job: job({ step: "writing", done: 1, total: 2 }) })];
progress = [done()];
await click("btn-emergency-start");
await settle();
out.end = said("emergency-now");
""",
    )

    assert out["end"] == _words(language)["done"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_panel_that_stops_answering_is_said_and_can_be_asked_again(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
delete routes["/api/emergency/progress"];
await copying();
await new Promise((resolve) => setTimeout(resolve, 200));
out.lost = [said("emergency-error"), shown("btn-emergency-again")];
out.asked = sent("/api/emergency/progress").length;
routes["/api/emergency/progress"] = () => [200, done()];
await click("btn-emergency-again");
await settle();
out.after = [said("emergency-error"), said("emergency-now")];
""",
    )
    words = _words(language)

    assert out["lost"] == [companion_i18n_bundle(language)["app"]["no_answer"], True]
    assert out["asked"] == _LOST_AFTER
    assert out["after"] == ["", words["done"]]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_damaged_profile_leads_to_the_folders(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
disks = [listed([], { blocked: "profile_damaged", message: "Choose the folders again." })];
await click("btn-emergency-open");
out.card = [said("emergency-now"), shown("btn-emergency-folders"),
  shown("btn-emergency-start"), sent("/api/emergency/measure").length];
""",
    )

    assert out["card"] == ["Choose the folders again.", True, False, 0]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_disk_of_a_regular_backup_is_proposed_under_its_name(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
routes["/api/backup/destinations"] = () => [200, { current: null, look_again: false,
  example: "E:/Datacron Backups", rows: [{ kind: "removable", path: "H:/Datacron Backups",
    label: "SAVE (H:)", synced: false, current: true }] }];
const view = { state: "none", can_choose: true };
STATE.backup = view; APP_STATE.backup = view; renderBackup(view, false);
await click("btn-backup-choose");
out.row = byId("backup-dest-rows").children[0].children.map((line) => line.textContent);
""",
    )
    words = companion_i18n_bundle(language)["backups"]
    name = words["choose_row_named_current"].replace("{kind}", words["kind_removable"])

    assert out["row"] == [name.replace("{label}", "SAVE (H:)"), "H:/Datacron Backups"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize("looking", [True, False])
def test_an_inner_disk_alone_never_passes_for_a_stick(
    tmp_path: Path, language: str, looking: bool
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
disks = [listed([other({{ id: "D:/", letter: "D:", label: "Data (D:)",
  removable: false }})], {{ looking: {str(looking).lower()} }})];
EMERGENCY_POLL_MS = 100;
click("btn-emergency-open");
await new Promise((resolve) => setTimeout(resolve, 30));
out.screen = screen();
out.rows = radios().length;
await pick(0);
out.picked = screen();
EMERGENCY_POLL_MS = 1;
progress = [done({{ removable: false }})];
await click("btn-emergency-start");
await settle();
out.end = screen();
""",
    )
    words = _words(language)

    assert out["screen"]["now"] == words["looking" if looking else "none"]
    assert words["inside_only"] in out["screen"]["facts"]
    assert (out["rows"], out["screen"]["start"]) == (1, False)
    assert out["picked"]["start"] is True
    assert words["what"] in out["picked"]["facts"]
    facts = out["end"]["facts"].split("\n")
    assert words["eject_inside"] in facts
    assert words["eject"] not in facts


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize(
    ("refused", "keys"),
    [("vault", []), ("read_only", ["switch_hint"]), ("synced", [])],
)
def test_when_no_disk_can_receive_the_card_says_what_to_do(
    tmp_path: Path, language: str, refused: str, keys: list[str]
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
disks = [listed([stick({{ refused: "{refused}" }})])];
await click("btn-emergency-open");
out.screen = screen();
""",
    )
    words = _words(language)

    expected = " ".join(words[key] for key in ["all_refused", *keys])
    assert out["screen"]["now"] == expected


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_end_of_the_search_is_said_aloud(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
EMERGENCY_POLL_MS = 100;
disks = [listed([], { looking: true }), listed([stick()], { looking: true }),
  listed([stick(), other()])];
await click("btn-emergency-open");
out.said = [said("emergency-now")];
await new Promise((resolve) => setTimeout(resolve, 150));
out.said.push(said("emergency-now"));
await new Promise((resolve) => setTimeout(resolve, 150));
out.said.push(said("emergency-now"));
""",
    )
    words = _words(language)

    assert out["said"] == [
        words["looking"],
        words["chosen_disk"].replace("{disk}", "USB stick (E:)"),
        words["choose_disk"].replace("{count}", "2"),
    ]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_panel_that_no_longer_answers_promises_no_end(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [job({ step: "writing", done: 1024, total: 4096, seconds_left: 60 })];
await copying();
const before = sent("/api/emergency/progress").length;
routes["/api/emergency/progress"] = () => [503, { error: "Gone." }];
await new Promise((resolve) => setTimeout(resolve, 100));
await settle();
out.asked = sent("/api/emergency/progress").length - before;
out.screen = screen();
out.shown = [shown("emergency-bar"), shown("emergency-amount"), shown("btn-emergency-stop"),
  shown("btn-emergency-again")];
""",
    )
    words = _words(language)

    assert out["screen"]["now"] == words["lost"].replace("{folder}", "Datacron 2026-12-24 16h05")
    assert out["screen"]["facts"] == ""
    assert out["shown"] == [False, False, False, True]
    assert out["asked"] == _LOST_AFTER


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_copy_the_system_cannot_check_from_the_disk_ends_calmly(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [job({ step: "checking", done: 1, total: 2, can_check: false })];
await copying();
out.step = said("emergency-now");
progress = [done({ checked: false, can_check: false, not_copied: ["C:/Reference"] })];
await settle();
out.screen = screen();
out.status = [said("status-message"), said("status-error")];
""",
    )
    words = _words(language)

    assert out["step"] == words["step_rereading"]
    assert out["screen"]["now"] == words["done_reread"]
    assert out["status"] == [words["done_reread"], ""]
    facts = out["screen"]["facts"].split("\n")
    assert words["done_unchecked"] not in facts
    # Said by the job itself, so that a reloaded page says it too.
    assert words["not_copied"].replace("{folders}", "C:/Reference") in facts


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_damaged_profile_keeps_its_raw_words_under_the_details(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
disks = [listed([], { blocked: "profile_damaged", message: "Cannot be read.",
  detail: "companion.json line 1" })];
await click("btn-emergency-open");
out.screen = screen();
out.detail = [shown("emergency-detail"), said("emergency-detail-text")];
""",
    )

    assert out["screen"]["now"] == "Cannot be read."
    assert "companion.json" not in out["screen"]["facts"]
    assert out["detail"] == [True, "companion.json line 1"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize("reason", ["disk", "other"])
def test_a_failure_without_a_known_cause_shows_its_details(
    tmp_path: Path, language: str, reason: str
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
progress = [job({{ status: "failed", reason: "{reason}", message: "Said by the server.",
  detail: "RAW", needed: 0, free: 0, left: "nothing", can_stop: false }})];
await copying();
await settle();
out.detail = [shown("emergency-detail"), said("emergency-detail-text")];
""",
    )

    assert out["detail"] == [True, "RAW"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_typed_folder_is_offered_only_when_the_backup_card_takes_one(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
disks = [listed([])];
byId("btn-backup-choose").hidden = false;
byId("backup-card").hidden = false;
await click("btn-emergency-open");
out.offered = [shown("emergency-typed"), said("emergency-typed")];
byId("btn-backup-choose").hidden = true;
await click("btn-emergency-again");
out.not = shown("emergency-typed");
""",
    )
    words = _words(language)

    assert out["offered"] == [True, words["typed_folder"]]
    assert out["not"] is False
    assert words["typed_folder"] not in words["none_hint"]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_files_put_beside_the_copy_are_said(tmp_path: Path, language: str) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [done({ aside: 3, aside_file: "Datacron-files.zip" })];
await copying();
await settle();
out.screen = screen();
""",
    )
    words = _words(language)
    said = words["aside_other"].replace("{count}", "3").replace("{file}", "Datacron-files.zip")

    assert said in out["screen"]["facts"].split("\n")


@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_text_that_was_not_written_does_not_call_the_copy_good(language: str) -> None:
    text = _words(language)["no_text"].lower()

    assert "good" not in text
    assert "bonne" not in text


_INNER = 'other({ id: "D:/", letter: "D:", label: "Data (D:)", removable: false })'


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize("reason", ["vault", "read_only"])
def test_a_refused_stick_is_not_hidden_by_a_disk_inside_the_computer(
    tmp_path: Path, language: str, reason: str
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
disks = [listed([stick({{ refused: "{reason}" }}), {_INNER}])];
await click("btn-emergency-open");
out.screen = screen();
await pick(1);
out.picked = screen();
""",
    )
    words = _words(language)
    now = words["all_refused"]
    if reason == "read_only":
        now = f"{now} {words['switch_hint']}"

    assert out["screen"] == {"now": now, "facts": words["inside_only"], "start": False}
    assert out["picked"]["now"] == now
    assert out["picked"]["start"] is True
    assert out["picked"]["facts"].split("\n")[:2] == [words["inside_only"], words["what"]]


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_first_stick_refused_does_not_end_the_search_for_another(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
EMERGENCY_POLL_MS = 100;
disks = [listed([stick({ refused: "vault" })], { looking: true }),
  listed([stick({ refused: "vault" }), other()])];
await click("btn-emergency-open");
out.looking = screen();
await new Promise((resolve) => setTimeout(resolve, 200));
out.found = screen();
""",
    )
    words = _words(language)

    assert out["looking"] == {"now": words["looking"], "facts": "", "start": False}
    assert out["found"]["now"] == words["chosen_disk"].replace("{disk}", "SAVE (H:)")
    assert out["found"]["start"] is True


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_with_only_a_disk_inside_the_stick_to_plug_in_is_said_first(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        f"""
disks = [listed([{_INNER}])];
byId("btn-backup-choose").hidden = false;
byId("backup-card").hidden = false;
await click("btn-emergency-open");
out.screen = screen();
out.typed = shown("emergency-typed");
await pick(0);
out.picked = screen();
out.after = shown("emergency-typed");
""",
    )
    words = _words(language)

    assert out["screen"]["facts"].split("\n") == [words["none_hint"], words["inside_only"]]
    assert out["typed"] is True
    assert out["picked"]["facts"].split("\n")[:2] == [words["none_hint"], words["inside_only"]]
    # After the facts of a chosen disk, "it" would name nothing.
    assert out["after"] is False


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_an_incomplete_copy_is_never_called_finished_where_it_cannot_be_checked(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [done({ missing_total: 1, checked: false, can_check: false,
  missing: [{ name: "docs/a.md", folder: false }] })];
await copying();
await settle();
out.screen = screen();
""",
    )
    words = _words(language)
    facts = out["screen"]["facts"].split("\n")

    assert out["screen"]["now"] == words["done_incomplete"]
    assert words["done_reread"] not in facts
    assert words["done_unchecked"] not in facts
    assert words["eject"] in facts


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_copy_read_again_says_how_to_take_the_disk_only_once(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [done({ checked: false, can_check: false, removable: false })];
await copying();
await settle();
out.screen = screen();
""",
    )
    words = _words(language)
    facts = out["screen"]["facts"].split("\n")

    assert out["screen"]["now"] == words["done_reread"]
    assert "Eject" not in words["done_reread"]
    assert "jectez" not in words["done_reread"]
    assert words["eject_inside"] in facts
    assert words["eject"] not in facts


@needs_node
@pytest.mark.parametrize("language", _LANGUAGES)
def test_while_files_are_put_aside_the_button_stops_only_them(
    tmp_path: Path, language: str
) -> None:
    out = _page(
        tmp_path,
        language,
        """
progress = [job({ step: "aside", done: 1024, total: 4096 })];
await copying();
await settle();
out.screen = screen();
out.amount = said("emergency-amount");
out.button = said("btn-emergency-stop");
progress = [job({ step: "aside", stopping: true })];
routes["/api/emergency/cancel"] = () => [200, job({ step: "aside", stopping: true })];
await click("btn-emergency-stop");
out.stopping = said("btn-emergency-stop");
progress = [done({ aside_stopped: true, missing_total: 1,
  missing: [{ name: "docs/a?.md", folder: false }] })];
await settle();
out.end = screen();
""",
    )
    words = _words(language)

    assert out["screen"]["now"] == words["step_aside"]
    assert out["amount"]
    assert out["button"] == words["cancel_aside"]
    assert out["stopping"] == words["cancelling_aside"]
    assert out["end"]["now"] == words["done_incomplete"]
    assert words["aside_stopped"] in out["end"]["facts"].split("\n")


def test_the_french_line_of_the_chosen_disk_agrees_with_no_noun() -> None:
    assert _words("fr")["chosen_disk"] == "Copie prévue sur : {disk}."


@pytest.mark.parametrize(
    ("language", "sentence"),
    [
        (
            "en",
            "chosen for you only when the system says that it can be removed; when the system "
            "says nothing, a disk mounted under `/media` or `/run/media` counts too",
        ),
        (
            "fr",
            "choisi pour toi que si le système dit qu'il est amovible ; quand le système ne dit "
            "rien, un disque monté sous `/media` ou `/run/media` compte aussi",
        ),
    ],
)
def test_the_guide_says_which_disk_is_chosen_outside_windows(language: str, sentence: str) -> None:
    guide = (_LOCALES.parents[3] / "docs" / language / "backup-and-transfer.md").read_text("utf-8")

    assert sentence in " ".join(guide.split())


def _switch(language: str) -> str:
    """Script of a change of language."""
    bundle = json.dumps(companion_i18n_bundle(language))
    return f"""
const toOther = async () => {{
  await applyLanguage({{ i18n: {bundle},
    profile_snapshot: STATE.profile_snapshot }}, "{language}");
  await settle();
}};
"""


@needs_node
def test_a_change_of_language_looks_for_the_disks_of_the_open_card_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + """
disks = [listed([stick(), other()])];
await click("btn-emergency-open");
await pick(1);
disks = [listed([stick({ label: "Cle USB (E:)" }), other()])];
await toOther();
out.radios = radios();
out.looks = sent("/api/emergency/disks").length;
""",
    )

    assert "Cle USB (E:)" in out["radios"][0]["text"]
    assert [row["checked"] for row in out["radios"]] == [False, True]
    assert out["looks"] == 2


@needs_node
def test_a_change_of_language_redraws_a_running_copy_without_looking_for_disks(
    tmp_path: Path,
) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + """
// No answer of the progress comes: only the change of language redraws the card.
const reply = apiCall;
apiCall = (path, ...rest) => path === "/api/emergency/progress"
  ? new Promise(() => {}) : reply(path, ...rest);
progress = [job({ step: "writing" })];
routes["/api/emergency/start"] = () => [200, job({ step: "writing" })];
await copying();
const before = sent("/api/emergency/disks").length;
await toOther();
out.now = said("emergency-now");
out.looks = sent("/api/emergency/disks").length - before;
""",
    )

    step = _words("fr")["step_writing"].replace("{disk}", "USB stick (E:)")
    assert out == {"now": step, "looks": 0}


@needs_node
def test_a_change_of_language_takes_the_reason_of_a_failed_copy_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        _switch("fr")
        + """
const broken = (message) => job({ status: "failed", reason: "gone", message: message,
  needed: 0, free: 0, left: "nothing", can_stop: false });
routes["/api/emergency/start"] = () => [200, broken("The disk left.")];
await copying();
out.before = said("emergency-now");
STATE.emergency = { job: broken("Le disque est parti.") };
await toOther();
out.after = said("emergency-now");
STATE.emergency = { job: null };
await toOther();
out.gone = [said("emergency-now"), shown("emergency-view")];
""",
    )

    assert out == {
        "before": "The disk left.",
        "after": "Le disque est parti.",
        "gone": ["Le disque est parti.", True],
    }
