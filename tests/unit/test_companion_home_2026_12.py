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
"""Home answers whether Datacron works, names one next step and counts what waits."""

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


_HOME_JS = r"""
const entry = (name, registration) => ({ display_name: name, registration: registration,
  scope: "user", config_path: name });
function home(notes, targets, changes) {
  const state = copy(STATE);
  state.readiness.vault_ready = true;
  state.readiness.vault_mode = "single";
  state.readiness.index_stats = { note_count: notes, chunk_count: notes, generation: 1 };
  state.mcp_targets = targets;
  Object.assign(state.readiness, changes || {});
  return state;
}
const ids = ["home-cta-vaults", "home-cta-sync", "home-cta-connect", "home-cta-search"];
const shown = () => ({
  verdict: byId("home-verdict").textContent,
  primary: ids.filter((id) => byId(id).className === "btn btn-primary"),
  steps: [1, 2, 3, 4].map((n) => byId("home-step" + n + "-state").textContent),
  open: byId("home-guide").open
});
const draw = (state) => { APP_STATE = state; renderHome(state); return shown(); };
"""


@needs_node
def test_home_gives_one_sentence_one_next_step_and_ticks_what_is_done(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _HOME_JS
        + """
out.unset = draw(home(0, [], { vault_ready: false, vault_mode: "unconfigured" }));
out.empty = draw(home(0, []));
const locked = home(0, []);
locked.read_only = true;
out.locked = draw(locked);
out.alone = draw(home(2, [entry("A", "not_registered")]));
out.ready = draw(home(2, [entry("A", "registered_this_vault"),
  entry("A", "registered_this_vault"), entry("B", "registered_this_vault")]));
out.clients = byId("stat-clients").textContent;
out.unnamed = draw(home(1, [entry("A", "registered_vault_unspecified")]));
out.gone = draw(home(2, [entry("A", "registered_this_vault")],
  { folder_missing: { path: "D:/gone" } }));
""",
    )

    assert out["unset"]["verdict"] == "Choose the folder that holds your notes."
    assert out["unset"]["primary"] == ["home-cta-vaults"]
    assert out["unset"]["steps"] == ["", "Optional", "", ""]
    assert out["empty"]["verdict"] == "No note is in the index yet."
    assert out["empty"]["primary"] == ["home-cta-sync"]
    assert out["empty"]["steps"] == ["Done", "Optional", "", ""]
    assert "read-only" in out["locked"]["verdict"]
    assert out["locked"]["primary"] == []
    assert out["alone"]["primary"] == ["home-cta-connect"]
    assert out["alone"]["verdict"] == "No AI assistant is configured for this vault yet."
    assert out["alone"]["open"] is True
    assert out["ready"]["verdict"] == "Ready: 2 notes in the index, 2 AI assistants configured."
    assert out["ready"]["primary"] == ["home-cta-search"]
    assert out["ready"]["steps"] == ["Done", "Optional", "Done", "Done"]
    assert out["ready"]["open"] is False
    assert out["clients"] == "2"
    assert out["unnamed"]["verdict"].startswith("Ready: 1 note in the index.")
    assert "does not name its folder" in out["unnamed"]["verdict"]
    assert out["gone"]["steps"] == ["", "Optional", "", ""]
    assert out["gone"]["primary"] == ["home-cta-vaults"]


@needs_node
def test_home_counts_the_changes_to_review_and_shows_no_zero_on_failure(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const read = () => [byId("home-review").hidden, byId("home-review-text").textContent];
// The page of the harness loaded with no inbox to ask: the count failed.
out.unknown = [...read(), byId("stopped-banner").textContent, byId("status-error").textContent];
const answer = (total) => [200, { operations: [], total: total, state_hash: "h",
  writes_enabled: true }];
routes["/api/inbox"] = () => answer(3);
await loadReviewCount();
out.three = read();
routes["/api/inbox"] = () => answer(0);
await loadReviewCount();
out.none = read();
routes["/api/inbox"] = () => [500, { error: "boom" }];
await loadReviewCount();
out.failed = [...read(), byId("status-error").textContent];
routes["/api/inbox"] = () => answer(1);
await click("btn-global-refresh");
out.refreshed = read();
await click("home-cta-inbox");
out.asked = calls.filter((c) => c[0] === "/api/inbox").length;
""",
    )

    assert out["unknown"] == [True, "", "", ""]
    assert out["three"] == [False, "3 changes to review."]
    assert out["none"] == [False, "Nothing to review."]
    assert out["failed"] == [True, "", ""]
    assert out["refreshed"] == [False, "1 change to review."]
    assert out["asked"] >= 5


def test_home_says_what_datacron_is_and_names_the_languages() -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("fr"), lang="fr", nonce="n")

    assert ">Français</option>" in html
    assert ">English</option>" in html
    assert '<img class="brand-icon" alt="" src="data:image/png;base64,' in html
    assert "stat-gen" not in html
