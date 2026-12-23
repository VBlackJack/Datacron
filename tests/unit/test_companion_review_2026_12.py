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
"""The pages that show what was written: inbox, history, search and graph."""

from __future__ import annotations

from pathlib import Path

import pytest

from datacron.backup.settings import ENV_BACKUP_CONFIG, BackupProfile, profile_key, update_profile
from datacron.companion import api as companion_api
from datacron.core.config import Settings, reset_settings_cache

from .test_audit_20261221_companion import _run_page, needs_node


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    reset_settings_cache()


# --- a load that failed ------------------------------------------------------------


@needs_node
@pytest.mark.parametrize(
    ("route", "button", "box", "tab"),
    [
        ("/api/history", "btn-history-reload", "history-output", "history"),
        ("/api/graph-health", "btn-graph-analyze", "graph-output", "graph"),
        ("/api/doctor", "btn-doctor-run", "doctor-output", "doctor"),
        ("/api/search", "btn-search-run", "search-results-list", "search"),
    ],
)
def test_refresh_asks_again_for_a_list_whose_load_failed(
    tmp_path: Path, route: str, button: str, box: str, tab: str
) -> None:
    out = _run_page(
        tmp_path,
        f"""
byId("inp-search-query").value = "word";
activePage = {{ id: "tab-{tab}" }};
let tries = 0;
routes["/api/stats"] = () => [500, {{ error: "boom" }}];
routes["{route}"] = () => {{ tries += 1; return [500, {{ error: "boom" }}]; }};
await click("{button}");
await click("btn-global-refresh");
await click("btn-global-refresh");
out.tries = tries;
""",
    )

    assert out["tries"] == 3


@needs_node
def test_refresh_brings_back_an_inbox_whose_load_failed(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
activePage = { id: "tab-inbox" };
let broken = false;
routes["/api/inbox"] = () => (broken
  ? [500, { error: "boom" }]
  : [200, { operations: [], total: 0, state_hash: "h", writes_enabled: true }]);
await click("btn-inbox-reload");
broken = true;
await click("btn-global-refresh");
out.failed = byId("inbox-list").children.map((c) => c.textContent);
broken = false;
await click("btn-global-refresh");
out.back = [byId("inbox-list").children.length, byId("inbox-list").textContent];
""",
    )

    assert out["failed"] == ["This could not be loaded.", "Try again"]
    assert out["back"] == [0, "No changes to review."]


@needs_node
def test_a_failed_diagnosis_says_so_in_the_metrics_box_too(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/doctor"] = () => [500, { error: "boom" }];
await click("btn-doctor-run");
out.stats = byId("doctor-stats-output").textContent;
""",
    )

    assert out["stats"] == "This could not be loaded."


@needs_node
def test_try_again_after_a_failed_refresh_sends_the_last_search(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
activePage = { id: "tab-search" };
const sent = [];
let fail = false;
routes["/api/search"] = (body) => {
  sent.push(body.query);
  return fail ? [500, { error: "boom" }] : [200, { results: [] }];
};
byId("inp-search-query").value = "first";
await click("btn-search-run");
fail = true;
await click("btn-global-refresh");
byId("inp-search-query").value = "typed since";
byId("search-results-list").children[1].listeners.click.forEach((fn) => fn());
await settle();
out.sent = sent;
""",
    )

    assert out["sent"] == ["first", "first", "first"]


@needs_node
def test_a_stopped_panel_drops_the_review_count_and_the_guide_ticks(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
REVIEW_COUNT = 3;
renderReviewCount();
byId("home-step1-state").textContent = "Done";
routes["/api/state"] = () => { throw new TypeError("Failed to fetch"); };
await click("btn-global-refresh");
out.review = [byId("home-review").hidden, byId("home-review-text").textContent];
out.tick = byId("home-step1-state").textContent;
""",
    )

    assert out["review"] == [True, ""]
    assert out["tick"] == ""


def test_a_stored_backup_without_a_nameable_command_says_it_holds_a_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    profile = BackupProfile(
        vault_root=str(vault), memory_root=None, destination=str(tmp_path / "copies")
    )
    update_profile(profile_key(vault), lambda _current: profile)
    monkeypatch.setattr(companion_api, "configure_command", lambda _vault, _memory: None)

    view = companion_api._backup_view(vault, Settings(vault_root=vault), "en")

    assert view["documents_excluded"] is True
    assert view["docs_command_is_notice"] is True
