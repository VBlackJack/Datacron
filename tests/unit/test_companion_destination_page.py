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
"""The page side of choosing where the backups go: the card, the review and the save."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from datacron.companion.api import companion_i18n_bundle
from datacron.companion.ui import render_companion_html

from .test_audit_20261221_companion import _run_page, needs_node

pytestmark = needs_node

_HOME: dict[str, str] = companion_i18n_bundle("en")["home"]
_WORDS: dict[str, str] = companion_i18n_bundle("en")["backups"]
_APP: dict[str, str] = companion_i18n_bundle("en")["app"]

# A card with a backup on a disk, the answers of the three routes and a few helpers.
_SETUP = r"""
const card = (more) => Object.assign({ state: "ok", can_choose: true,
  destination: { path: "H:/Saved", synced: false, light: false, local_folder: null } },
more || {});
const show = (view, readOnly) => {
  STATE.backup = view; APP_STATE.backup = view; renderBackup(view, readOnly);
};
const review = (folder, more) => Object.assign({ folder: folder, exists: true, kind: "disk",
  question: true, uploads: null, synced: false, moved: false, files: 3, bytes: 4096, kept: 12,
  documents: null, git: null, secrets: null, with_history: true, light: false,
  local_folder: null, local_refused: false, needs_yes: false, left_behind: null,
  replaced: [], settings_hash: "h1", review: "r-" + folder }, more || {});
const synced = (folder, more) => review(folder, Object.assign({ kind: "synced", question: false,
  synced: true, git: false, secrets: 0, needs_yes: true }, more || {}));
let answer = (body) => [200, review(body.destination, { uploads: body.uploads })];
routes["/api/backup/destination/check"] = (body) => answer(body);
routes["/api/backup/destinations"] = () => [200, { current: null, look_again: true,
  example: "E:/Datacron Backups", rows: [
    { kind: "removable", path: "H:/Saved", synced: false, current: true },
    { kind: "onedrive", path: "C:/OneDrive/Backups", synced: true, current: false }] }];
const sent = (path) => calls.filter((c) => c[0] === path).map((c) => c[1]);
const proposal = async (index) => {
  byId("backup-dest-rows").children[index].listeners.click.forEach((fn) => fn());
  await settle();
};
const change = async (id, checked) => {
  byId(id).checked = checked;
  byId(id).listeners.change.forEach((fn) => fn());
  await settle();
};
const said = (id) => byId(id).textContent;
const buttons = () => ["btn-backup-run", "btn-backup-accept", "btn-backup-choose"]
  .map((id) => byId(id).hidden ? null : [said(id), byId(id).className]);
const facts = () => byId("backup-review-facts").children.map((line) => line.textContent);
"""


def _page(tmp_path: Path, scenario: str) -> dict[str, Any]:
    return _run_page(tmp_path, _SETUP + scenario)


def test_the_card_offers_the_choice_that_each_state_needs(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show({ state: "none", can_choose: true, command: "datacron backup configure" });
out.none = [said("backup-status"), buttons(), byId("backup-command").hidden,
  byId("btn-copy-backup-command").hidden, byId("row-backup-run").hidden];
show(card());
out.ok = [said("backup-destination"), buttons()];
show(card({ state: "failed", reason: "Refused.", way_out: "accept" }));
out.accept = buttons();
show(card({ state: "failed", reason: "Inside.", way_out: "destination" }));
out.other = buttons();
show(card({ state: "failed", reason: "Full.", way_out: "retry" }));
out.retry = buttons();
show(card({ state: "failed", reason: "Refused.", way_out: "accept" }), true);
out.readOnly = [buttons(), said("backup-destination"), byId("row-backup-run").hidden];
show(card({ documents_excluded: true, docs_command: "datacron backup configure --x" }));
out.documents = [said("backup-scope"), byId("backup-docs-command").hidden,
  byId("btn-copy-docs-command").hidden];
""",
    )

    choose = [_HOME["backup_choose"], "btn btn-primary"]
    change = [_HOME["backup_change"], "btn"]
    # Its label is written by the translation of the markup, which this DOM does not walk.
    accept = ["", "btn btn-primary"]
    assert out["none"] == [_HOME["backup_none_choose"], [None, None, choose], True, True, False]
    assert out["ok"] == ["Backups go to H:/Saved.", [["Back up now", "btn"], None, change]]
    assert out["accept"] == [None, accept, change]
    assert out["other"] == [None, None, [_HOME["backup_change"], "btn btn-primary"]]
    assert out["retry"] == [["Try again", "btn btn-primary"], None, change]
    assert out["readOnly"] == [[None, None, None], "Backups go to H:/Saved.", True]
    assert out["documents"][0].endswith(_HOME["backup_docs_choose"])
    assert out["documents"][1:] == [True, True]


