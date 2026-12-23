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
"""A panel that is working, stopped or unable to load says so on the page."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from datacron.companion.api import companion_i18n_bundle
from datacron.companion.ui import render_companion_html
from datacron.i18n import t

from .test_audit_20261221_companion import _run_page, needs_node


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


@needs_node
def test_a_stopped_panel_says_how_to_open_it_again(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const served = routes["/api/state"];
routes["/api/state"] = () => { throw new TypeError("Failed to fetch"); };
await click("btn-global-refresh");
out.banner = [byId("stopped-banner").hidden, byId("stopped-banner").textContent];
out.badge = byId("home-status-badge").textContent;
out.error = byId("status-error").textContent;
routes["/api/state"] = served;
await click("btn-global-refresh");
out.back = [byId("stopped-banner").hidden, byId("home-status-badge").textContent];
""",
    )

    hidden, notice = out["banner"]
    assert not hidden
    assert "Open Datacron Companion again" in notice
    assert "datacron companion" in notice
    assert "check its result there" in notice
    assert "safe" not in notice
    assert out["badge"] == "Disconnected"
    assert out["error"] == "Error: The panel no longer answers."
    assert out["back"][0] is True
    assert out["back"][1] != "Disconnected"


@needs_node
def test_a_first_load_that_fails_shows_no_zero(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
APP_STATE = null;
routes["/api/state"] = () => [500, { error: "boom" }];
await runAction(null, loadFirstState);
out.badge = [byId("home-status-badge").className, byId("home-status-badge").textContent];
""",
    )

    assert out["badge"] == ["badge badge-err", "State not loaded"]
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    for name in ("stat-notes", "stat-chunks"):
        assert f'id="{name}">-</div>' in html


@needs_node
def test_a_running_action_says_what_it_does_and_stops_saying_it(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const line = () => byId("status-progress").textContent;
setStatus("Earlier sentence.");
routes["/api/sync"] = (body) => {
  out[body.rebuild ? "rebuild" : "sync"] = [line(), byId("status-message").textContent];
  return [200, { mode: "incremental", stats: {} }];
};
await click("btn-sync-inc");
out.after = line();
window.answer = false;
await click("btn-sync-rebuild");
out.cancelled = [line(), out.rebuild || null];
window.answer = true;
await click("btn-sync-rebuild");
""",
    )

    assert out["sync"] == ["Updating the index...", ""]
    assert out["after"] == ""
    assert out["cancelled"] == ["", None]
    assert out["rebuild"][0].startswith("Rebuilding the whole index")


@needs_node
def test_a_message_does_not_follow_to_the_next_page(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
activePage = { id: "tab-home" };
setStatus("Refused.", true);
activateTab("home", false);
out.same = byId("status-error").textContent;
activateTab("graph", false);
out.other = [byId("status-error").textContent, byId("status-message").textContent];
APP_STATE = null;
setStatus("Nothing could be read.", true);
activateTab("graph", false);
out.unloaded = byId("status-error").textContent;
""",
    )

    assert out["same"] == "Error: Refused."
    assert out["other"] == ["", ""]
    assert out["unloaded"] == "Error: Nothing could be read."


@needs_node
@pytest.mark.parametrize(
    ("route", "button", "box"),
    [
        ("/api/history", "btn-history-reload", "history-output"),
        ("/api/graph-health", "btn-graph-analyze", "graph-output"),
        ("/api/inbox", "btn-inbox-reload", "inbox-list"),
        ("/api/doctor", "btn-doctor-run", "doctor-output"),
        ("/api/search", "btn-search-run", "search-results-list"),
    ],
)
def test_a_list_that_cannot_be_loaded_offers_to_try_again(
    tmp_path: Path, route: str, button: str, box: str
) -> None:
    out = _run_page(
        tmp_path,
        f"""
byId("inp-search-query").value = "q";
let tries = 0;
routes["{route}"] = () => {{ tries += 1; return [500, {{ error: "boom" }}]; }};
await click("{button}");
const content = byId("{box}").children;
out.said = content.map((c) => c.textContent);
content[1].listeners.click.forEach((fn) => fn());
await settle();
out.tries = tries;
""",
    )

    assert out["said"] == ["This could not be loaded.", "Try again"]
    assert out["tries"] == 2


@needs_node
def test_a_language_switch_redraws_the_damaged_profile_banner(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const damaged = Object.assign({}, STATE.profile_snapshot,
  { valid: false, errors: ["bad"], config_path: "C:/p.json" });
routes["/api/preferences"] = () => [200, {
  i18n: Object.assign({}, STATE.i18n, { app: Object.assign({}, STATE.i18n.app,
    { banner_profile_invalid: "Autre {path} {errors}" }) }),
  profile_snapshot: damaged }];
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.banner = byId("profile-banner").textContent;
""",
    )

    assert out["banner"] == "Autre C:/p.json bad"


