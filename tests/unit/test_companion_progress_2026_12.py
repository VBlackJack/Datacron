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

from pathlib import Path

import pytest

from datacron.companion.api import companion_i18n_bundle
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

    assert out["said"] == ["This list could not be loaded.", "Try again"]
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