def test_a_folder_that_is_not_there_is_one_quiet_state(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const known = { date: "2026-12-01T10:00:00+00:00", folder: "H:/Saved", only_local: false };
const gone = (more, view) => card(Object.assign({ place: "absent", last_known: known,
  away: Object.assign({ normal: true, tried_at: null }, more),
  last_copy: { date: known.date, folder: known.folder, why: "unreachable" } }, view || {}));
const read = () => [said("backup-status"), said("backup-badge"),
  byId("backup-badge").className, byId("backup-status").getAttribute("role"),
  byId("backup-card").getAttribute("data-state"), buttons()[0]];
show(gone({}, { state: "late" }));
out.normal = read();
out.last = said("backup-last");
const run = byId("btn-backup-run");
out.described = [run.getAttribute("aria-describedby")];
setLockExplanation(run, "app.disabled_checking");
clearLockExplanation(run);
out.described.push(run.getAttribute("aria-describedby"));
show(gone({ normal: false, tried_at: known.date },
  { state: "failed", way_out: "retry", reason: "WinError" }));
out.tried = read();
show(gone({}), true);
out.readOnly = said("backup-status");
show(card());
out.described.push(run.getAttribute("aria-describedby"));
""",
    )

    there = f"{_HOME['backup_away']} {_HOME['backup_away_normal']}"
    quiet = ["Folder not there", "badge", None, "away", ["Back up now", "btn"]]
    assert out["normal"] == [there, *quiet]
    assert out["last"].startswith("Last complete copy: ")
    assert "days ago), in H:/Saved." in out["last"]
    assert "not offered" not in out["last"]
    assert out["tried"][0].startswith(_HOME["backup_away"] + " A backup tried (")
    assert out["tried"][0].endswith("did not find this folder and saved nothing.")
    assert "WinError" not in out["tried"][0]
    assert out["tried"][1:] == quiet
    assert out["readOnly"] == f"{_HOME['backup_away_plain']} {_HOME['backup_away_normal']}"
    assert out["described"] == ["backup-status", "backup-status", None]


def test_answers_never_follow_from_one_folder_to_another(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show(card());
await click("btn-backup-choose");
out.rows = byId("backup-dest-rows").children.map((b) => b.textContent);
out.hint = said("backup-dest-hint");
await proposal(0);
out.asked = [byId("backup-question").hidden, byId("rad-backup-uploads-yes").checked,
  byId("rad-backup-uploads-no").checked];
await change("rad-backup-uploads-no", true);
let during = null;
answer = (body) => { during = byId("backup-review").hidden; return [200,
  synced(body.destination)]; };
await proposal(1);
out.during = during;
out.sent = sent("/api/backup/destination/check");
byId("inp-backup-dest").listeners.input.forEach((fn) => fn());
out.typed = byId("backup-review").hidden;
""",
    )

    assert out["rows"] == [
        "Removable disk: H:/Saved (in use now)",
        "OneDrive: C:/OneDrive/Backups",
    ]
    assert "E:/Datacron Backups" in out["hint"]
    assert out["asked"] == [False, False, False]
    nothing = {"answered_for": None, "uploads": None, "documents": None}
    assert out["sent"] == [
        {"destination": "H:/Saved", **nothing},
        {"destination": "H:/Saved", **nothing, "answered_for": "H:/Saved", "uploads": False},
        {"destination": "C:/OneDrive/Backups", **nothing},
    ]
    assert out["during"] is True
    assert out["typed"] is True


