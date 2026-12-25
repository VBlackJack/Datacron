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
"""The page side of the reminder: the sentence that is due and the list of the card."""

from __future__ import annotations

from pathlib import Path

from datacron.companion.api import companion_i18n_bundle

from .test_audit_20261221_companion import needs_node
from .test_companion_destination_page import _page

pytestmark = needs_node

_HOME: dict[str, str] = companion_i18n_bundle("en")["home"]
_WORDS: dict[str, str] = companion_i18n_bundle("en")["backups"]

_REMINDED = r"""
const reminder = (selected, first) => ({ selected: selected, vault: "notes-a", options: [
  ...(first ? [{ value: null, days: first }] : []),
  { value: 7, days: 7 }, { value: 30, days: 30 }, { value: 90, days: 90 },
  { value: 0, days: 0 }] });
// The markup hides the block, which this DOM does not read.
byId("backup-choice").hidden = true;
const list = byId("sel-backup-remind");
const row = () => byId("row-backup-remind").hidden;
const lines = () => list.children.map((o) => [o.value, o.textContent]);
const pick = async (value) => {
  list.value = value;
  list.listeners.change.forEach((fn) => fn());
  await settle();
};
const read = () => [said("backup-status"), said("backup-badge"),
  byId("backup-badge").className, byId("backup-card").getAttribute("data-state"), buttons()[0]];
"""


def test_a_due_reminder_is_said_calmly(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        _REMINDED
        + """
const away = { normal: false, tried_at: null };
show(card({ state: "late", due: true, place: "absent", away: away }));
out.away = read();
show(card({ state: "failed", way_out: "retry", reason: "WinError", due: true, place: "absent",
  away: { normal: false, tried_at: "2026-12-01T10:00:00+00:00" } }));
out.failed = read();
show(card({ state: "late", due: true }));
out.here = read();
show(card({ state: "late", due: false }));
out.interval = read();
""",
    )

    due = _HOME["backup_remind_due"]
    calm = ["Late", "badge"]
    assert out["away"] == [
        f"{due} {_HOME['backup_away']}",
        *calm,
        "due",
        ["Back up now", "btn btn-primary"],
    ]
    tried = _HOME["backup_away_tried"].partition("{date}")[0]
    assert out["failed"][0].startswith(f"{due} {_HOME['backup_away']} {tried}")
    assert out["failed"][1:] == [*calm, "due", ["Back up now", "btn btn-primary"]]
    assert out["here"] == [due, *calm, "due", ["Back up now", "btn btn-primary"]]
    # The rule of the interval keeps its present look: a scheduled run has stopped.
    assert out["interval"][:3] == ["", "Late", "badge badge-warn"]
    assert out["interval"][3] == "late"


def test_the_list_offers_the_lines_the_server_sends(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        _REMINDED
        + """
show(card({ reminder: reminder(30) }));
out.three = [row(), lines(), list.value];
show(card({ reminder: reminder(null, 2) }));
out.daily = [lines()[0], list.value];
show(card({ reminder: reminder(0, 1) }));
out.never = [lines()[0], list.value];
out.hidden = [];
show(card({ reminder: reminder(30) }), true);
out.hidden.push(row());
show(card({ reminder: reminder(30), can_choose: false }));
out.hidden.push(row());
for (const state of ["none", "moved", "unreadable"]) {
  show({ state: state, can_choose: true });
  out.hidden.push(row());
}
show(card({ reminder: reminder(30) }));
await click("btn-backup-choose");
out.open = row();
await click("btn-backup-dest-cancel");
out.closed = row();
""",
    )

    hidden, shown, selected = out["three"]
    assert hidden is False
    assert shown == [
        ["7", "7 days"],
        ["30", "30 days"],
        ["90", "90 days"],
        ["0", _HOME["backup_remind_never"]],
    ]
    assert selected == "30"
    assert out["daily"] == [["", "2 days"], ""]
    assert out["never"] == [["", "1 day"], "0"]
    assert out["hidden"] == [True] * 5
    assert (out["open"], out["closed"]) == (True, False)


def test_a_line_is_saved_at_once_and_a_refusal_puts_the_former_back(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        _REMINDED
        + """
routes["/api/backup/reminder"] = () => [200, { status: "saved" }];
STATE.backup = card({ reminder: reminder(7, 2) });
show(card({ reminder: reminder(30, 2) }));
await pick("7");
await pick("");
out.sent = sent("/api/backup/reminder");
out.bar = said("status-message");
routes["/api/backup/reminder"] = () => [400, { code: "backup_reminder_invalid",
  error: "Refused." }];
show(card({ reminder: reminder(30, 2) }));
await pick("90");
out.after = [list.value, said("status-error")];
""",
    )

    assert out["sent"] == [{"days": 7, "vault": "notes-a"}, {"days": None, "vault": "notes-a"}]
    assert out["bar"] == _HOME["backup_remind_saved"]
    assert out["after"][0] == "30"
    assert "Refused." in out["after"][1]


def test_the_review_of_a_first_choice_says_the_reminder(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        """
answer = (body) => [200, review(body.destination, { reminder: 30 })];
show({ state: "none", can_choose: true });
await click("btn-backup-choose");
byId("inp-backup-dest").value = "E:/New";
await click("btn-backup-dest-check");
out.facts = facts();
""",
    )

    assert _WORDS["review_reminder"].format(count=30) in out["facts"]


def test_the_list_says_that_no_delay_is_chosen(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        _REMINDED
        + """
const unset = reminder(null, 2);
unset.options = [{ value: null, days: null }, { value: 2, days: 2 }, ...unset.options.slice(1)];
show(card({ reminder: unset }));
out.lines = [lines().slice(0, 2), list.value];
""",
    )

    assert out["lines"] == [[["", _HOME["backup_remind_unset"]], ["2", "2 days"]], ""]


def test_a_backup_that_is_gone_leaves_the_card(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        _REMINDED
        + """
routes["/api/backup/reminder"] = () => [409, { code: "reminder_gone", error: "Gone." }];
show(card({ reminder: reminder(30) }));
// What the server says once the backup was removed elsewhere.
STATE.backup = { state: "none", can_choose: true };
await pick("7");
out.after = [row(), said("status-error")];
""",
    )

    assert out["after"][0] is True
    assert "Gone." in out["after"][1]


def test_a_card_of_other_notes_is_read_again(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        _REMINDED
        + """
routes["/api/backup/reminder"] = () => [409, { code: "reminder_other_vault", error: "Other." }];
show(card({ reminder: reminder(30) }));
// The panel moved to other notes, which keep another delay.
STATE.backup = card({ reminder: Object.assign(reminder(90), { vault: "notes-b" }) });
await pick("7");
out.after = [list.value, said("status-error")];
await pick("7");
out.sent = sent("/api/backup/reminder").map((body) => body.vault);
""",
    )

    assert out["after"][0] == "90"
    assert "Other." in out["after"][1]
    assert out["sent"] == ["notes-a", "notes-b"]
