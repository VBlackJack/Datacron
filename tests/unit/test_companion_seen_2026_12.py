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

"""What a person met in a real browser on Home and the pages that fail to load."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from pathlib import Path

import pytest

from datacron.companion.api import companion_i18n_bundle
from datacron.companion.server import create_companion_server
from datacron.companion.ui import render_companion_html

from .test_audit_20261221_companion import _run_page, needs_node


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(name="html")
def _html() -> str:
    return render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")


_HOME_JS = """
const entry = (name, registration, path) => ({ client_id: name, display_name: name,
  registration: registration, scope: "user", config_path: path || name });
const ready = (targets, changes) => {
  const state = copy(STATE);
  state.readiness.vault_ready = true;
  state.readiness.vault_mode = "single";
  state.readiness.index_stats = { note_count: 2, chunk_count: 2, generation: 1 };
  Object.assign(state.readiness, changes || {});
  state.mcp_targets = targets;
  return state;
};
const ids = ["home-cta-vaults", "home-cta-sync", "home-cta-connect", "home-cta-search",
  "home-cta-settings", "home-cta-retry"];
const primary = () => ids.filter((id) => byId(id).className === "btn btn-primary");
const draw = (state) => {
  APP_STATE = state;
  renderHome(state);
  return [byId("home-verdict").textContent, primary()];
};
"""


@needs_node
def test_an_unreadable_settings_file_is_named_with_what_to_do(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _HOME_JS
        + """
out.home = draw(ready([entry("Claude Code", "unreadable", "C:/u/.claude.json")]));
out.page = byId("mcp-assistants-text").textContent;
out.pageShown = !byId("mcp-assistants-text").hidden;
""",
    )

    sentence = (
        "The settings file of Claude Code cannot be read: C:/u/.claude.json. Repair it, or "
        'rename it to keep a copy, then click "Configure" on the MCP Clients page.'
    )
    assert out["home"] == [sentence, ["home-cta-connect"]]
    # The page that holds the button does not send to itself.
    here = sentence.replace(" on the MCP Clients page", "")
    assert (out["page"], out["pageShown"]) == (here, True)


@needs_node
def test_read_only_mode_highlights_no_step_whose_page_is_locked(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _HOME_JS
        + """
const locked = (state) => { state.read_only = true; return draw(state); };
out.unset = locked(ready([], { vault_ready: false, vault_mode: "unconfigured" }));
out.gone = locked(ready([], { folder_missing: { path: "D:/gone" } }));
const config = ready([]);
config.vault_config_snapshot.valid = false;
out.config = locked(config);
const profile = ready([]);
profile.profile_snapshot.valid = false;
out.profile = locked(profile);
""",
    )

    for case in ("unset", "gone", "config", "profile"):
        verdict, primary = out[case]
        assert "Read-only mode must be turned off" in verdict, case
        assert primary == [], case


@needs_node
def test_assistants_elsewhere_are_named_once_and_the_right_one_too(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _HOME_JS
        + """
out.one = draw(ready([entry("A", "registered_other_vault"),
  entry("B", "registered_this_vault")]));
out.line = byId("home-assistants").hidden;
out.two = draw(ready([entry("A", "registered_other_vault"),
  entry("C", "registered_other_vault")]));
""",
    )

    assert out["one"] == [
        "A uses other folders than this panel. B uses the folders of this panel.",
        ["home-cta-connect"],
    ]
    assert out["line"] is True
    assert out["two"][0] == "These assistants use other folders than this panel: A, C."


@needs_node
def test_a_configuration_keeps_the_restart_reminder_until_dismissed(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const read = () => [byId("home-restart").hidden, byId("home-restart-text").textContent];
out.before = read();
routes["/api/mcp-setup"] = () => [200, { installed: [
  { client_id: "a", display_name: "Client X", scope: "user", installed: true },
  { client_id: "b", display_name: "Client Y", scope: "user", installed: false }] }];
await click("btn-mcp-configure");
activateTab("graph", false);
await click("btn-global-refresh");
out.kept = read();
await click("btn-restart-dismiss");
out.after = read();
""",
    )

    assert out["before"] == [True, ""]
    assert out["kept"] == [False, "To apply the change, restart: Client X."]
    assert out["after"] == [True, ""]