@needs_node
def test_another_panel_on_the_same_port_does_not_clear_the_notice(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/state"] = () => { throw new TypeError("Failed to fetch"); };
await click("btn-global-refresh");
routes["/api/state"] = () => [403, { error: "Old page." }];
await click("btn-global-refresh");
out.after = [byId("stopped-banner").hidden, byId("home-status-badge").textContent,
  byId("status-error").textContent];
""",
    )

    assert out["after"] == [False, "Disconnected", "Error: Old page."]
    assert t("companion.errors.invalid_token", locale="en") == (
        "This page belongs to an earlier Companion. Close it and use the newest window."
    )
    assert "Companion précédent" in t("companion.errors.invalid_token", locale="fr")


@needs_node
def test_removing_the_migrated_source_is_not_called_a_copy(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/migrate"] = () => {
  out.line = byId("status-progress").textContent;
  return [200, { migration: { source_cleaned: true } }];
};
byId("inp-vault").value = "D:/docs";
byId("inp-mem-vault").value = "D:/mem";
await click("btn-cleanup-only");
""",
    )

    assert out["line"] == (
        "Checking the memory vault, then removing the source. Keep this window open."
    )


@needs_node
def test_a_failed_search_leaves_nothing_of_the_one_before(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
byId("inp-search-query").value = "q";
routes["/api/search"] = () => [200, { results: [{ note_rel_path: "about-A.md" }] }];
await click("btn-search-run");
out.first = byId("search-preview-box").hidden;
let focused = 0;
byId("search-results-list").focus = () => { focused += 1; };
routes["/api/search"] = () => {
  out.label = byId("status-progress").textContent;
  return [500, { error: "boom" }];
};
await click("btn-search-run");
out.failed = [byId("search-preview-box").hidden, LAST_SEARCH_RES];
byId("search-results-list").children[1].listeners.click.forEach((fn) => fn());
await settle();
out.retried = [out.label, focused];
""",
    )

    assert out["first"] is False
    assert out["failed"] == [True, None]
    assert out["retried"] == ["Loading...", 1]
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    assert 'id="search-results-list" tabindex="-1"' in html


@needs_node
@pytest.mark.parametrize(
    ("tab", "route", "button", "box", "filled", "cache"),
    [
        (
            "history",
            "/api/history",
            "btn-history-reload",
            "history-output",
            {"operations": [{"timestamp": "t", "tool": "x", "rel_path": "a.md"}]},
            "HISTORY_CACHE",
        ),
        (
            "graph",
            "/api/graph-health",
            "btn-graph-analyze",
            "graph-output",
            {"broken_link_count": 0, "orphan_note_count": 0, "cross_vault_link_count": 0},
            "GRAPH_CACHE",
        ),
        (
            "search",
            "/api/search",
            "btn-search-run",
            "search-results-list",
            {"results": [{"note_rel_path": "a.md"}]},
            "LAST_SEARCH_RES",
        ),
    ],
)
def test_a_reload_that_fails_says_so_in_the_page(
    tmp_path: Path,
    tab: str,
    route: str,
    button: str,
    box: str,
    filled: dict[str, object],
    cache: str,
) -> None:
    out = _run_page(
        tmp_path,
        f"""
byId("inp-search-query").value = "q";
routes["{route}"] = () => [200, {json.dumps(filled)}];
await click("{button}");
activePage = {{ id: "tab-{tab}" }};
routes["{route}"] = () => [500, {{ error: "boom" }}];
await click("btn-global-refresh");
out.said = byId("{box}").children.map((c) => c.textContent);
out.cache = {cache};
""",
    )

    assert out["said"] == ["This could not be loaded.", "Try again"]
    assert out["cache"] is None


@needs_node
@pytest.mark.parametrize(
    ("route", "button", "box"),
    [
        ("/api/doctor", "btn-doctor-run", "doctor-output"),
        ("/api/graph-health", "btn-graph-analyze", "graph-output"),
        ("/api/search", "btn-search-run", "search-results-list"),
    ],
)
def test_with_no_vault_a_failed_load_asks_for_a_folder(
    tmp_path: Path, route: str, button: str, box: str
) -> None:
    out = _run_page(
        tmp_path,
        f"""
byId("inp-search-query").value = "q";
APP_STATE.readiness.vault_ready = false;
routes["{route}"] = () => [400, {{ error: "no vault" }}];
await click("{button}");
out.said = byId("{box}").textContent;
""",
    )

    assert out["said"] == "Choose a notes folder first.\nChoose the folders"


@needs_node
def test_a_folder_that_is_gone_offers_no_retry_and_blanks_no_card(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const refuse = () => [400, { error: "gone", code: "folder_missing" }];
routes["/api/inbox"] = refuse;
routes["/api/search"] = refuse;
byId("inp-search-query").value = "q";
await click("btn-inbox-reload");
out.inbox = [byId("inbox-list").textContent, byId("inbox-list").children.length];
await click("btn-search-run");
out.search = byId("search-results-list").children.map((c) => c.getAttribute("data-i18n"));
""",
    )

    assert out["inbox"] == ["", 0]
    assert out["search"] == ["search.results_hint"]