def test_a_synced_folder_is_saved_only_after_the_whole_review_and_a_yes(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
answer = (body) => [200, synced(body.destination, { exists: false, secrets: 2,
  documents: { count: 4, bytes: 2048, chosen: true },
  left_behind: { count: 2, folder: "H:/Saved" } })];
routes["/api/backup/destination"] = () => [200, { status: "saved", folder: "C:/Cloud",
  synced: true, moved: false, left_behind: null, replaced: [] }];
show(card());
await click("btn-backup-choose");
byId("inp-backup-dest").value = "C:/Cloud";
await click("btn-backup-dest-check");
out.facts = facts();
out.yes = [byId("row-backup-yes").hidden, byId("chk-backup-yes").checked,
  said("backup-yes-label")];
out.documents = [byId("row-backup-docs").hidden, byId("chk-backup-docs").checked,
  said("backup-docs-label")];
await click("btn-backup-dest-save");
out.refused = [said("err-chk-backup-yes"), sent("/api/backup/destination").length];
byId("chk-backup-yes").checked = true;
await click("btn-backup-dest-save");
out.body = sent("/api/backup/destination")[0];
out.after = [byId("backup-choice").hidden, said("backup-result")];
""",
    )

    assert out["facts"] == [
        _WORDS["review_create"],
        "Each backup takes 3 files, 4 KB before compression.",
        _WORDS["review_kept"].format(count=12),
        _WORDS["review_synced"],
        _WORDS["review_git_none"],
        _WORDS["review_history"],
        "2 lines look like a password or a key.",
        _WORDS["review_searched"],
        "2 earlier archives stay in H:/Saved: nothing is deleted.",
    ]
    assert out["yes"] == [False, False, _WORDS["yes_label"].format(folder="C:/Cloud")]
    assert out["documents"] == [False, True, "Also save the 4 other files of your vault (2 KB)"]
    assert out["refused"] == [_WORDS["yes_required"], 0]
    assert out["body"] == {
        "destination": "C:/Cloud",
        "answered_for": "C:/Cloud",
        "uploads": None,
        "documents": True,
        "accept": True,
        "settings_hash": "h1",
        "review": "r-C:/Cloud",
    }
    assert out["after"] == [True, _WORDS["saved"].format(folder="C:/Cloud")]


def test_the_refusal_of_an_older_yes_opens_on_the_folder_in_use(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
answer = (body) => [200, synced(body.destination, { git: true, light: true,
  with_history: false, local_folder: "C:/Local" })];
show(card({ state: "failed", reason: "Refused.", way_out: "accept" }));
await click("btn-backup-accept");
out.sent = sent("/api/backup/destination/check")[0].destination;
out.facts = facts();
out.open = byId("btn-backup-accept").getAttribute("aria-expanded");
await click("btn-backup-dest-cancel");
out.closed = [byId("backup-choice").hidden,
  byId("btn-backup-accept").getAttribute("aria-expanded")];
""",
    )

    assert out["sent"] == "H:/Saved"
    assert _WORDS["review_git_found"] in out["facts"]
    assert _WORDS["review_light"].format(local="C:/Local") in out["facts"]
    assert _WORDS["review_secrets_none"] in out["facts"]
    assert out["open"] == "true"
    assert out["closed"] == [True, "false"]