@needs_node
def test_a_stopped_panel_highlights_nothing_and_offers_no_retry(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const ids = ["home-cta-vaults", "home-cta-sync", "home-cta-connect", "home-cta-search",
  "home-cta-settings", "btn-backup-run"];
routes["/api/state"] = () => { throw new TypeError("Failed to fetch"); };
routes["/api/graph-health"] = () => { throw new TypeError("Failed to fetch"); };
await click("btn-global-refresh");
renderHome(APP_STATE);
out.verdict = byId("home-verdict").textContent;
out.primary = ids.filter((id) => byId(id).className === "btn btn-primary");
out.marked = document.body.getAttribute("data-stopped");
await click("btn-graph-analyze");
out.box = byId("graph-output").children.length;
""",
    )

    assert out["verdict"] == "This window can no longer read the state of Datacron."
    assert out["primary"] == []
    assert out["marked"] == ""
    # The sentence alone: no button to try again from this window.
    assert out["box"] == 1


@needs_node
def test_a_window_of_an_earlier_panel_shows_the_banner(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/state"] = () => [403, { error: "Old.", code: "invalid_token" }];
await click("btn-global-refresh");
out.banner = [byId("stopped-banner").hidden, byId("stopped-banner").textContent];
out.verdict = byId("home-verdict").textContent;
""",
    )

    assert out["banner"] == [
        False,
        "This page belongs to an earlier Companion. Close it and use the newest window.",
    ]
    assert out["verdict"] == "This window can no longer read the state of Datacron."


def test_the_server_marks_a_wrong_session_token(tmp_path: Path) -> None:
    server, _url, _token = create_companion_server(profile_path=tmp_path / "companion.json")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)
        connection.request("GET", "/api/state", headers={"X-Datacron-Token": "wrong"})
        refused = connection.getresponse()
        assert refused.status == 403
        assert json.loads(refused.read())["code"] == "invalid_token"
        connection.close()
    finally:
        server.shutdown()
        server.server_close()


@needs_node
def test_a_state_that_cannot_be_read_leaves_no_empty_card_and_keeps_the_focus(
    tmp_path: Path,
) -> None:
    # The fake page holds no markup: the card starts as the served HTML starts it.
    served_hidden = 'id="backup-card" hidden' in render_companion_html(
        "t", i18n=companion_i18n_bundle("en"), nonce="n"
    )
    out = _run_page(
        tmp_path,
        f"byId('backup-card').hidden = {json.dumps(served_hidden)};\n"
        + """
const served = routes["/api/state"];
APP_STATE = null;
routes["/api/state"] = () => [500, { error: "boom" }];
await click("home-cta-retry");
out.card = byId("backup-card").hidden;
let focused = 0;
byId("home-verdict").focus = () => { focused += 1; };
routes["/api/state"] = served;
await click("home-cta-retry");
out.after = [byId("backup-card").hidden, focused];
""",
    )

    assert out["card"] is True
    assert out["after"] == [False, 1]


@needs_node
def test_nothing_to_review_offers_no_review_button(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
APP_STATE.readiness.vault_ready = true;
const count = async (total) => {
  routes["/api/inbox"] = () => [200, { operations: [], total: total }];
  await loadReviewCount();
  return byId("home-cta-inbox").hidden;
};
out.none = await count(0);
out.some = await count(2);
""",
    )

    assert (out["none"], out["some"]) == (True, False)


@needs_node
def test_a_done_step_is_marked_and_an_empty_backup_row_is_hidden(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _HOME_JS
        + """
draw(ready([]));
out.marks = [1, 2].map((n) => byId("home-step" + n + "-state").className);
const rows = () => ["copy-docs-command", "copy-backup-command", "backup-run"]
  .map((name) => byId("row-" + name).hidden);
renderBackup({ state: "ok", documents_excluded: true,
  docs_command: "datacron backup configure --vault 'D:/n' --include-docs" });
out.rows = rows();
out.parts = byId("backup-docs-command").children.map((c) => [c.textContent, c.className]);
""",
    )

    assert out["marks"] == ["badge badge-ok step-done", "list-meta"]
    assert out["rows"] == [False, True, False]
    assert out["parts"] == [
        ["datacron backup configure --vault 'D:/n' ", ""],
        ["--include-docs", "nowrap"],
    ]


def test_the_page_lays_out_as_seen(html: str) -> None:
    # One order for both commands: the command, its button, then where to paste it.
    assert html.index('id="backup-command"') < html.index('id="btn-copy-backup-command"')
    assert html.index('id="btn-copy-backup-command"') < html.index('id="backup-command-where"')
    assert '<div class="card" id="backup-card" hidden>' in html
    assert '<div class="brand-row">' in html
    # A settings file named by its full path must not push the page sideways.
    assert "#backup-restore-command, #mcp-assistants-text { overflow-wrap: anywhere; }" in html
    assert ".next-steps .btn-primary { order: -1; }" in html
    assert ".nav-btn:not(.active):disabled:hover { background: transparent;" in html
    assert "a:focus-visible, summary:focus-visible" in html
    assert "body[data-stopped] [data-retry-btn] { display: none; }" in html
    assert '.step-done::before { content: "\\2713  "; }' in html


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_no_subtitle_repeats_the_title_of_its_page(locale: str) -> None:
    bundle = companion_i18n_bundle(locale)
    for page in ("inbox", "doctor", "history"):
        assert bundle["nav"][page].lower() not in bundle[page]["headline"].lower(), page
    assert "Optional" not in bundle["home"]["step2_title"]
    assert "optionnel" not in bundle["home"]["step2_title"]


@needs_node
def test_saving_a_folder_says_the_update_once(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let seen = null;
routes["/api/sync"] = () => {
  seen = [byId("status-progress").textContent, byId("status-message").textContent];
  return [200, { mode: "incremental", stats: {} }];
};
await runAction(null, () => indexSavedVault(false));
out.saving = seen;
await click("btn-sync-inc");
out.plain = seen;
""",
    )

    assert out["saving"] == ["Folder saved. Indexing in progress...", ""]
    assert out["plain"] == ["Updating the index...", ""]


