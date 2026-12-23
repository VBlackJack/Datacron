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
"""Which copy the panel names, and what it says of it, after a real use of the backups."""

from __future__ import annotations

import asyncio
import json
import threading
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest

from datacron.backup import BackupError, runner
from datacron.backup.settings import BackupProfile, profile_key, update_profile
from datacron.companion import api, backups
from datacron.companion.api import companion_i18n_bundle, get_companion_state
from datacron.companion.server import create_companion_server
from datacron.companion.ui import render_companion_html

from .test_audit_20261221_companion import _run_page, needs_node
from .test_companion_backups_2026_12 import (
    _FULL,
    _LIGHT,
    _LISTING,
    _OLD,
    _Machine,
    _manifest,
    _private_machine,
)

__all__ = ["_private_machine"]

_LAST_RUN: str = "2026-12-20T10:00:00+00:00"


@pytest.fixture(name="machine")
def _machine(tmp_path: Path) -> _Machine:
    return _Machine(tmp_path)


def _change(machine: _Machine, records: dict[str, dict[str, Any]], **profile: Any) -> None:
    """Change records of the catalog, by name, and settings of the backup."""

    def change(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        for record in current.archives:
            for name, value in records.get(record.name, {}).items():
                setattr(record, name, value)
        for name, value in profile.items():
            setattr(current, name, value)
        return current

    update_profile(profile_key(machine.vault), change)


def _offered(machine: _Machine) -> tuple[str | None, str | None, str | None]:
    """Return the path the command names, the check target and why the newest is not it."""
    view = machine.listed()
    restore = view["restore"]
    archive = None if restore is None else restore["archive"].strip("'")
    return archive, view["last"], None if view["newer"] is None else view["newer"]["why"]


def _card(machine: _Machine) -> dict[str, Any]:
    state = asyncio.run(get_companion_state(machine.profile))
    view: dict[str, Any] = state["backup"]
    return view


# -- the one rule ------------------------------------------------------------------


def test_the_copy_with_the_history_is_offered_inside_one_run(machine: _Machine) -> None:
    _change(machine, {_LIGHT: {"complete": True, "problems": 0, "history": False}})

    view = machine.listed()

    assert _offered(machine) == (str(machine.local / _FULL), _FULL, None)
    assert [row["offered"] for row in view["rows"]] == [True, False, False]


def test_a_copy_that_failed_its_check_is_never_offered(machine: _Machine) -> None:
    _change(machine, {_FULL: {"verified": False}, _LIGHT: {"verified": False}})

    view = machine.listed()

    assert _offered(machine) == (str(machine.copies / _OLD), _OLD, "failed_check")
    assert view["offered"]["date"] == "2026-12-01T10:00:00+00:00"
    assert view["older"] is True


def test_a_damaged_light_copy_leads_to_the_intact_one_of_the_same_run(
    machine: _Machine,
) -> None:
    _change(
        machine,
        {_LIGHT: {"complete": True, "problems": 0, "history": False, "verified": False}},
    )

    assert _offered(machine) == (str(machine.local / _FULL), _FULL, None)


@pytest.mark.parametrize(
    ("spoil", "why"),
    [("remove", "missing"), ("folder", "unreachable"), ("incomplete", "incomplete")],
)
def test_the_command_passes_over_a_newest_copy_that_does_not_fit(
    machine: _Machine, spoil: str, why: str
) -> None:
    (machine.copies / _LIGHT).unlink()
    if spoil == "incomplete":
        _change(machine, {_FULL: {"complete": False, "problems": 1}})
    else:
        (machine.local / _FULL).unlink()
    if spoil == "folder":
        machine.local.rmdir()

    assert _offered(machine) == (str(machine.copies / _OLD), _OLD, why)


def test_when_nothing_fits_no_command_is_given(machine: _Machine) -> None:
    for folder, name in ((machine.copies, _LIGHT), (machine.local, _FULL), (machine.copies, _OLD)):
        (folder / name).unlink()

    view = machine.listed()

    assert (view["restore"], view["offered"], view["newer"]["why"]) == (None, None, "missing")


def test_a_failed_check_stays_until_that_same_copy_passes(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _change(machine, {_FULL: {"verified": False}, _LIGHT: {"complete": True, "problems": 0}})
    monkeypatch.setattr(runner, "verify_archive", lambda _path: _manifest())

    assert machine.verify(_LIGHT)["status"] == "verified"
    assert machine.verified_flags() == [True, True, False]
    # The copy asked for is the one read, not another of its run.
    assert machine.verify(_FULL)["folder"] == str(machine.local)
    assert machine.verified_flags() == [True, True, True]


def test_a_damaged_archive_is_not_sent_to_another_file_of_its_folder(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def damaged(path: Path) -> None:
        raise BackupError("backup.error.corrupt", path=str(path), detail="bad block")

    monkeypatch.setattr(runner, "verify_archive", damaged)

    out = machine.verify(_FULL)

    assert out["reason"] == "The archive is damaged or incomplete. Do not restore it."
    assert out["reasons"]["fr"].startswith("L'archive est endommagée ou incomplète.")
    assert "bad block" in out["detail"]
    assert _offered(machine)[0] == str(machine.copies / _OLD)


# -- what an archive holds of the person's notes -----------------------------------


@pytest.mark.parametrize(
    ("settings", "created", "said"),
    [
        ({"documents_left_out": 3}, _LAST_RUN, "left_out"),
        ({"documents_left_out": 0}, _LAST_RUN, None),
        ({"documents_left_out": None}, _LAST_RUN, "by_settings"),
        ({"documents_left_out": 3}, "2026-12-03T10:00:00+00:00", "by_settings"),
        ({"documents_left_out": None, "include_documents": True}, _LAST_RUN, "unknown"),
    ],
)
def test_each_archive_says_what_is_known_of_the_notes(
    machine: _Machine, settings: dict[str, Any], created: str, said: str | None
) -> None:
    _change(machine, {_FULL: {"created": created}}, **settings)

    assert machine.listed()["rows"][0]["notes"] == said


def test_the_card_waits_for_a_run_before_it_says_the_notes_are_taken(
    machine: _Machine,
) -> None:
    _change(machine, {}, include_documents=True, documents_left_out=None)
    pending = _card(machine)
    _change(machine, {}, documents_left_out=0)
    done = _card(machine)

    assert (pending["documents_excluded"], pending["documents_pending"]) == (False, True)
    assert done["documents_pending"] is False


# -- the card ----------------------------------------------------------------------


def _current(machine: _Machine) -> None:
    """Make the newest run the last complete one, as a run leaves the settings."""
    _change(
        machine,
        {_FULL: {"created": _LAST_RUN}, _LIGHT: {"created": _LAST_RUN, "complete": True}},
    )


def test_the_card_says_a_copy_of_the_newest_run_failed_its_check(machine: _Machine) -> None:
    _current(machine)
    _change(machine, {_LIGHT: {"verified": False}})

    copy = _card(machine)["last_copy"]

    assert (copy["folder"], copy["check_failed"]["folder"]) == (
        str(machine.local),
        str(machine.copies),
    )


def test_the_card_says_why_it_names_an_older_copy(machine: _Machine) -> None:
    _current(machine)
    (machine.local / _FULL).unlink()
    _change(machine, {_LIGHT: {"verified": False}, _OLD: {"created": _LAST_RUN}})

    copy = _card(machine)["last_copy"]

    assert copy["newer"]["why"] == "failed_check"
    assert copy["folder"] == str(machine.copies)


def test_a_folder_that_does_not_answer_is_not_called_missing_on_the_card(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _current(machine)
    release = threading.Event()
    real = backups._look_at

    def slow(records: list[Any], found: dict[Path, str]) -> None:
        release.wait(30)
        real(records, found)

    monkeypatch.setattr(backups, "_look_at", slow)
    monkeypatch.setattr(backups, "_PRESENCE_SECONDS", 0.3)
    try:
        copy = _card(machine)["last_copy"]
    finally:
        release.set()

    assert copy["why"] == "unknown"
    assert "missing" not in copy


def test_the_result_of_a_check_needs_the_session_token_and_looks_at_no_folder(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow(_path: Path) -> Any:
        release.wait(30)
        return _manifest()

    monkeypatch.setattr(runner, "verify_archive", slow)
    monkeypatch.setattr(backups, "_VERIFY_SECONDS", 0.2)
    server, _url, token = create_companion_server(profile_path=machine.profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def get(headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=60)
        connection.request("GET", f"/api/backup/check?name={_FULL}", headers=headers)
        answer = connection.getresponse()
        body = json.loads(answer.read())
        connection.close()
        return answer.status, body

    try:
        assert machine.verify(_FULL) == {"status": "running"}
        monkeypatch.setattr(backups, "_look_at", pytest.fail)
        assert get({})[0] == 403
        assert get({"X-Datacron-Token": token}) == (200, {"status": "running"})
        release.set()
        for check in list(backups._CHECKING.values()):
            check.join(30)
        assert get({"X-Datacron-Token": token})[1]["status"] == "verified"
        # A check does not hold the other actions back.
        with server.exclusive_lock:
            connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=60)
            connection.request(
                "POST",
                "/api/backup/verify",
                body=json.dumps({"name": "nowhere"}),
                headers={"X-Datacron-Token": token, "Content-Type": "application/json"},
            )
            refused = json.loads(connection.getresponse().read())
            connection.close()
        assert refused["code"] == "unknown_archive"
    finally:
        release.set()
        server.shutdown()
        server.server_close()


# -- the page ----------------------------------------------------------------------

_LISTED = (
    _LISTING
    + """
const two = (over) => Object.assign(listed(1), { rows: [
  Object.assign(rows(2)[1], { name: "full.zip", set: "s", only_local: true }),
  Object.assign(rows(2)[1], { name: "light.zip", set: "s", history: false }) ],
  last: "full.zip" }, over || {});
const open = async (answer) => {
  routes["/api/backup/archives"] = () => [200, answer];
  renderBackup({ state: "ok" });
  await click("btn-backup-list");
};
"""
)


@needs_node
def test_the_two_copies_of_one_run_are_one_backup(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
await open(two());
out.rows = items().length;
out.summary = byId("backup-list-summary").textContent;
out.text = items()[0].textContent;
out.label = byId("btn-backup-list").textContent;
await click("btn-backup-list");
out.closed = byId("btn-backup-list").textContent;
""",
    )

    assert out["rows"] == 1
    assert out["summary"] == "1 backup listed."
    assert "full.zip" in out["text"]
    assert "light.zip" in out["text"]
    assert (out["label"], out["closed"]) == ("Hide the backups", "Show the backups")


@needs_node
def test_an_archive_that_leaves_notes_out_is_never_only_complete(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
const answer = two({ offered: { date: "2026-12-20T10:00:00+00:00", folder: "D:/copies",
  history: true, notes: "left_out" }, newer: null });
answer.rows.forEach((row) => { row.notes = "left_out"; });
await open(answer);
const copyOf = items()[0].children[1];
out.badges = copyOf.children.map((child) => [child.textContent, child.className]).slice(0, 2);
out.choice = byId("backup-restore-choice").textContent;
routes["/api/backup/verify"] = () => [200, { status: "verified", files: 5 }];
await click("btn-backup-verify");
out.verdict = byId("backup-verify-result").textContent;
""",
    )

    assert out["badges"] == [
        ["complete", "badge badge-warn"],
        ["without your other notes", "badge badge-warn"],
    ]
    assert out["choice"] == "It does not hold your other notes."
    assert out["verdict"] == (
        "The last copy was checked: 5 files read back as written. It does not hold "
        "everything. It does not hold your other notes."
    )


@needs_node
def test_an_older_offered_copy_is_dated_and_explained(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
const when = "2026-12-01T10:00:00+00:00";
await open(two({ offered: { date: when, folder: "D:/copies", history: true, notes: null },
  newer: { date: "2026-12-20T10:00:00+00:00", why: "failed_check" }, older: true }));
out.button = byId("btn-backup-verify").textContent;
out.choice = byId("backup-restore-choice").textContent;
out.dates = [formatWhen(when), formatWhen("2026-12-20T10:00:00+00:00")];
routes["/api/backup/verify"] = () => [200, { status: "verified", files: 5 }];
await click("btn-backup-verify");
out.verdict = byId("backup-verify-result").textContent;
""",
    )

    older, newer = out["dates"]
    assert out["button"] == "Check the offered copy"
    assert out["choice"] == (
        f"The copy offered for a restore is the one of {older}, in D:/copies. "
        f"The backup of {newer} is not offered: its last check failed."
    )
    assert out["verdict"] == "The offered copy was checked: 5 files read back as written."


@needs_node
def test_nothing_fit_to_restore_is_said_with_its_reason_and_no_command(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
await open(two({ offered: null, restore: null, older: true,
  newer: { date: "2026-12-20T10:00:00+00:00", why: "missing" } }));
out.hint = byId("backup-restore-hint").textContent;
out.date = formatWhen("2026-12-20T10:00:00+00:00");
out.hidden = ["backup-restore-command", "btn-copy-restore-command",
  "backup-restore-where"].map((id) => byId(id).hidden);
""",
    )

    assert out["hint"] == (
        "No archive can be offered for a restore. The backup of "
        f"{out['date']} does not fit: its file is not found. No earlier one fits either."
    )
    assert out["hidden"] == [True, True, True]


@needs_node
@pytest.mark.parametrize(
    ("copy", "badge", "said"),
    [
        (
            {"check_failed": {"date": _LAST_RUN, "folder": "E:/Sent"}},
            ["Check failed", "badge badge-err"],
            "failed: do not restore it.",
        ),
        (
            {"why": "unknown"},
            ["Folder does not answer", "badge badge-warn"],
            "is not offered for a restore: its folder does not answer.",
        ),
        (
            {"why": "denied"},
            ["Access refused", "badge badge-warn"],
            "is not offered for a restore: access to it is refused.",
        ),
        (
            {"newer": {"date": _LAST_RUN, "why": "missing"}},
            ["Copy not found", "badge badge-warn"],
            "is not offered: its file is not found.",
        ),
    ],
)
def test_the_card_is_not_up_to_date_over_a_copy_in_doubt(
    tmp_path: Path, copy: dict[str, Any], badge: list[str], said: str
) -> None:
    view = {"state": "ok", "last_copy": {"date": _LAST_RUN, "folder": "E:/Sent", **copy}}
    out = _run_page(
        tmp_path,
        f"""
renderBackup({json.dumps(view)});
out.badge = [byId("backup-badge").textContent, byId("backup-badge").className];
out.last = byId("backup-last").textContent;
""",
    )

    assert out["badge"] == badge
    assert out["last"].endswith(said)


@needs_node
def test_pending_notes_are_announced_and_the_run_button_stands_out(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderBackup({ state: "ok", documents_pending: true });
out.scope = byId("backup-scope").textContent;
out.run = byId("btn-backup-run").className;
""",
    )

    assert out["scope"] == companion_i18n_bundle("en")["home"]["backup_docs_pending"]
    assert out["run"] == "btn btn-primary"


# -- read-only mode and an invalid VAULT.yaml --------------------------------------

_WHY_IDS = [
    "banner-read-only-way",
    "why-home",
    "why-backup",
    "why-backup-verify",
    "why-vaults",
    "why-migrate",
    "why-compaction",
    "why-inbox",
    "why-settings",
]


@needs_node
@pytest.mark.parametrize(
    ("source", "said"),
    [
        ("settings", "comes from the setting DATACRON_READ_ONLY of this computer: remove it"),
        ("policy", "is set by the policy of your organization: ask your administrator"),
    ],
)
def test_the_way_out_of_read_only_is_written_beside_the_locked_buttons(
    tmp_path: Path, source: str, said: str
) -> None:
    out = _run_page(
        tmp_path,
        f"""
STATE.read_only = true;
STATE.read_only_source = "{source}";
await click("btn-global-refresh");
out.why = {json.dumps(_WHY_IDS)}.map((id) => [byId(id).textContent, byId(id).hidden]);
STATE.read_only = false;
await click("btn-global-refresh");
out.after = {json.dumps(_WHY_IDS)}.map((id) => byId(id).hidden);
""",
    )

    assert len({text for text, _hidden in out["why"]}) == 1
    assert said in out["why"][0][0]
    assert not any(hidden for _text, hidden in out["why"])
    assert all(out["after"])


@needs_node
def test_read_only_pages_do_not_send_to_locked_settings(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.read_only = true;
STATE.read_only_source = "settings";
STATE.readiness.vault_ready = true;
STATE.vault_config_snapshot.valid = false;
await click("btn-global-refresh");
routes["/api/history"] = () => [500, { error: "boom" }];
await click("btn-history-reload");
out.history = byId("history-output").textContent;
out.buttons = byId("history-output").children.length;
INBOX.writesEnabled = false;
INBOX.rows = [];
renderInboxList();
out.inbox = byId("inbox-writes-hint").textContent;
""",
    )

    assert out["history"].startswith("VAULT.yaml is invalid")
    assert "Read-only mode must be turned off" in out["history"]
    assert "DATACRON_READ_ONLY" in out["history"]
    assert out["buttons"] == 1
    assert out["inbox"] == "Read-only mode is on: the earlier text cannot be restored."


@needs_node
def test_a_page_that_blamed_vault_yaml_comes_back_once_it_is_good(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.readiness.vault_ready = true;
STATE.vault_config_snapshot.valid = false;
await click("btn-global-refresh");
routes["/api/search"] = () => [500, { error: "boom" }];
routes["/api/graph-health"] = () => [500, { error: "boom" }];
byId("inp-search-query").value = "x";
await click("btn-search-run");
await click("btn-graph-analyze");
const read = () => ["search-results-list", "graph-output"].map((id) => byId(id).textContent);
out.broken = read();
STATE.vault_config_snapshot.valid = true;
await refreshState();
out.repaired = read();
""",
    )

    blamed = companion_i18n_bundle("en")["app"]["config_invalid_page"]
    assert all(blamed in text for text in out["broken"])
    assert not any(blamed in text for text in out["repaired"])


# -- the open list and a long check ------------------------------------------------


@needs_node
def test_the_open_list_is_read_again_after_a_refresh_and_a_check(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
STATE.backup = { state: "ok" };
await open(two());
let asked = 0;
const second = two();
second.rows.forEach((row) => { row.presence = "missing"; });
routes["/api/backup/archives"] = () => { asked += 1; return [200, second]; };
routes["/api/backup/verify"] = () => [200, { status: "missing" }];
await click("btn-backup-verify");
out.checked = [asked, items()[0].textContent];
out.verdict = byId("backup-verify-result").textContent;
await click("btn-global-refresh");
out.refreshed = asked;
out.after = byId("backup-verify-result").textContent;
""",
    )

    assert out["checked"][0] == 1
    assert "not found" in out["checked"][1]
    assert out["verdict"]
    assert out["refreshed"] == 2
    assert out["after"] == ""


_SLOW = (
    _LISTED
    + """
await open(two());
BACKUP_POLL_MS = 5;
let done = false;
routes["/api/backup/verify"] = () => [200, { status: "running" }];
routes["/api/backup/check"] = () => [200, done
  ? { status: "verified", files: 5 } : { status: "running" }];
const locked = () => ["btn-backup-verify", "btn-backup-run", "btn-backup-list-refresh",
  "btn-backup-list"].map((id) => byId(id).disabled);
await click("btn-backup-verify");
"""
)


@needs_node
def test_a_long_check_locks_only_the_backup_buttons_and_is_told_when_it_ends(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _SLOW
        + """
out.during = locked();
out.others = [byId("btn-global-refresh").disabled, byId("lang-select").disabled, BUSY];
out.bar = byId("status-message").textContent;
done = true;
await settle();
await settle();
out.after = locked();
out.verdict = byId("backup-verify-result").textContent;
out.told = byId("status-message").textContent;
""",
    )

    assert out["during"] == [True, True, True, True]
    assert out["others"] == [False, False, False]
    assert out["bar"].startswith("The check is still running.")
    assert out["after"] == [False, False, False, False]
    assert out["verdict"] == "The last copy was checked: 5 files read back as written."
    assert out["told"] == out["verdict"]


@needs_node
def test_a_check_that_can_no_longer_be_asked_gives_the_buttons_back(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SLOW
        + """
routes["/api/backup/check"] = () => [500, { error: "Broken." }];
await settle();
await settle();
out.after = locked();
out.bar = byId("status-error").textContent;
""",
    )

    assert out["after"] == [False, False, False, False]
    assert "Broken." in out["bar"]


# -- assistants ----------------------------------------------------------------------


def _targets(*entries: tuple[str, str]) -> str:
    return json.dumps(
        [
            {
                "client_id": name.lower(),
                "display_name": name,
                "registration": registration,
                "config_path": f"C:/{name}.json",
                "scope": "user",
                "same_vault": False,
                "vault_path": "D:/old",
            }
            for name, registration in entries
        ]
    )


@needs_node
@pytest.mark.parametrize("first", ["registered_this_vault", "registered_other_vault"])
def test_home_names_an_unreadable_assistant_beside_another_one(tmp_path: Path, first: str) -> None:
    out = _run_page(
        tmp_path,
        f"""
STATE.readiness.vault_ready = true;
STATE.mcp_targets = {_targets(("Alpha", first), ("Beta", "unreadable"))};
await click("btn-global-refresh");
out.line = byId("home-assistants-text").textContent;
out.hidden = byId("home-assistants").hidden;
out.badge = byId("home-status-badge").className;
out.mcp = byId("mcp-assistants-text").textContent;
""",
    )

    said = "The settings file of Beta cannot be read: C:/Beta.json."
    assert said in out["line"]
    assert out["hidden"] is False
    assert out["badge"] == "badge badge-warn"
    assert said in out["mcp"]
    assert "MCP Clients" not in out["mcp"]


@needs_node
def test_one_assistant_elsewhere_is_spoken_of_in_the_singular(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        f"""
STATE.readiness.vault_ready = true;
STATE.mcp_targets = {_targets(("Alpha", "registered_other_vault"))};
await click("btn-global-refresh");
out.mcp = byId("mcp-assistants-text").textContent;
""",
    )

    assert "To connect it to this vault" in out["mcp"]
    assert "connect them" not in out["mcp"]


# -- the smaller points ------------------------------------------------------------


@needs_node
def test_a_failed_check_is_said_in_the_language_shown(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
await open(two());
routes["/api/backup/verify"] = () => [200, { status: "failed", reason: "English reason.",
  reasons: { en: "English reason.", fr: "Raison en francais." }, detail: "bad block 7" }];
await click("btn-backup-verify");
out.en = byId("backup-verify-result").textContent;
out.detail = [byId("backup-verify-detail").textContent, byId("backup-verify-details").hidden];
document.documentElement.lang = "fr";
renderBackupList();
out.fr = byId("backup-verify-result").textContent;
""",
    )

    assert "English reason." in out["en"]
    assert "bad block" not in out["en"]
    assert out["detail"] == ["bad block 7", False]
    assert "Raison en francais." in out["fr"]
    assert "English reason." not in out["fr"]


@needs_node
def test_a_long_result_is_not_copied_into_the_bottom_bar(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
await open(two());
routes["/api/backup/verify"] = () => [200, { status: "failed", reason: "x".repeat(300) }];
await click("btn-backup-verify");
out.bar = byId("status-error").textContent;
""",
    )

    assert out["bar"].endswith(companion_i18n_bundle("en")["backups"]["check_see_list"])


@needs_node
def test_a_run_does_not_write_the_command_a_second_time(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.backup = { state: "ok", documents_excluded: true,
  docs_command: "datacron backup configure --include-docs" };
routes["/api/backup"] = () => [200, { status: "done", problems: 0, notices: [
  "Run: datacron backup configure --include-docs", "Kept as it was."] }];
await click("btn-global-refresh");
await click("btn-backup-run");
out.result = byId("backup-result").textContent;
""",
    )

    assert "--include-docs" not in out["result"]
    assert "the command to take them is above" in out["result"]
    assert out["result"].endswith("Kept as it was.")


@needs_node
def test_a_state_that_cannot_be_read_again_is_marked_old(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.readiness.vault_ready = true;
STATE.backup = { state: "ok" };
await click("btn-global-refresh");
routes["/api/state"] = () => [500, { error: "Policy is broken." }];
await click("btn-global-refresh");
out.badges = ["home-status-badge", "backup-badge"].map((id) => byId(id).textContent);
out.verdict = byId("home-verdict").textContent;
out.retry = byId("home-cta-retry").hidden;
""",
    )

    assert out["badges"] == ["Old state", "Old state"]
    assert out["verdict"].startswith("The state could not be read again")
    assert out["retry"] is False


@needs_node
def test_the_language_changes_even_when_it_cannot_be_saved(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        f"OTHER_I18N.fr = {json.dumps(companion_i18n_bundle('fr'))};"
        + """
routes["/api/preferences"] = () => [500, { error: "Policy is broken." }];
byId("lang-select").value = "fr";
byId("lang-select").listeners.change.forEach((fn) => fn({ target: byId("lang-select") }));
await settle();
await settle();
out.lang = [document.documentElement.lang, byId("lang-select").value];
out.bar = byId("status-error").textContent;
""",
    )

    assert out["lang"] == ["fr", "fr"]
    assert "La langue a changé dans cette fenêtre seulement" in out["bar"]
    assert out["bar"].endswith("Policy is broken.")


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ({"state": "none", "earlier": {"count": 1, "folder": "E:/Old"}}, "1 earlier archive"),
        ({"state": "moved", "earlier": {"count": 3, "folder": "E:/Old"}}, "3 earlier archives"),
        ({"state": "unreadable"}, "this panel deletes none of them"),
    ],
)
@needs_node
def test_archives_no_setting_names_are_still_mentioned(
    tmp_path: Path, state: dict[str, Any], said: str
) -> None:
    out = _run_page(
        tmp_path,
        f"""
renderBackup({json.dumps(state)});
out.last = [byId("backup-last").textContent, byId("backup-last").hidden];
""",
    )

    assert said in out["last"][0]
    assert out["last"][1] is False


def test_the_card_counts_the_archives_of_an_earlier_memory_folder(
    machine: _Machine, tmp_path: Path
) -> None:
    other = tmp_path / "memory-of-now"
    other.mkdir()

    earlier = api._earlier_archives("none", machine.vault, other)

    assert earlier == {"earlier": {"count": 3, "folder": str(machine.local)}}
    assert api._earlier_archives("ok", machine.vault, other) == {}


def test_the_page_served_holds_every_language(machine: _Machine) -> None:
    server, _url, _token = create_companion_server(profile_path=machine.profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=60)
        connection.request("GET", "/")
        page = connection.getresponse().read().decode("utf-8")
        connection.close()
    finally:
        server.shutdown()
        server.server_close()

    bundles = page[page.index("const OTHER_I18N = ") :].split("\n")[0]
    for lang in ("en", "fr"):
        assert json.dumps(companion_i18n_bundle(lang)["home"]["state_old"])[1:-1] in bundles


@needs_node
def test_show_all_leads_to_the_first_row_it_adds(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
await open(listed(7));
let focused = null;
const real = renderBackupList;
renderBackupList = () => {
  real();
  items().forEach((item, index) => { item.focus = () => { focused = index; }; });
};
await click("btn-backup-list-all");
out.focused = focused;
""",
    )

    assert out["focused"] == 5


@needs_node
def test_the_command_hint_is_written_by_the_script_alone(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
await open(listed(1));
const hint = byId("backup-restore-hint");
out.marked = hint.getAttribute("data-i18n") || null;
""",
    )

    assert out["marked"] is None


def test_the_backup_part_of_the_page_keeps_its_order_and_stays_readable() -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")

    # Where to paste is said after the button that copies, as for the other commands.
    assert html.index('id="btn-copy-restore-command"') < html.index('id="backup-restore-where"')
    # The sentence that the panel is closed stays in sight on a scrolled page.
    assert "#stopped-banner { border-color: var(--error); position: sticky;" in html
    # A long path breaks instead of being cut.
    rule = html[html.index("#backup-verify-result,") :]
    assert "overflow-wrap: anywhere" in rule[: rule.index("}")]
    for lang in ("en", "fr"):
        intro = companion_i18n_bundle(lang)["backups"]["intro"]
        assert "command line" not in intro
        assert "ligne de commande" not in intro