def test_the_complete_copies_left_on_this_computer_are_named(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show(card({ destination: { path: "C:/Cloud", synced: true, light: true,
  local_folder: "C:/Local" }, last_copy: { date: "2026-12-20T10:00:00+00:00",
  folder: "C:/Local", light_folder: "C:/Cloud" } }));
await click("btn-backup-choose");
byId("inp-backup-dest").value = "E:/New";
answer = (body) => [200, review(body.destination, { local_stay: "C:/Former" })];
await click("btn-backup-dest-check");
out.named = facts();
// The server alone knows where the local copies are: the card adds none of its own.
answer = (body) => [200, review(body.destination, { local_stay: null })];
await click("btn-backup-dest-check");
out.none = facts();
""",
    )

    assert _WORDS["review_local_stay"].format(local="C:/Former") in out["named"]
    start = _WORDS["review_local_stay"].split("{local}")[0]
    assert not [fact for fact in out["none"] if fact.startswith(start)]


def test_a_folder_that_holds_backups_is_never_said_to_hold_nothing(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const when = "2026-12-20T10:00:00+00:00";
const copy = (more) => Object.assign({ date: when, folder: "H:/Saved" }, more || {});
const waiting = (lastCopy, more) => show(card(Object.assign({ state: "waiting",
  new_destination: false, last_copy: lastCopy }, more || {})));
const read = () => [said("backup-status"), said("backup-last")];
// Disk A, then disk B, then disk A again under one letter.
waiting(copy({ older: true, newer: { date: when, why: "other_disk" } }), { holds_here: true });
out.back = read();
waiting(copy({ why: "other_disk" }));
out.other = read();
waiting(copy({ missing: true }));
out.missing = read();
waiting(copy({ why: "unreachable" }), { away: { normal: false, tried_at: null },
  last_known: { date: when, folder: "H:/Saved", only_local: false } });
out.away = read();
""",
    )

    status, line = out["back"]
    assert status == _HOME["backup_again"]
    assert line.startswith("Older complete copy: ")
    assert _WORDS["why_other_disk"] in line
    assert "cannot be found" not in line
    for name in ("other", "missing"):
        status, line = out[name]
        assert status == _HOME["backup_none_since"], name
        assert line, name
    status, line = out["away"]
    assert _HOME["backup_waiting"] not in status
    assert line.startswith("Last complete copy: ")


def test_a_save_refused_after_a_change_of_vault_says_so(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
routes["/api/backup/destination"] = () => {
  STATE.profile_snapshot.profile.vault_path = "D:/Another";
  return [409, { code: "choice_changed", error: "The vault changed." }];
};
const check = answer;
answer = (body) => body.destination ? check(body)
  : [400, { code: "destination_empty", error: "Type the full path of a folder." }];
show(card());
await click("btn-backup-choose");
byId("inp-backup-dest").value = "E:/New";
await click("btn-backup-dest-check");
await change("rad-backup-uploads-no", true);
await click("btn-backup-dest-save");
out.bar = said("status-error");
out.checks = sent("/api/backup/destination/check").length;
out.open = byId("backup-choice").hidden;
""",
    )

    assert out["bar"].endswith("The vault changed.")
    assert out["checks"] == 2
    assert out["open"] is True


def test_a_failed_search_stays_said_when_the_card_is_drawn_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const list = routes["/api/backup/destinations"];
routes["/api/backup/destinations"] = () => [500, { error: "no list" }];
show(card());
await click("btn-backup-choose");
const read = () => [byId("backup-dest-rows").children.map((c) => c.textContent),
  byId("btn-backup-dest-again").getAttribute("aria-disabled") || null];
out.failed = read();
STATE.backup = card();
await redrawBackup(true);
out.redrawn = read();
routes["/api/backup/destinations"] = list;
byId("backup-dest-rows").children[1].listeners.click.forEach((fn) => fn());
await settle();
out.retried = byId("backup-dest-rows").children.length;
""",
    )

    failed = [[_APP["load_failed"], _APP["retry"]], None]
    assert out["failed"] == failed
    assert out["redrawn"] == failed
    assert out["retried"] == 2


def test_the_question_must_be_answered_and_a_changed_setting_checks_again(
    tmp_path: Path,
) -> None:
    out = _page(
        tmp_path,
        """
routes["/api/backup/destination"] = () => [409, { code: "backup_settings_changed",
  error: "The settings changed." }];
show(card());
await click("btn-backup-choose");
byId("inp-backup-dest").value = "E:/New";
await click("btn-backup-dest-check");
await click("btn-backup-dest-save");
out.unanswered = [said("err-rad-backup-uploads-yes"),
  sent("/api/backup/destination").length];
await change("rad-backup-uploads-yes", true);
await click("btn-backup-dest-save");
const checks = sent("/api/backup/destination/check");
out.again = [checks.length, checks[2]];
out.typed = byId("inp-backup-dest").value;
out.bar = said("status-error");
out.open = [byId("backup-choice").hidden, byId("backup-review").hidden];
""",
    )

    assert out["unanswered"] == [_WORDS["answer_required"], 0]
    assert out["again"] == [
        3,
        {"destination": "E:/New", "answered_for": "E:/New", "uploads": True, "documents": None},
    ]
    assert out["typed"] == "E:/New"
    assert "The settings changed." in out["bar"]
    assert out["open"] == [False, False]