@needs_node
def test_with_no_folder_the_pages_say_one_calm_sentence(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
APP_STATE.readiness.vault_ready = false;
routes["/api/doctor"] = () => [400, { error: "no vault" }];
routes["/api/stats"] = () => [400, { error: "no vault" }];
routes["/api/history"] = () => [200, { operations: [], total: 0 }];
await click("btn-doctor-run");
out.doctor = [byId("doctor-output").textContent, byId("doctor-stats-output").textContent,
  byId("status-error").textContent, byId("status-message").textContent];
await click("btn-history-reload");
out.history = [byId("history-output").textContent, byId("status-message").textContent];
let went = "";
activateTab = (name) => { went = name; };
byId("history-output").children[1].listeners.click.forEach((fn) => fn());
out.went = went;
""",
    )

    calm = "Choose a notes folder first.\nChoose the folders"
    assert out["doctor"] == [calm, calm, "", ""]
    assert out["history"] == [calm, ""]
    assert out["went"] == "vaults"


@needs_node
@pytest.mark.parametrize(
    ("button", "route", "box"),
    [
        ("btn-history-reload", "/api/history", "history-output"),
        ("btn-graph-analyze", "/api/graph-health", "graph-output"),
        ("btn-search-run", "/api/search", "search-results-list"),
        ("btn-inbox-reload", "/api/inbox", "inbox-list"),
    ],
)
def test_an_invalid_vault_yaml_leads_to_settings_instead_of_a_retry(
    tmp_path: Path, button: str, route: str, box: str
) -> None:
    out = _run_page(
        tmp_path,
        f"""
byId("inp-search-query").value = "word";
APP_STATE.readiness.vault_ready = true;
APP_STATE.vault_config_snapshot.valid = false;
routes["{route}"] = () => [500, {{ error: "Internal server error" }}];
await click("{button}");
out.box = byId("{box}").children.map((c) => c.textContent);
out.said = byId("status-error").textContent;
let went = "";
activateTab = (name) => {{ went = name; }};
byId("{box}").children[1].listeners.click.forEach((fn) => fn());
out.went = went;
""",
    )

    sentence = "VAULT.yaml is invalid, so this page cannot be loaded. Correct it in Settings."
    assert out["box"] == [sentence, "Open Settings"]
    assert out["said"] == f"Error: {sentence}"
    assert out["went"] == "settings"


@needs_node
def test_the_diagnosis_lists_errors_before_what_is_to_do(tmp_path: Path) -> None:
    report = {
        "overall": "error",
        "checks": [
            {"name": "a", "status": "ok", "summary": "fine"},
            {"name": "backup", "status": "ok", "summary": "none", "details": {"state": "none"}},
            {"name": "b", "status": "error", "summary": "broken"},
        ],
    }
    out = _run_page(
        tmp_path,
        f"""
renderDoctor({json.dumps(report)});
const items = (node) => node.children.flatMap(
  (c) => c.className === "doctor-item" ? [c] : items(c));
out.order = items(byId("doctor-checks")).map((item) => item.children[2].textContent);
""",
    )

    assert out["order"] == ["broken", "none", "fine"]
