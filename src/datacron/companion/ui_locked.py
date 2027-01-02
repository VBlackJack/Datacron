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
"""The card of the locked copy: its markup, its style, its script and the printed sheet."""

from __future__ import annotations

from typing import Final

__all__ = ["LOCKED_CARD_HTML", "LOCKED_CSS", "LOCKED_JS", "LOCKED_SHEET_HTML"]

LOCKED_CSS: Final[str] = """
#locked-card { overflow-wrap: anywhere; }
#locked-view, #locked-facts, #locked-place-rows {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
#locked-places { border: 0; padding: 0; min-width: 0; }
#locked-place-rows { align-items: flex-start; gap: 4px; }
#locked-bar { width: 100%; }
#locked-type-what { margin-bottom: 10px; }
/* Room for the focus ring of the field, which would touch the hint. */
#locked-folder-hint, #locked-words-hint { margin-top: 6px; }
#locked-missing, #locked-words-list { padding-left: 2.5em; }
#locked-words-list { font-size: 18px; font-weight: 600; }
#locked-sheet-number { font-size: 22px; font-weight: 700; }
#locked-now:empty, #locked-stalled:empty, #locked-error:empty { position: absolute; }
#locked-title:focus-visible, #locked-now:focus-visible, #locked-facts:focus-visible {
  outline: 2px solid var(--focus);
  outline-offset: 2px;
}
#locked-said, #locked-places > legend {
  position: absolute;
  width: 0.1em;
  height: 0.1em;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
#locked-sheet { display: none; }
@page locked-sheet { margin: 15mm; }
@media print {
  /* The dark canvas of the panel would frame the paper. */
  :root:has(body[data-sheet]) { color-scheme: light; background: #fff; }
  body[data-sheet] {
    display: block;
    height: auto;
    min-height: 0;
    overflow: visible;
    background: #fff;
    color: #000;
  }
  body[data-sheet] > :not(#locked-sheet) { display: none !important; }
  /* Each language holds on one A4 or Letter page, 20 mm margins included. */
  body[data-sheet] #locked-sheet { display: block; page: locked-sheet;
    font-size: 10.25pt; line-height: 1.3; overflow-wrap: anywhere; }
  #locked-sheet section + section { break-before: page; }
  #locked-sheet h1 { font-size: 19pt; margin: 0; }
  #locked-sheet h2 { font-size: 12pt; margin: 2.5mm 0 0; }
  #locked-sheet p { margin: 1.2mm 0 0; }
  #locked-sheet ol {
    columns: 2;
    font-size: 15pt;
    font-weight: 700;
    margin: 1.5mm 0 0;
    padding-left: 2.5em;
  }
  #locked-sheet .sheet-line { font-size: 12pt; font-weight: 700; }
  #locked-sheet .sheet-blank { height: 6mm; border-bottom: 1px solid #000; }
  #locked-sheet .sheet-foot { font-weight: 700; text-align: right; }
}
"""

LOCKED_CARD_HTML: Final[str] = """<div class="card" id="locked-card">
        <h2 data-i18n="locked.title"></h2>
        <p class="hint" data-i18n="locked.intro"></p>
        <p id="locked-last" hidden></p>
        <div class="row">
          <button type="button" class="btn" id="btn-locked-open" data-always="1"
            aria-expanded="false"
            aria-controls="locked-view" data-i18n="locked.open"></button>
        </div>
        <p id="locked-read-only" data-i18n="emergency.read_only" hidden></p>
        <div id="locked-view" hidden>
          <h3 id="locked-title" tabindex="-1"></h3>
          <p id="locked-now" class="verdict" role="status" tabindex="-1"></p>
          <p id="locked-stalled" role="status"></p>
          <p id="locked-error" class="field-error" role="alert"></p>
          <progress id="locked-bar" aria-labelledby="locked-now" hidden></progress>
          <p id="locked-amount" hidden></p>
          <fieldset id="locked-places" hidden>
            <legend data-i18n="locked.place_title"></legend>
            <div id="locked-place-rows"></div>
          </fieldset>
          <div id="locked-folder-box" hidden>
            <label for="inp-locked-folder" data-i18n="locked.path_label"></label>
            <input type="text" id="inp-locked-folder" aria-describedby="locked-folder-hint" />
            <p class="hint" id="locked-folder-hint"></p>
          </div>
          <div id="locked-words-box" hidden>
            <p id="locked-type-what" hidden></p>
            <label for="inp-locked-words" data-i18n="locked.type_label"></label>
            <input type="text" id="inp-locked-words"
              aria-describedby="locked-type-what locked-words-hint"
              spellcheck="false" autocomplete="off" autocorrect="off" autocapitalize="off"
              writingsuggestions="false" />
            <p class="hint" id="locked-words-hint" data-i18n="locked.type_hint"></p>
          </div>
          <p id="locked-missing-title" hidden></p>
          <ul id="locked-missing" hidden></ul>
          <div id="locked-facts" tabindex="-1" hidden></div>
          <p id="locked-said" role="status"></p>
          <p id="locked-sheet-number" hidden></p>
          <ol id="locked-words-list" hidden></ol>
          <details id="locked-detail" hidden>
            <summary data-i18n="backups.details"></summary>
            <p id="locked-detail-text"></p>
          </details>
          <div class="row">
            <button type="button" class="btn btn-primary" id="btn-locked-next" data-always="1"
              aria-describedby="locked-facts" data-i18n="locked.next" hidden></button>
            <button type="button" class="btn btn-primary" id="btn-locked-new-first"
              data-always="1" data-i18n="locked.new_words" hidden></button>
            <button type="button" class="btn" id="btn-locked-make" data-always="1"
              data-i18n="locked.make" hidden></button>
            <button type="button" class="btn" id="btn-locked-new" data-always="1"
              data-i18n="locked.new_words" hidden></button>
            <button type="button" class="btn" id="btn-locked-print" data-always="1"
              data-i18n="locked.print" aria-describedby="locked-print-hint" hidden></button>
            <span class="hint" id="locked-print-hint" data-i18n="locked.print_hint" hidden></span>
            <button type="button" class="btn" id="btn-locked-copy" data-always="1"
              data-i18n="locked.copy_words" hidden></button>
            <button type="button" class="btn btn-primary" id="btn-locked-kept" data-always="1"
              data-i18n="locked.kept" hidden></button>
            <button type="button" class="btn" id="btn-locked-stop" data-always="1"
              hidden></button>
            <button type="button" class="btn" id="btn-locked-retry" data-always="1"
              data-i18n="emergency.retry" hidden></button>
            <button type="button" class="btn" id="btn-locked-folders" data-always="1"
              data-i18n="emergency.folders" hidden></button>
            <button type="button" class="btn" id="btn-locked-again" data-always="1"
              data-i18n="emergency.again" hidden></button>
            <button type="button" class="btn" id="btn-locked-close" data-always="1"
              data-i18n="emergency.close" hidden></button>
          </div>
          <p class="hint" id="locked-care" data-i18n="locked.new_care" hidden></p>
        </div>
      </div>"""