def test_another_vault_or_read_only_mode_closes_the_block(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show(card());
await click("btn-backup-choose");
await click("btn-backup-dest-check");
show(card(), true);
out.closed = [byId("backup-choice").hidden, byId("backup-review").hidden, BACKUP_REVIEW];
""",
    )

    assert out["closed"] == [True, True, None]


def test_the_card_says_that_the_disk_can_be_ejected(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
routes["/api/backup"] = () => [200, { status: "done", problems: 0, notices: [],
  eject: true }];
STATE.backup = card();
await click("btn-backup-run");
out.said = said("backup-result");
""",
    )

    assert out["said"] == f"Backup written. {_HOME['backup_eject']}"


def test_the_review_says_what_stays_and_what_will_follow(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
answer = (body) => [200, synced(body.destination, {
  documents: { count: 0, bytes: 0, chosen: true }, other_disk: { count: 2 },
  local_stay: "C:/Local",
  left_behind: { count: 1, folder: "D:/Old", others: [{ count: 3, folder: "C:/Older" }] } })];
show(card());
await click("btn-backup-choose");
await click("btn-backup-dest-check");
out.facts = facts();
out.documents = [byId("row-backup-docs").hidden, byId("chk-backup-docs").checked,
  said("backup-docs-label")];
""",
    )

    for fact in (
        _WORDS["review_git_none"],
        _WORDS["review_docs_later"],
        _WORDS["review_other_disk_other"].format(count=2),
        _WORDS["review_local_stay"].format(local="C:/Local"),
        "1 earlier archive stays in D:/Old: nothing is deleted.",
        "3 earlier archives stay in C:/Older: nothing is deleted.",
    ):
        assert fact in out["facts"]
    assert out["documents"] == [False, True, _WORDS["docs_label_none"]]


def test_the_review_never_calls_light_archives_complete(tmp_path: Path) -> None:
    for locale, word in (("en", "complete"), ("fr", "compl")):
        assert word not in companion_i18n_bundle(locale)["backups"]["review_kept"]


def test_the_line_of_a_synced_folder_that_is_away_names_the_complete_copy(
    tmp_path: Path,
) -> None:
    out = _page(
        tmp_path,
        """
const when = "2026-12-20T10:00:00+00:00";
show(card({ away: { normal: true, tried_at: null }, place: "absent",
  destination: { path: "P:/Saved", synced: true, light: true, local_folder: "C:/Local" },
  last_known: { date: when, folder: "P:/Saved", only_local: false },
  last_copy: { date: when, folder: "C:/Local", only_local: true } }));
out.last = said("backup-last");
""",
    )

    assert "on this computer only, in C:/Local." in out["last"]
    assert "P:/Saved" not in out["last"]


def test_the_answers_are_locked_while_an_action_runs(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const boxes = ["rad-backup-uploads-yes", "rad-backup-uploads-no", "chk-backup-docs",
  "chk-backup-yes"];
const locked = () => boxes.map((id) => byId(id).disabled);
answer = (body) => { out.during = locked(); return [200, review(body.destination,
  { uploads: body.uploads, documents: { count: 2, bytes: 10,
    chosen: body.documents !== false } })]; };
show(card());
await click("btn-backup-choose");
await click("btn-backup-dest-check");
out.after = locked();
await change("rad-backup-uploads-no", true);
// Changed with no check, as when the panel was busy: what is on screen is checked first.
byId("rad-backup-uploads-no").checked = false;
byId("rad-backup-uploads-yes").checked = true;
await click("btn-backup-dest-save");
out.saved = sent("/api/backup/destination").length;
out.again = sent("/api/backup/destination/check").pop().uploads;
byId("chk-backup-docs").checked = false;
await click("btn-backup-dest-save");
out.documents = [sent("/api/backup/destination").length,
  sent("/api/backup/destination/check").pop().documents];
""",
    )

    assert out["during"] == [True, True, True, True]
    assert out["after"] == [False, False, False, False]
    assert (out["saved"], out["again"]) == (0, True)
    assert out["documents"] == [0, False]


