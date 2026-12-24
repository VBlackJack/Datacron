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
"""What the panel shows after a repair of the index, or of anything else it checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import pytest

from datacron.companion.api import companion_i18n_bundle
from datacron.i18n import t

from .test_audit_20261221_companion import _run_page, needs_node

# The diagnosis says what the index is like when it is asked; a rebuild repairs it.
_DAMAGED_THEN_REPAIRED: Final[str] = r"""
const DAMAGED = { note_count: 0, chunk_count: 0, generation: 0, problem: "damaged" };
const HEALTHY = { note_count: 3, chunk_count: 3, generation: 1 };
STATE.readiness.vault_ready = true;
STATE.readiness.vault_mode = "single";
STATE.readiness.index_stats = DAMAGED;
routes["/api/doctor"] = () => {
  const bad = Boolean(STATE.readiness.index_stats.problem);
  return [200, { overall: bad ? "error" : "ok", checks: [{ name: "search_index",
    status: bad ? "error" : "ok", summary: bad ? "BROKEN INDEX" : "INDEX OK" }] }];
};
routes["/api/stats"] = () => [200, {}];
routes["/api/sync"] = () => {
  STATE.readiness.index_stats = HEALTHY;
  return [200, { mode: "rebuild", stats: { checked_notes: 3 } }];
};
const nav = byId("nav-doctor");
nav.attrs["data-tab"] = "doctor";
document.querySelectorAll = (s) => (s === ".nav-btn" ? [nav] : []);
windowListeners["DOMContentLoaded"]();
await settle();
calls.length = 0;
const asked = () => calls.filter((c) => c[0] === "/api/doctor").length;
const openDiagnostics = async () => { await click("nav-doctor"); return asked(); };
const shown = () => byId("doctor-checks").textContent;
const rebuild = async () => {
  await runAction(null, () => updateIndexAndAnnounce(true));
  await settle();
};
const changeLanguage = async () => {
  byId("lang-select").value = "en";
  routes["/api/preferences"] = () => [200, {
    i18n: STATE.i18n, profile_snapshot: STATE.profile_snapshot }];
  byId("lang-select").listeners.change.forEach((fn) => fn());
  await settle();
};
"""


@needs_node
def test_diagnostics_is_checked_again_after_a_rebuild(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + r"""
await click("btn-global-refresh");
out.first = [await openDiagnostics(), shown()];
out.again = await openDiagnostics();
await rebuild();
out.afterRebuild = asked();
await changeLanguage();
out.afterLanguage = asked();
out.second = [await openDiagnostics(), shown()];
out.last = await openDiagnostics();
await changeLanguage();
out.kept = [DOCTOR_LOADED, shown()];
""",
    )

    assert out["first"][0] == 1
    assert "BROKEN INDEX" in out["first"][1]
    assert out["again"] == 1
    # Nothing is run behind the back of a page that is not in view.
    assert (out["afterRebuild"], out["afterLanguage"]) == (1, 1)
    assert out["second"][0] == 2
    assert "INDEX OK" in out["second"][1]
    assert "BROKEN INDEX" not in out["second"][1]
    assert out["last"] == 2
    assert out["kept"][0] is True
    assert "INDEX OK" in out["kept"][1]


@needs_node
def test_refresh_on_diagnostics_runs_the_checks_once(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + r"""
await openDiagnostics();
activePage = { id: "tab-doctor" };
STATE.readiness.index_stats = HEALTHY;
calls.length = 0;
await click("btn-global-refresh");
out.asked = asked();
out.shown = shown();
""",
    )

    assert out["asked"] == 1
    assert "INDEX OK" in out["shown"]


@needs_node
@pytest.mark.parametrize(
    "action",
    [
        # The state read says damaged where the kept result says readable.
        'STATE.readiness.index_stats = DAMAGED; await click("btn-global-refresh");',
        # The action is done, and the page could not be read after it.
        'routes["/api/state"] = () => [500, { error: "boom" }]; await rebuild();',
        # Saved, and the panel could not load it again.
        'routes["/api/topology"] = () => [500, { error: "boom", code: "saved_reload_failed" }];'
        ' await click("btn-save-topology");',
    ],
    ids=["state-says-damaged", "state-not-read", "saved-not-reloaded"],
)
def test_a_kept_result_does_not_outlive_what_it_described(tmp_path: Path, action: str) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + f"""
STATE.readiness.index_stats = HEALTHY;
await click("btn-global-refresh");
await openDiagnostics();
{action}
out.kept = [DOCTOR_LOADED, shown()];
out.asked = await openDiagnostics();
""",
    )

    assert out["kept"] == [False, ""]
    assert out["asked"] == 2


@needs_node
def test_a_check_of_a_copy_runs_the_checks_in_view_again(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + r"""
await openDiagnostics();
activePage = { id: "tab-doctor" };
BACKUP_LIST = { rows: [], last: "full.zip" };
await followBackupCheck("full.zip", async () => ({ status: "verified", files: 5 }), false);
await settle();
out.asked = asked();
""",
    )

    assert out["asked"] == 2


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
@pytest.mark.parametrize("read_only", [False, True], ids=["writable", "read-only"])
def test_vaults_and_index_says_that_the_index_is_damaged(
    tmp_path: Path, lang: str, read_only: bool
) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + f"""
STATE.i18n = {json.dumps(companion_i18n_bundle(lang))};
STATE.read_only = {json.dumps(read_only)};
const line = () => byId("vaults-index-damaged");
await click("btn-global-refresh");
out.damaged = [line().hidden, line().textContent];
await rebuild();
out.repaired = [line().hidden, line().textContent, byId("vaults-output").textContent !== ""];
""",
    )

    key = "verdict_index_damaged_read_only" if read_only else "verdict_index_damaged"
    assert out["damaged"] == [False, t(f"companion.home.{key}", locale=lang)]
    assert out["repaired"] == [True, "", True]


@needs_node
def test_a_rebuild_the_page_could_not_read_after_leaves_no_damage_line(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + r"""
await click("btn-global-refresh");
routes["/api/state"] = () => [500, { error: "boom" }];
await rebuild();
out.hidden = byId("vaults-index-damaged").hidden;
""",
    )

    assert out["hidden"] is True