# A direct child of the body: when it is printed, everything else is left out.
LOCKED_SHEET_HTML: Final[str] = """<div id="locked-sheet"></div>"""

LOCKED_JS: Final[str] = r"""
// The locked copy. The words live in LOCKED.words while they are shown, and in the field
// while they are typed: nowhere else, and never in the storage of the browser.
let LOCKED_POLL_MS = 1000;
let LOCKED_CHECK_MS = 400;
// How many times a slow disk is asked for again.
const LOCKED_LOOKS = 20;
const LOCKED_WORDS = 8;
const DAY_MS = 24 * 60 * 60 * 1000;
// The keys of the sheet, in the order they are printed.
const LOCKED_SHEET_KEYS = [
  "sheet_number", "sheet_date", "sheet_words_title", "sheet_one_line", "sheet_where",
  "sheet_where_blank", "sheet_risk", "sheet_second", "sheet_call", "sheet_with_title",
  "sheet_with", "sheet_without_title", "sheet_copy_first", "sheet_windows", "sheet_other_systems",
  "sheet_exact", "sheet_second_zip", "sheet_no_prompt", "sheet_wrong", "sheet_only_there",
  "sheet_elsewhere"
];
const LOCKED_STEPS = {
  preparing: "emergency.step_preparing", packing: "emergency.step_packing",
  writing: "locked.step_writing", checking: "locked.step_checking",
  finishing: "emergency.step_finishing"
};
const LOCKED_SCREENS = {
  place: "locked.place_title", type: "locked.type_title", new: "locked.new_title"
};
const LOCKED = {
  open: false, screen: "place", look: null, picked: null, folder: null, measure: null,
  pending: null, folderAsked: 0, asked: 0, checkTimer: null, words: null, sheet: 0,
  kept: false, keepSheet: false, warned: 0, good: "", goodSheet: 0, copied: "", job: null,
  made: null,
  error: "", starting: false, drawing: false, stopping: false, following: false,
  lost: false, busy: false, drawn: "", clicks: true,
  // The folder accepted at "Continue", the one a second press is asked for, and what is
  // said above a copy that was already running.
  accepted: "", again: "", notice: [],
  // What the screen of the places has said, the folder a press waits for, and whether
  // the focus is about to read the facts.
  told: { folder: "", heard: [], line: "" }, awaited: null, reading: false
};
const lockedPause = () => new Promise((resolve) => setTimeout(resolve, LOCKED_POLL_MS));

function lockedText(key, params) {
  return formatText(i18nText(key), params || {});
}

function lockedElement(id) {
  return document.getElementById(id);
}

// The sentence of a problem of the 8 words, for both cards.
function wordsProblem(answer) {
  if (answer.problem === "unknown") {
    return lockedText(answer.near ? "locked.words_unknown_near" : "locked.words_unknown",
      { position: answer.position, word: answer.word, near: answer.near });
  }
  if (answer.problem === "missing") {
    return pluralText("locked.words_missing", LOCKED_WORDS - answer.count,
      { typed: answer.count });
  }
  if (answer.problem === "extra") {
    return pluralText("locked.words_extra", answer.count - LOCKED_WORDS,
      { typed: answer.count });
  }
  return i18nText(answer.problem === "order" ? "locked.words_order" : "locked.words_empty");
}

function lockedRunning() {
  return Boolean(LOCKED.job) && LOCKED.job.status === "running";
}

// The later of the copy made in this page and the one the state knows of.
function lockedLast() {
  const kept = ((APP_STATE && APP_STATE.locked) || {}).last || null;
  if (!LOCKED.made || !kept) return LOCKED.made || kept;
  return new Date(kept.date) > new Date(LOCKED.made.date) ? kept : LOCKED.made;
}

function lockedLastText() {
  const last = lockedLast();
  if (!last) return "";
  const day = (when) => new Date(when.getFullYear(), when.getMonth(), when.getDate());
  const count = Math.max(0,
    Math.round((day(new Date()) - day(new Date(last.date))) / DAY_MS));
  return count ? pluralText("locked.last", count, { sheet: last.sheet })
    : lockedText("locked.last_today", { sheet: last.sheet });
}

function lockedChosen() {
  const places = (LOCKED.look || {}).places || [];
  const picked = LOCKED.picked !== null ? LOCKED.picked
    : (places.length ? places[0].path : "");
  return picked || lockedElement("inp-locked-folder").value.trim();
}

function lockedOther() {
  const places = (LOCKED.look || {}).places || [];
  return LOCKED.picked === "" || (LOCKED.picked === null && !places.length);
}

function lockedAnswer(folder) {
  return LOCKED.folder && LOCKED.folder.asked === folder ? LOCKED.folder.answer : null;
}

// The Downloads folder: the file is then sent by the person.
function lockedInDownloads(folder) {
  return ((LOCKED.look || {}).places || [])
    .some((place) => place.kind === "computer" && pathKey(place.path) === pathKey(folder));
}

// The folder has something to say before the person goes on.
function lockedWarns(answer) {
  return answer.state !== "ready" || answer.fat32 || answer.online !== "no" ||
    Boolean(answer.readable.length);
}

function clearLockedWords() {
  clearTimeout(LOCKED.checkTimer);
  LOCKED.words = null;
  LOCKED.good = "";
  LOCKED.copied = "";
  lockedElement("inp-locked-words").value = "";
}

function forgetLocked() {
  LOCKED.asked += 1;
  LOCKED.folderAsked += 1;
  clearLockedWords();
  LOCKED.open = LOCKED.kept = LOCKED.keepSheet = LOCKED.starting = LOCKED.drawing = false;
  LOCKED.busy = false;
  LOCKED.job = LOCKED.look = LOCKED.picked = LOCKED.folder = LOCKED.measure = null;
  LOCKED.pending = null;
  LOCKED.screen = "place";
  LOCKED.sheet = LOCKED.warned = 0;
  LOCKED.error = LOCKED.drawn = LOCKED.accepted = LOCKED.again = "";
  LOCKED.notice = [];
  forgetTold();
  lockedElement("inp-locked-folder").value = "";
}

function forgetTold() {
  LOCKED.told = { folder: "", heard: [], line: "" };
  LOCKED.awaited = null;
  LOCKED.reading = false;
}

const lockedSentences = (lines) => lines.flatMap((line) => line.split(/(?<=[.!?])\s+/));

// The sentences of the facts not said yet, for the live line. What was said of another
// folder is said again for this one, save what is true of every place.
function lockedToSay(folder, facts, everywhere) {
  const told = LOCKED.told;
  if (told.folder !== folder) {
    const general = lockedSentences(everywhere);
    told.heard = told.heard.filter((one) => general.includes(one));
    told.folder = folder;
    told.line = "";
  }
  const left = told.heard.slice();
  const fresh = lockedSentences(facts).filter((one) => {
    const at = left.indexOf(one);
    if (at < 0) return true;
    left.splice(at, 1);
    return false;
  });
  told.heard = told.heard.concat(fresh);
  // The focus reads them: the live line stays silent.
  if (LOCKED.reading) told.line = "";
  else if (fresh.length) told.line = fresh.join(" ");
  return told.line;
}

function lockedSheetPage(lang, section) {
  const page = document.createElement("section");
  page.setAttribute("lang", lang);
  const add = (tag, text, name) => {
    const line = document.createElement(tag);
    line.textContent = text;
    if (name) line.className = name;
    page.appendChild(line);
    return line;
  };
  const words = LOCKED.words;
  const folder = LOCKED.accepted || lockedChosen();
  const computer = lockedInDownloads(folder);
  const date = new Date().toLocaleDateString(lang, { dateStyle: "long" });
  // The path of this computer says little on another one: an account or a disk is named.
  const known = ((LOCKED.look || {}).places || [])
    .find((item) => pathKey(item.path) === pathKey(folder));
  // The place of last time says in "same" what its folder is, or "" when it is none.
  let named = "";
  if (known && known.kind === "last") named = known.same || "";
  else if (known && (known.kind === "disk" || known.kind.startsWith("onedrive"))) {
    named = known.label;
  }
  const params = { sheet: LOCKED.sheet, date: date, place: named || folder };
  LOCKED_SHEET_KEYS.forEach((key) => {
    if (key === (computer ? "sheet_where" : "sheet_where_blank")) return;
    const name = key.slice("sheet_".length);
    const text = lockedText(section === "locked" ? "locked.sheet_" + name
      : "locked_other.sheet_" + name, params);
    if (key === "sheet_number") add("h1", text);
    else if (key.endsWith("_title")) add("h2", text);
    else add("p", text);
    if (key === "sheet_where" && named) add("p", folder);
    if (key === "sheet_words_title") {
      const list = add("ol", "");
      words.forEach((word) => {
        const row = document.createElement("li");
        row.textContent = word;
        list.appendChild(row);
      });
    } else if (key === "sheet_one_line") {
      add("p", words.join(" "), "sheet-line");
    } else if (["sheet_where_blank", "sheet_second", "sheet_call"].includes(key)) {
      add("p", "", "sheet-blank");
    }
  });
  // Should a page still run over, its end says which sheet it belongs to.
  add("p", lockedText(section === "locked" ? "locked.sheet_number"
    : "locked_other.sheet_number", params), "sheet-foot");
  return page;
}

// The sheet exists only while the new words are on the screen, so Ctrl+P on another page
// prints that page. The words are kept: the sheet comes back with them.
function renderLockedSheet() {
  const box = lockedElement("locked-sheet");
  if (!box) return;
  const page = document.querySelector(".page.active");
  const away = Boolean(page) && page.id !== "tab-home";
  if (away || !(LOCKED.open && !LOCKED.job && LOCKED.screen === "new" && LOCKED.words)) {
    box.replaceChildren();
    document.body.removeAttribute("data-sheet");
    return;
  }
  const lang = document.documentElement.lang === "fr" ? "fr" : "en";
  box.replaceChildren(lockedSheetPage(lang, "locked"),
    lockedSheetPage(lang === "fr" ? "en" : "fr", "locked_other"));
  document.body.setAttribute("data-sheet", "");
}

// The first line of an ended copy, and how the status bar says it.
function lockedOutcome(job) {
  if (job.status === "stopped") return [i18nText("emergency.stopped"), false];
  if (job.status === "failed") return [job.message, true];
  if (job.missing_total) return [i18nText("locked.done_incomplete"), "warn"];
  return job.checked ? [lockedText("locked.done", job), false]
    : [lockedText("locked.done_unchecked", job), "warn"];
}

function lockedDoneFacts(job) {
  const facts = [];
  if (job.missing_total) {
    facts.push(lockedText(job.checked ? "locked.done" : "locked.done_unchecked", job));
  }
  facts.push(pluralText("locked.done_where", job.copied_files,
    { size: archiveSize(job.size), folder: job.folder }));
  const send = job.online !== "yes" && lockedInDownloads(job.folder);
  if (send) {
    facts.push(i18nText("locked.send_now"));
  } else if (job.online === "yes") {
    facts.push(i18nText("locked.wait_upload"));
  } else if (job.online === "maybe") {
    facts.push(i18nText("locked.wait_upload_maybe"));
  }
  facts.push(job.text
    ? lockedText(send ? "locked.send_text" : "emergency.open_text", { file: LOCKED_TEXT_NAME })
    : i18nText("locked.no_text"));
  if (job.in_use) facts.push(i18nText("emergency.unlocked"));
  if (job.outside.length) {
    facts.push(lockedText("emergency.outside", { paths: job.outside.join(", ") }));
  }
  if (LOCKED.keepSheet) facts.push(i18nText("locked.keep_sheet"));
  if (job.missing_total) {
    facts.push(lockedText("locked.missing_emergency", { card: i18nText("emergency.title") }));
  }
  // Said last: between two sentences about the copy, it would take their place
  // as what "these files" points to.
  const notCopied = job.not_copied || (LOCKED.look || {}).not_copied || [];
  if (notCopied.length) facts.push(lockedNotCopied(notCopied));
  return facts;
}

function lockedEndFacts(job) {
  if (job.status === "done") return lockedDoneFacts(job);
  const facts = [];
  if (job.needed && job.free) {
    facts.push(lockedText(job.where === "computer"
      ? "locked.full_need_computer" : "emergency.full_need",
      { needed: archiveSize(job.needed), free: archiveSize(job.free) }));
  }
  facts.push(job.left === "partial"
    ? lockedText("locked.left_partial", { folder: job.folder })
    : i18nText("locked.left_nothing"));
  return facts;
}

function lockedMissing(job) {
  if (!job.missing_total) return [];
  const rows = job.missing.map((item) => item.folder
    ? lockedText("emergency.missing_folder", { name: item.name }) : item.name);
  const more = job.missing_total - job.missing.length;
  if (more > 0) rows.push(pluralText("locked.missing_more", more, {}));
  return rows;
}

function lockedRefusedPlaces() {
  const refused = (LOCKED.look || {}).refused;
  return refused
    ? [pluralText("locked.refused", refused.count, { roots: refused.roots })] : [];
}

// The sentence of the emergency card, for the folders that are only read.
function lockedNotCopied(folders) {
  return emergencyText("emergency.not_copied", { folders: folders.join(", ") });
}

// What is true of every place: said once, whatever the folder chosen.
function lockedEverywhere() {
  const folders = (LOCKED.look || {}).not_copied || [];
  return (folders.length ? [lockedNotCopied(folders)] : []).concat(lockedRefusedPlaces());
}

// Said before going on: what is true of the folder chosen.
function lockedPlaceFacts(chosen) {
  const look = LOCKED.look;
  if (!look || look.blocked) return [];
  const facts = lockedEverywhere();
  const answer = lockedAnswer(chosen);
  if (!answer || answer.state === "refused") return facts;
  if (answer.state === "missing") facts.push(i18nText("locked.folder_new"));
  if (answer.fat32) facts.push(i18nText("emergency.may_fat32"));
  const measure = LOCKED.measure && LOCKED.measure.measured ? LOCKED.measure : null;
  if (answer.online !== "no") {
    facts.push(measure
      ? lockedText("locked.online_" + answer.online, { size: archiveSize(measure.bytes) })
      : i18nText("locked.online_" + answer.online + "_unmeasured"));
  }
  [["computer", "locked.need_computer"], ["place", "locked.need_place"]]
    .forEach(([name, key]) => {
      const room = measure && measure[name];
      if (room && room.short) {
        facts.push(lockedText(key,
          { needed: archiveSize(room.needed), free: archiveSize(room.free) }));
      }
    });
  answer.readable.forEach((item) => {
    facts.push(lockedText("locked.readable_" + item.what, { path: item.path }));
  });
  return facts;
}

// What to do with the field of the 8 words.
function lockedTypeWhat() {
  if (LOCKED.kept) return i18nText("locked.type_again");
  const last = lockedLast();
  return last ? lockedText("locked.type_last", { sheet: last.sheet })
    : i18nText("locked.type_first");
}

function renderLockedPlaces(shown) {
  const places = shown ? LOCKED.look.places : [];
  showIf("locked-places", shown);
  showIf("locked-folder-box", shown && lockedOther());
  if (!shown) return;
  const rows = places.map((place) =>
    ({ value: place.path, text: place.label, disabled: false }));
  rows.push({ value: "", text: i18nText("locked.other_folder"), disabled: false });
  const marked = lockedOther() ? "" : (LOCKED.picked || places[0].path);
  const box = lockedElement("locked-place-rows");
  const radios = () => Array.from(box.children || []).map((label) => label.children[0]);
  const had = radios().find((radio) => radio === document.activeElement);
  drawRadios(LOCKED, "locked-place-rows", "locked-place", rows, marked, pickLockedPlace);
  // A redraw takes the focus with it: it goes back to its place, else to the title.
  if (had) {
    const now = radios().find((radio) => radio.value === had.value);
    if (!now) lockedElement("locked-title").focus();
    else if (now !== had) now.focus();
  }
  lockedElement("locked-folder-hint").textContent =
    lockedText("locked.path_example", { example: LOCKED.look.example });
}

function renderLocked() {
  // The copy or restore that was in the way has ended.
  if (LOCKED.busy && !(EMERGENCY.job && EMERGENCY.job.status === "running") &&
      !(RESTORE.job && RESTORE.job.status === "running")) {
    LOCKED.busy = false;
    LOCKED.error = "";
  }
  const job = LOCKED.job;
  const look = LOCKED.look || {};
  // Once the copy is made or cancelled, or the card closed, the words are not kept.
  if (!LOCKED.open || (job && (job.status === "done" || job.status === "stopped"))) {
    clearLockedWords();
  }
  const readOnly = Boolean(APP_STATE && APP_STATE.read_only) || look.blocked === "read_only";
  const shown = LOCKED.open && (Boolean(job) || !(APP_STATE && APP_STATE.read_only));
  const running = lockedRunning();
  const ended = Boolean(job) && !running;
  const screen = shown && !job ? LOCKED.screen : "";
  const lost = running && LOCKED.lost;
  const open = lockedElement("btn-locked-open");
  open.hidden = readOnly || shown;
  open.setAttribute("aria-expanded", shown ? "true" : "false");
  setLine("locked-last", shown || readOnly ? "" : lockedLastText());
  showIf("locked-read-only", readOnly && !job);
  showIf("locked-view", shown);
  const chosen = screen === "place" ? lockedChosen() : "";
  const answer = screen === "place" ? lockedAnswer(chosen) : null;
  const looking = screen === "place" && !LOCKED.error && (!LOCKED.look || look.looking);
  const placing = screen === "place" && Boolean(LOCKED.look) && !look.blocked;
  let title = "";
  if (screen) title = i18nText(LOCKED_SCREENS[screen]);
  else if (running) title = i18nText("locked.running_title");
  else if (job && job.status === "failed") title = i18nText("locked.failed_title");
  setLine("locked-title", title);
  let now = "";
  let facts = [];
  if (lost) {
    now = i18nText("locked.lost");
  } else if (running) {
    now = i18nText(LOCKED_STEPS[job.step]);
    facts = LOCKED.notice.concat(i18nText("locked.keep_open"));
  } else if (ended) {
    now = lockedOutcome(job)[0];
    facts = lockedEndFacts(job);
  } else if (screen === "place") {
    if (looking) now = i18nText("locked.looking");
    else if (look.blocked) now = look.message;
    else if (LOCKED.pending && LOCKED.pending.folder === chosen) {
      now = i18nText("locked.checking_folder");
    }
    facts = lockedPlaceFacts(chosen);
    if (LOCKED.again && LOCKED.again === chosen) {
      facts.push(lockedText("locked.press_again", { button: i18nText("locked.next") }));
    }
  } else if (screen === "type") {
    now = LOCKED.starting ? i18nText("emergency.step_preparing") : LOCKED.good;
  } else if (screen === "new") {
    if (LOCKED.copied) {
      now = i18nText(LOCKED.copied === "failed" ? "locked.copy_failed" : "locked.copied");
    }
    if (LOCKED.copied === "ok" && onWindows()) {
      now += " " + i18nText("locked.copied_windows");
    }
    facts = [i18nText("locked.new_warning"),
      lockedText("locked.new_keep", { sheet: LOCKED.sheet })];
  }
  sayLine("locked-now", now);
  // The facts are about to be hidden: the focus on them would be lost.
  if (lost && document.activeElement === lockedElement("locked-facts")) {
    lockedElement("locked-now").focus();
  }
  sayLine("locked-stalled",
    running && !lost && job.stalled_seconds ? i18nText("locked.stalled") : "");
  sayLine("locked-error", LOCKED.error ||
    (answer && answer.state === "refused" ? answer.message : ""));
  showIf("locked-bar", running && !lost);
  const amount = running && !lost ? emergencyProgress(job, "locked-bar") : "";
  setLine("locked-amount", amount);
  renderLockedPlaces(placing);
  showIf("locked-words-box", screen === "type");
  setLine("locked-type-what", screen === "type" ? lockedTypeWhat() : "");
  const missing = ended && job.status === "done" ? lockedMissing(job) : [];
  setLine("locked-missing-title",
    missing.length ? pluralText("emergency.missing", job.missing_total, {}) : "");
  showLines("locked-missing", missing, "li");
  showLines("locked-facts", facts);
  // Read aloud once the folder is judged, or once the look ends with no place chosen: the
  // box itself is drawn again at every change. A press that waits reads it by the focus.
  const judged = answer ? answer.state !== "refused"
    : placing && !look.looking && !chosen;
  const speaks = screen === "place" && judged && LOCKED.awaited !== chosen;
  // Asked even when silent: another folder forgets what was said of the former one.
  const line = screen === "place"
    ? lockedToSay(chosen, speaks ? facts : [], lockedEverywhere()) : "";
  sayLine("locked-said", speaks ? line : "");
  if (!speaks) LOCKED.told.line = "";
  setLine("locked-sheet-number",
    screen === "new" ? lockedText("locked.sheet_number", { sheet: LOCKED.sheet }) : "");
  showLines("locked-words-list", screen === "new" ? LOCKED.words || [] : [], "li");
  renderLockedSheet();
  const blocked = screen === "place" && look.blocked ? look.detail || "" : "";
  const failed = ended && ["disk", "other"].includes(job.reason) ? job.detail || "" : blocked;
  showIf("locked-detail", Boolean(failed));
  lockedElement("locked-detail-text").textContent = failed;
  const first = !lockedLast() && !LOCKED.sheet;
  showIf("btn-locked-next", placing);
  showIf("btn-locked-new-first", screen === "type" && first);
  showIf("btn-locked-new", screen === "type" && !first);
  showIf("btn-locked-make", screen === "type");
  lockedElement("btn-locked-make").className = first ? "btn" : "btn btn-primary";
  ["btn-locked-make", "btn-locked-new", "btn-locked-new-first"]
    .forEach((id) => { lockedElement(id).disabled = LOCKED.starting; });
  ["btn-locked-print", "locked-print-hint", "btn-locked-copy", "btn-locked-kept",
    "locked-care"].forEach((id) => showIf(id, screen === "new"));
  const stop = lockedElement("btn-locked-stop");
  stop.hidden = !(running && !lost && (job.can_stop || job.stopping));
  stop.disabled = running && (job.stopping || LOCKED.stopping);
  stop.textContent = i18nText(stop.disabled ? "emergency.cancelling" : "emergency.cancel");
  showIf("btn-locked-retry", ended && job.status !== "done");
  showIf("btn-locked-folders", screen === "place" &&
    ["profile_damaged", "no_vault", "folders_missing"].includes(look.blocked));
  // Also beside the places: a stick plugged in after the look is found by another one.
  showIf("btn-locked-again", lost || placing ||
    (screen === "place" && Boolean(look.blocked || (!LOCKED.look && LOCKED.error))));
  showIf("btn-locked-close", shown && !running);
}

async function measureLocked(asked, folder) {
  let measure;
  try {
    measure = await apiCall("/api/locked/measure", "POST", { folder: folder }, true);
  } catch (_err) {
    // A courtesy: the copy never waits for it.
    measure = { measured: false };
  }
  while (RESTORE.held) await RESTORE.held;
  if (asked !== LOCKED.folderAsked) return;
  LOCKED.measure = measure;
  renderLocked();
}

// Whether the folder can receive the copy, and what is true of it. Null when unknown.
function checkLockedFolder(folder) {
  const asked = ++LOCKED.folderAsked;
  LOCKED.folder = LOCKED.measure = null;
  LOCKED.error = "";
  const promise = (async () => {
    let answer = null;
    let error = "";
    try {
      answer = await apiCall("/api/locked/folder", "POST", { folder: folder }, true);
    } catch (err) {
      error = panelError(err);
    }
    while (RESTORE.held) await RESTORE.held;
    if (asked !== LOCKED.folderAsked) return null;
    LOCKED.pending = null;
    LOCKED.error = error;
    if (answer) LOCKED.folder = { asked: folder, answer: answer };
    renderLocked();
    if (answer && answer.state !== "refused") measureLocked(asked, answer.folder);
    return answer;
  })();
  LOCKED.pending = { folder: folder, promise: promise };
  renderLocked();
  return promise;
}

function pickLockedPlace(path) {
  if (LOCKED.picked === path) return;
  LOCKED.picked = path;
  LOCKED.folderAsked += 1;
  LOCKED.folder = LOCKED.measure = LOCKED.pending = null;
  LOCKED.error = LOCKED.again = "";
  if (lockedChosen()) checkLockedFolder(lockedChosen());
  else renderLocked();
}

function showLockedScreen(screen) {
  LOCKED.screen = screen;
  LOCKED.error = "";
  renderLocked();
  lockedElement("locked-title").focus();
}

async function nextLocked() {
  const folder = lockedChosen();
  const asked = LOCKED.asked;
  let answer = lockedAnswer(folder);
  // A refusal is asked for again: the disk may be back.
  if (answer && answer.state === "refused") answer = null;
  if (!answer) {
    LOCKED.awaited = folder;
    const pending = LOCKED.pending && LOCKED.pending.folder === folder
      ? LOCKED.pending.promise : checkLockedFolder(folder);
    answer = await pending;
    LOCKED.awaited = null;
    // Another folder or another screen meanwhile: this press is forgotten.
    if (!answer || asked !== LOCKED.asked || LOCKED.screen !== "place" ||
        folder !== lockedChosen() || answer.state === "refused") return;
    // What was just learnt is read before going on.
    if (lockedWarns(answer)) {
      LOCKED.again = folder;
      LOCKED.reading = true;
      renderLocked();
      LOCKED.reading = false;
      lockedElement("locked-facts").focus();
      return;
    }
  }
  if (answer.state === "refused") return;
  // The place is settled: a look still under way is left there.
  LOCKED.asked += 1;
  if (LOCKED.look) LOCKED.look.looking = false;
  LOCKED.accepted = answer.folder;
  showLockedScreen("type");
}

// The choice is made once it is shown: a later look never moves it.
function keepLockedChoice(answer) {
  if (LOCKED.picked === null && !answer.blocked && answer.places.length) {
    LOCKED.picked = answer.places[0].path;
  }
  const known = answer.places.some((place) => place.path === LOCKED.picked);
  // A folder asked for before, no longer among the places, is the other one.
  if (LOCKED.picked && !known) {
    lockedElement("inp-locked-folder").value = LOCKED.picked;
    LOCKED.picked = "";
  }
}

// The places first, at once; a slow one is asked for again. "kept" is a refusal to leave said.
async function lookLocked(kept) {
  const asked = ++LOCKED.asked;
  LOCKED.look = LOCKED.folder = LOCKED.measure = LOCKED.pending = null;
  LOCKED.folderAsked += 1;
  LOCKED.error = kept || "";
  LOCKED.again = "";
  LOCKED.notice = [];
  forgetTold();
  renderLocked();
  try {
    for (let look = 0; look < LOCKED_LOOKS; look += 1) {
      const answer = await apiCall("/api/locked/look", "POST", {}, true);
      if (asked !== LOCKED.asked) return;
      if (look === LOCKED_LOOKS - 1) answer.looking = false;
      while (RESTORE.held) await RESTORE.held;
      if (asked !== LOCKED.asked) return;
      LOCKED.look = answer;
      if (answer.job) {
        const title = lockedElement("locked-title");
        const held = document.activeElement === title;
        // Ended in another tab: it is the last copy from now on.
        lockedMadeNow(answer.job);
        adoptLockedJob(answer.job);
        // An ended copy empties the title: the focus would fall out of the card.
        if (held && !title.textContent) lockedElement("locked-now").focus();
        return;
      }
      keepLockedChoice(answer);
      renderLocked();
      const chosen = lockedChosen();
      if (!answer.blocked && !kept && chosen && !lockedAnswer(chosen) && !LOCKED.pending) {
        checkLockedFolder(chosen);
      }
      if (!answer.looking) return;
      await lockedPause();
      if (asked !== LOCKED.asked) return;
    }
  } catch (err) {
    if (asked !== LOCKED.asked) return;
    LOCKED.error = panelError(err);
    renderLocked();
  }
}

// The places of an ended copy read back: they tell whether it is in Downloads.
async function readLockedPlaces() {
  const asked = LOCKED.asked;
  try {
    const answer = await apiCall("/api/locked/look", "POST", {}, true);
    while (RESTORE.held) await RESTORE.held;
    if (asked !== LOCKED.asked) return;
    LOCKED.look = answer;
    renderLocked();
  } catch (_err) {
    // The end of the copy is said without it.
  }
}

// The names of the places come from the panel: they are read again in its new language.
// The shown ones stay until the whole answer is there, and nothing else is forgotten.
async function rereadLockedPlaces() {
  const asked = LOCKED.asked;
  const stale = () => asked !== LOCKED.asked || Boolean(LOCKED.job);
  try {
    for (let look = 1; look <= LOCKED_LOOKS; look += 1) {
      const answer = await apiCall("/api/locked/look", "POST", {}, true);
      while (RESTORE.held) await RESTORE.held;
      if (stale() || answer.job) return;
      if (answer.looking && look < LOCKED_LOOKS) {
        await lockedPause();
        if (stale()) return;
        continue;
      }
      answer.looking = false;
      LOCKED.look = answer;
      keepLockedChoice(answer);
      renderLocked();
      // The sentence of a refused folder is the panel's too: it is asked for again.
      const chosen = lockedChosen();
      const judged = lockedAnswer(chosen);
      if (LOCKED.screen === "place" && !answer.blocked && chosen && !LOCKED.pending &&
          (!judged || judged.state === "refused")) {
        checkLockedFolder(chosen);
      }
      return;
    }
  } catch (_err) {
    // The former names stay: "Look again" is still there.
  }
}

// After a change of language. The words and the choices are left as they are.
function relabelLocked() {
  // Written in the former language.
  LOCKED.error = "";
  LOCKED.notice = LOCKED.notice.length && LOCKED.job
    ? [lockedText("locked.running_folder", { folder: LOCKED.job.folder })] : [];
  if (LOCKED.good && LOCKED.goodSheet) LOCKED.good = lockedSheetSaid(LOCKED.goodSheet);
  // Facts already heard are not read aloud again because their words changed.
  LOCKED.reading = true;
  renderLocked();
  LOCKED.reading = false;
  if (!LOCKED.open || LOCKED.job) return;
  if (LOCKED.look) rereadLockedPlaces();
  else lookLocked();
}

function adoptLockedJob(job) {
  LOCKED.job = job;
  LOCKED.open = true;
  // New words still on the screen are not kept through a copy.
  LOCKED.words = null;
  LOCKED.copied = "";
  renderLocked();
  if (job.status === "running") followLocked();
  else if (job.status === "done" && !LOCKED.look) readLockedPlaces();
  // Ended while this page was not following it.
  if (job.status !== "running") refreshBackupCard(job);
}

function lockedMadeNow(job) {
  // A copy of folders that are no longer in use is not the last one of those of now.
  if (job.status !== "done" || !job.current) return;
  LOCKED.made = { date: job.date, folder: job.folder, sheet: job.sheet };
}

async function announceLockedEnd(inside) {
  lockedMadeNow(LOCKED.job);
  refreshBackupCard(LOCKED.job);
  renderLocked();
  renderEmergency();
  renderRestore();
  await announceEnd(LOCKED, inside, "locked-now", lockedOutcome);
}

function followLocked() {
  if (!LOCKED.look) readLockedPlaces();
  return followJob(LOCKED, { path: "/api/locked/progress", card: "locked-card",
    pause: lockedPause, render: renderLocked, ended: announceLockedEnd });
}

// For the two other cards: a locked copy holds the panel, say it and follow it.
async function followRunningLocked(refusal) {
  const job = await apiCall("/api/locked/progress", "GET", null, true);
  if (job.status === "running") adoptLockedJob(job);
  return refusal + " " + lockedText("restore.busy_copy", { card: i18nText("locked.title") });
}

// Another copy or restore holds the panel: say which, and follow it.
async function showLockedBusy(code, refusal) {
  try {
    if (code === "copy_running") {
      LOCKED.error = refusal + " " +
        lockedText("restore.busy_copy", { card: i18nText("emergency.title") });
      const copy = await apiCall("/api/emergency/progress", "GET", null, true);
      if (copy.status === "running") {
        adoptEmergencyJob(copy);
        LOCKED.busy = true;
      }
    } else {
      LOCKED.error = refusal + " " +
        lockedText("restore.busy_restore", { card: i18nText("restore.title") });
      const restore = await apiCall("/api/restore/progress", "GET", null, true);
      if (restore.status === "running") {
        adoptRestoreJob(restore);
        LOCKED.busy = true;
      }
    }
  } catch (err) {
    LOCKED.error = panelError(err);
  }
}

async function lockedRefused(err) {
  const problem = err.code === "words" && err.payload && err.payload.problem;
  const message = problem ? wordsProblem(err.payload) : panelError(err);
  if (err.code === "job_running") {
    try {
      const job = await apiCall("/api/locked/progress", "GET", null, true);
      if (job.status !== "none") {
        // The copy running may not be the one just asked for: say so, and where it goes.
        LOCKED.notice = [message,
          lockedText("locked.running_folder", { folder: job.folder })];
        adoptLockedJob(job);
        // The notice is the first line of the facts: the focus reads it.
        lockedElement("locked-facts").focus();
        return;
      }
    } catch (_err) {
      // The refusal is said below.
    }
    LOCKED.error = message;
  } else if (err.code === "copy_running" || err.code === "restore_running") {
    await showLockedBusy(err.code, message);
  } else if (["no_vault", "folders_missing", "profile_damaged"].includes(err.code)) {
    LOCKED.screen = "place";
    await lookLocked(message);
    lockedElement("locked-title").focus();
    return;
  } else if (err.code !== "words" &&
      (err.status === 400 || ["fat32", "full"].includes(err.code))) {
    // The place cannot take the copy: another one is chosen, the words stay.
    LOCKED.screen = "place";
    LOCKED.folderAsked += 1;
    LOCKED.folder = LOCKED.measure = LOCKED.pending = null;
    const room = err.code === "full" ? err.payload || {} : {};
    LOCKED.error = room.needed ? message + " " + lockedText(room.where === "computer"
      ? "locked.full_need_computer" : "emergency.full_need",
    { needed: archiveSize(room.needed), free: archiveSize(room.free) }) : message;
    renderLocked();
    lockedElement("locked-title").focus();
    return;
  } else {
    LOCKED.error = message;
  }
  renderLocked();
  lockedElement("inp-locked-words").focus();
}

// The sentence of words that are right: their sheet, and what it differs from.
function lockedSheetSaid(sheet) {
  // Kept to say it again in another language without sending the words.
  LOCKED.goodSheet = sheet;
  if (LOCKED.sheet && sheet !== LOCKED.sheet) {
    LOCKED.warned = sheet;
    return lockedText("locked.sheet_other_than_new", { sheet: LOCKED.sheet, typed: sheet });
  }
  const last = lockedLast();
  const parts = [lockedText("locked.sheet_good", { sheet: sheet })];
  if (last && last.sheet !== sheet) {
    parts.push(lockedText("locked.sheet_other_than_last", { sheet: last.sheet }));
  }
  return parts.join(" ");
}

async function checkTypedWords() {
  const field = lockedElement("inp-locked-words");
  const typed = field.value;
  let answer = null;
  try {
    answer = await apiCall("/api/locked/check", "POST", { words: typed }, true);
  } catch (_err) {
    return;
  }
  while (RESTORE.held) await RESTORE.held;
  // A press under way says it itself, and must not believe it was said.
  if (!answer.ok || field.value !== typed || LOCKED.screen !== "type" || LOCKED.starting) {
    return;
  }
  LOCKED.good = lockedSheetSaid(answer.sheet);
  renderLocked();
}

// Only words that are right are said while typing: the problems wait for the button.
function lockedWordsTyped() {
  clearTimeout(LOCKED.checkTimer);
  LOCKED.good = LOCKED.error = "";
  LOCKED.busy = false;
  LOCKED.warned = 0;
  renderLocked();
  const count = lockedElement("inp-locked-words").value
    .split(/[^\p{L}]+/u).filter(Boolean).length;
  if (count >= LOCKED_WORDS) {
    LOCKED.checkTimer = setTimeout(checkTypedWords, LOCKED_CHECK_MS);
  }
}

async function makeLocked() {
  if (LOCKED.starting || LOCKED.screen !== "type") return;
  const field = lockedElement("inp-locked-words");
  const typed = field.value;
  const folder = LOCKED.accepted;
  const asked = LOCKED.asked;
  const stale = () => asked !== LOCKED.asked || field.value !== typed;
  clearTimeout(LOCKED.checkTimer);
  LOCKED.starting = true;
  LOCKED.busy = false;
  LOCKED.error = "";
  LOCKED.notice = [];
  // The buttons are about to be disabled: the focus would be lost with them.
  lockedElement("locked-now").focus();
  renderLocked();
  let job = null;
  try {
    const answer = await apiCall("/api/locked/check", "POST", { words: typed }, true);
    if (stale()) {
      LOCKED.starting = false;
      renderLocked();
      return;
    }
    if (!answer.ok) {
      LOCKED.good = "";
      LOCKED.error = wordsProblem(answer);
      LOCKED.starting = false;
      renderLocked();
      field.focus();
      return;
    }
    const unsaid = LOCKED.sheet && answer.sheet !== LOCKED.sheet &&
      LOCKED.warned !== answer.sheet;
    LOCKED.good = lockedSheetSaid(answer.sheet);
    // Words of another sheet than the one just made are said before starting.
    if (unsaid) {
      LOCKED.starting = false;
      renderLocked();
      return;
    }
    // A first copy, or one made with the words drawn in this page.
    const keepSheet = !lockedLast() || answer.sheet === LOCKED.sheet;
    job = await apiCall("/api/locked/start", "POST",
      { folder: folder, words: typed }, true);
    LOCKED.keepSheet = keepSheet;
  } catch (err) {
    LOCKED.starting = false;
    if (asked === LOCKED.asked) await lockedRefused(err);
    else renderLocked();
    return;
  }
  LOCKED.starting = false;
  LOCKED.stopping = false;
  LOCKED.asked += 1;
  LOCKED.good = "";
  adoptLockedJob(job);
  lockedElement("locked-now").focus();
  // A very small copy can have ended before its first answer.
  if (job.status !== "running") await announceLockedEnd(false);
}

async function newLockedWords() {
  if (LOCKED.drawing || LOCKED.starting || LOCKED.screen !== "type") return;
  LOCKED.drawing = true;
  LOCKED.busy = false;
  const asked = LOCKED.asked;
  let answer = null;
  let error = "";
  try {
    answer = await apiCall("/api/locked/words", "POST", {}, true);
  } catch (err) {
    error = panelError(err);
  }
  if (asked !== LOCKED.asked) return;
  LOCKED.drawing = false;
  if (!answer) {
    LOCKED.error = error;
    renderLocked();
    return;
  }
  clearLockedWords();
  LOCKED.words = answer.words;
  LOCKED.sheet = answer.sheet;
  LOCKED.kept = false;
  LOCKED.warned = 0;
  showLockedScreen("new");
}

// The words leave the page: the list, the sheet and the variable that held them.
function keptLockedWords() {
  clearLockedWords();
  LOCKED.kept = true;
  showLockedScreen("type");
}

async function copyLockedWords() {
  if (!LOCKED.words) return;
  let copied = "ok";
  try {
    await navigator.clipboard.writeText(LOCKED.words.join(" "));
  } catch (_err) {
    copied = "failed";
  }
  if (!LOCKED.words) return;
  LOCKED.copied = copied;
  renderLocked();
}

async function stopLocked() {
  // The button is about to be disabled: the focus would be lost with it.
  lockedElement("locked-now").focus();
  LOCKED.stopping = true;
  renderLocked();
  try {
    const answer = await apiCall("/api/locked/cancel", "POST", {}, true);
    // The end is left to the loop that follows the copy: it announces it.
    if (answer.status === "running") LOCKED.job = answer;
  } catch (err) {
    LOCKED.error = panelError(err);
  }
  LOCKED.stopping = false;
  renderLocked();
}

function dropLockedJob() {
  return dropJob(LOCKED, "/api/locked/close", adoptLockedJob, renderLocked);
}

async function closeLocked() {
  if (!await dropLockedJob()) return;
  forgetLocked();
  renderLocked();
  const open = lockedElement("btn-locked-open");
  if (!open.hidden) open.focus();
}

function openLocked() {
  forgetLocked();
  LOCKED.open = true;
  lookLocked();
  lockedElement("locked-title").focus();
}

// After a failure or a cancel: the place is chosen again, the typed words are still there.
async function retryLocked() {
  const folder = LOCKED.job && LOCKED.job.folder;
  if (!await dropLockedJob()) return;
  LOCKED.job = null;
  LOCKED.screen = "place";
  LOCKED.picked = folder || null;
  lookLocked();
  lockedElement("locked-title").focus();
}

// Leaving the page takes the words with it, on both cards.
function leaveWithWords() {
  clearLockedWords();
  if (LOCKED.screen === "new") LOCKED.screen = "type";
  // A refusal can quote a typed word.
  LOCKED.error = RESTORE.error = "";
  closeOpened();
  clearRestoreWords();
  renderLocked();
  renderRestore();
}

function wireLocked() {
  // The second click of a double click and a key held down are not a press.
  const on = (id, act) => {
    const button = lockedElement(id);
    button.addEventListener("click", (event) => {
      if (!(event && event.detail > 1)) act();
    });
    button.addEventListener("keydown", (event) => {
      if (event && event.repeat && ["Enter", " "].includes(event.key)) event.preventDefault();
    });
  };
  const enter = (field, act) => field.addEventListener("keydown", (event) => {
    if (!event || event.key !== "Enter" || event.repeat || event.isComposing) return;
    event.preventDefault();
    act();
  });
  const card = lockedElement("locked-card");
  card.addEventListener("pointerdown", holdRestore);
  card.addEventListener("keydown", holdRestore);
  on("btn-locked-open", openLocked);
  on("btn-locked-next", nextLocked);
  on("btn-locked-new-first", newLockedWords);
  on("btn-locked-new", newLockedWords);
  on("btn-locked-make", makeLocked);
  on("btn-locked-print", () => window.print());
  on("btn-locked-copy", copyLockedWords);
  on("btn-locked-kept", keptLockedWords);
  on("btn-locked-stop", stopLocked);
  on("btn-locked-close", closeLocked);
  on("btn-locked-retry", retryLocked);
  on("btn-locked-folders", () => activateTab("vaults", true));
  on("btn-locked-again", () => {
    const held = Boolean(LOCKED.job);
    if (held) followLocked();
    else lookLocked();
    lockedElement(held ? "locked-now" : "locked-title").focus();
  });
  const folder = lockedElement("inp-locked-folder");
  folder.addEventListener("input", () => {
    // What is typed stays the choice, even when places arrive after it.
    LOCKED.picked = "";
    LOCKED.folderAsked += 1;
    LOCKED.folder = LOCKED.measure = LOCKED.pending = null;
    LOCKED.error = LOCKED.again = "";
    renderLocked();
  });
  enter(folder, nextLocked);
  const words = lockedElement("inp-locked-words");
  words.addEventListener("input", lockedWordsTyped);
  enter(words, makeLocked);
  window.addEventListener("pagehide", leaveWithWords);
  renderLocked();
}
"""