def test_a_proposal_pressed_during_a_check_changes_nothing(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show(card());
await click("btn-backup-choose");
answer = (body) => {
  const row = byId("backup-dest-rows").children[1];
  row.listeners.click.forEach((fn) => fn());
  out.field = byId("inp-backup-dest").value;
  renderBackupProposals();
  out.drawn = byId("backup-dest-rows").children.map((b) => b.disabled);
  return [200, review(body.destination)];
};
await click("btn-backup-dest-check");
out.title = said("backup-review-title");
out.enabled = byId("backup-dest-rows").children.map((b) => b.disabled);
out.checks = sent("/api/backup/destination/check").length;
answer = (body) => {
  byId("inp-backup-dest").listeners.input.forEach((fn) => fn());
  return [200, review(body.destination)];
};
await click("btn-backup-dest-check");
out.stale = byId("backup-review").hidden;
""",
    )

    assert out["field"] == "H:/Saved"
    assert out["drawn"] == [True, True]
    assert out["enabled"] == [False, False]
    assert out["title"].endswith("H:/Saved")
    assert out["checks"] == 1
    assert out["stale"] is True


def test_looking_again_keeps_its_button_and_says_what_it_found(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const list = routes["/api/backup/destinations"];
show(card());
await click("btn-backup-choose");
out.first = [byId("backup-dest-none").hidden, said("backup-dest-none")];
routes["/api/backup/destinations"] = () => {
  out.during = [byId("btn-backup-dest-again").hidden, said("backup-dest-status")];
  return list();
};
await click("btn-backup-dest-again");
out.after = [byId("btn-backup-dest-again").hidden, said("backup-dest-status")];
routes["/api/backup/destinations"] = () => [200, { current: null, look_again: true,
  example: "E:/x", rows: [] }];
await click("btn-backup-dest-again");
out.none = [said("backup-dest-status"), said("backup-dest-none")];
out.rows = byId("backup-dest-rows").getAttribute("tabindex");
""",
    )

    assert out["first"] == [False, _WORDS["choose_missing"]]
    assert out["during"] == [False, _WORDS["choose_loading"]]
    assert out["after"] == [False, "2 folders are proposed."]
    assert out["none"] == [_WORDS["choose_none"], _WORDS["choose_none"]]
    assert "unlock" in _WORDS["choose_none"]


def test_the_box_of_the_proposals_can_take_the_focus() -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")

    assert '<div id="backup-dest-rows" tabindex="-1"></div>' in html


def test_a_folder_that_is_back_is_told_in_the_past(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const when = "2026-12-20T10:00:00+00:00";
show(card({ state: "failed", way_out: "retry", reason: "[WinError -2144272384]",
  last_error_at: when, back: { tried_at: when } }));
out.read = [said("backup-status"), said("backup-badge"), byId("backup-badge").className,
  byId("backup-status").getAttribute("role"), buttons()[0]];
""",
    )

    text, badge, kind, role, run = out["read"]
    assert text.startswith("A backup tried (")
    assert "({date})" in _HOME["backup_away_tried_light"]
    assert text.endswith(_HOME["backup_back"])
    assert "WinError" not in text
    assert (badge, kind, role) == ("Folder found", "badge", None)
    assert run == ["Back up now", "btn btn-primary"]


def test_a_folder_never_accepted_offers_the_review_and_no_run(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show(card({ unaccepted: true }));
out.shown = [said("backup-status"), buttons()];
show(card({ unaccepted: true }), true);
out.readOnly = [said("backup-status"), buttons()];
""",
    )

    assert out["shown"][0] == _HOME["backup_unaccepted"]
    run, accept, _choose = out["shown"][1]
    assert run is None
    assert accept == ["", "btn btn-primary"]
    assert out["readOnly"] == [_HOME["backup_unaccepted"], [None, None, None]]


def test_read_only_mode_names_no_button_in_any_state(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const when = "2026-12-20T10:00:00+00:00";
const tried = { normal: false, tried_at: when };
const views = {
  none: { state: "none", can_choose: true, command: "datacron backup configure" },
  waiting: card({ state: "waiting" }),
  late: card({ state: "late", late: true }),
  incomplete: card({ state: "incomplete", problems: 2, late: true, away: tried }),
  away: card({ state: "failed", way_out: "retry", away: tried, place: "absent" }),
  destination: card({ state: "failed", way_out: "destination", reason: "Inside." }),
  retry: card({ state: "failed", way_out: "retry", reason: "Full." }),
  back: card({ state: "failed", way_out: "retry", back: { tried_at: when } }),
  documents: card({ documents_excluded: true, docs_command: "datacron backup configure" })
};
Object.keys(views).forEach((name) => {
  show(views[name], true);
  out[name] = [["backup-status", "backup-destination", "backup-last", "backup-scope"]
    .map(said).join(" "), byId("row-backup-run").hidden];
});
""",
    )

    named = [
        _HOME["backup_run"],
        _HOME["backup_retry"],
        _HOME["backup_choose"],
        _HOME["backup_change"],
        _HOME["backup_accept"],
    ]
    assert len(out) == 9
    for state, (text, hidden) in out.items():
        assert hidden is True, state
        assert not [label for label in named if label in text], state


def test_the_card_says_only_what_was_seen_in_a_folder_chosen_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const when = "2026-12-20T10:00:00+00:00";
show(card({ state: "waiting", new_destination: false, holds_here: false, has_archives: true,
  last_copy: { date: when, folder: "D:/Saved" } }));
out.elsewhere = [said("backup-status"), said("backup-badge")];
show(card({ state: "waiting", new_destination: true, has_archives: false }));
out.never = said("backup-badge");
show(card({ state: "waiting", new_destination: false, holds_here: false, has_archives: true,
  away: { normal: false, tried_at: null }, last_copy: { date: when, folder: "H:/Saved",
    why: "unreachable" },
  last_known: { date: when, folder: "H:/Saved", only_local: false, other_disk: true } }));
out.away = said("backup-last");
""",
    )

    assert out["elsewhere"] == [_HOME["backup_none_since"], _HOME["backup_badge_waiting_again"]]
    assert out["never"] == _HOME["backup_badge_waiting"]
    assert _HOME["backup_last_elsewhere_away"].split("{folder}")[1] in out["away"]


def test_the_proposals_refused_by_the_organization_are_said(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
routes["/api/backup/destinations"] = () => [200, { current: null, look_again: true,
  example: "E:/x", rows: [], refused: { count: 2, roots: "R:/allowed" } }];
show(card());
await click("btn-backup-choose");
out.first = said("backup-dest-none");
await click("btn-backup-dest-again");
out.again = said("backup-dest-status");
""",
    )

    words = companion_i18n_bundle("en")["backups"]["choose_refused_other"]
    sentence = words.format(count=2, roots="R:/allowed")
    assert out["first"] == out["again"] == sentence


def test_a_save_that_the_page_cannot_read_back_is_still_said_saved(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
routes["/api/backup/destination"] = (body) => {
  routes["/api/state"] = () => [500, { error: "no state" }];
  return [200, { status: "saved", folder: body.destination, synced: false, moved: false,
    left_behind: null, replaced: [] }];
};
show(card());
await click("btn-backup-choose");
byId("inp-backup-dest").value = "E:/New";
await click("btn-backup-dest-check");
await change("rad-backup-uploads-no", true);
await click("btn-backup-dest-save");
out.open = byId("backup-choice").hidden;
out.result = said("backup-result");
out.bar = [said("status-error"), said("status-message")].join(" ");
""",
    )

    assert out["open"] is True
    assert out["result"] == _WORDS["saved"].format(folder="E:/New")
    assert companion_i18n_bundle("en")["vaults"]["page_not_reloaded"] in out["bar"]


def test_the_end_of_a_check_leaves_the_open_block_as_it_was(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
answer = (body) => [200, synced(body.destination)];
show(card());
await click("btn-backup-choose");
byId("inp-backup-dest").value = "E:/New";
await click("btn-backup-dest-check");
byId("chk-backup-yes").checked = true;
const first = byId("backup-dest-rows").children[0];
byId("backup-list-view").hidden = true;
BACKUP_LIST = { rows: [] };
await followBackupCheck("a.zip", () => Promise.resolve({ status: "missing", name: "a.zip" }));
await settle();
out.same = byId("backup-dest-rows").children[0] === first;
out.ticked = byId("chk-backup-yes").checked;
out.reread = sent("/api/state").length;
""",
    )

    assert out["reread"] >= 1
    assert out["same"] is True
    assert out["ticked"] is True


def test_a_refusal_beside_proposals_is_about_the_folders_not_shown(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
routes["/api/backup/destinations"] = () => [200, { current: null, look_again: true,
  example: "E:/x", rows: [{ kind: "removable", path: "D:/Saved", synced: false,
    current: false }], refused: { count: 1, roots: "D:/" } }];
show(card());
await click("btn-backup-choose");
out.said = said("backup-dest-none");
""",
    )

    words = companion_i18n_bundle("en")["backups"]
    assert out["said"].startswith(words["choose_refused_more_one"].format(roots="D:/"))
    assert words["choose_refused_one"].format(roots="D:/") not in out["said"]


def test_a_backup_with_archives_is_never_said_to_have_saved_nothing(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show(card({ state: "waiting", new_destination: true, has_archives: true, last_copy: null }));
out.status = said("backup-status");
""",
    )

    assert out["status"] == _HOME["backup_new_destination"]


def test_a_copy_not_in_the_folder_there_now_is_not_placed_in_it(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
const when = "2026-12-20T10:00:00+00:00";
const copy = (more) => Object.assign({ date: when, folder: "H:/Saved" }, more);
show(card({ state: "waiting", new_destination: false, has_archives: true,
  away: { normal: false, tried_at: null }, last_copy: copy({ why: "unreachable" }),
  last_known: { date: when, folder: "H:/Saved", only_local: false, other_disk: true } }));
out.away = said("backup-last");
show(card({ state: "waiting", new_destination: false, has_archives: true,
  last_copy: copy({ why: "other_disk" }) }));
out.named = said("backup-last");
show(card({ state: "ok", last_copy: copy({ folder: "C:/Local", older: true,
  lost: { date: when, folder: "H:/Saved", why: "other_disk" } }) }));
out.lost = said("backup-last");
""",
    )

    start = _HOME["backup_last_elsewhere"].split("{date}")[0]
    end = _HOME["backup_last_elsewhere"].split("{folder}")[1]
    away = out.pop("away")
    for name, line in out.items():
        assert start in line, name
        assert f"H:/Saved{end}" in line, name
        assert _WORDS["why_other_disk"] not in line, name
    assert _HOME["backup_last_elsewhere_away"].split("{folder}")[1] in away
    assert "there now" not in away


def test_a_search_asked_again_that_fails_is_said_aloud(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show(card());
await click("btn-backup-choose");
routes["/api/backup/destinations"] = () => [500, { error: "no list" }];
await click("btn-backup-dest-again");
out.said = said("backup-dest-status");
""",
    )

    assert out["said"] == _APP["load_failed"]


def test_a_folder_that_waits_for_its_first_backup_shows_the_next_action(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
show(card({ state: "waiting" }));
out.waiting = buttons();
show(card({ state: "waiting", place: "absent", away: { normal: true, tried_at: null } }));
out.away = buttons()[0];
""",
    )

    change = [_HOME["backup_change"], "btn"]
    assert out["waiting"] == [[_HOME["backup_run"], "btn btn-primary"], None, change]
    assert out["away"] == [_HOME["backup_run"], "btn"]
