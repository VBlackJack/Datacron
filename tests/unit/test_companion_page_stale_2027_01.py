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
"""What the panel keeps, hides or redraws when an answer is late, missing or refused."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

import pytest

from datacron.i18n import t

from .test_audit_20261221_companion import _run_page, needs_node
from .test_companion_after_repair_2026_12 import _DAMAGED_THEN_REPAIRED
from .test_companion_emergency_page import _page

# Requests of one route wait until the scenario lets them go, and a button of the card is
# held as a mouse holds it.
_HELD: Final[str] = r"""
const realCall = apiCall;
const gates = {};
apiCall = async (...args) => {
  const gate = gates[args[0]];
  if (gate) await new Promise((resolve) => gate.push(resolve));
  return realCall(...args);
};
const hold = (path) => { gates[path] = []; };
const free = async (path) => {
  const waiting = gates[path];
  delete gates[path];
  waiting.forEach((resolve) => resolve());
  await settle();
};
const ev = { button: 0, preventDefault() {} };
const press = async () => {
  (byId("emergency-card").listeners.pointerdown || []).forEach((fn) => fn(ev));
  await settle();
};
RESTORE_CLICK_MS = 500;
const releaseAndClick = async (id) => {
  windowListeners.pointerup(ev);
  if (windowListeners.click) windowListeners.click(ev);
  (byId(id).listeners.click || []).forEach((fn) => fn({ detail: 1 }));
  await settle();
};
const card = () => [said("emergency-now"), said("emergency-facts"), said("emergency-error"),
  shown("emergency-view")];
"""
_DISKS: Final[str] = "/api/emergency/disks"
_MEASURE: Final[str] = "/api/emergency/measure"


def _held(tmp_path: Path, scenario: str) -> dict[str, Any]:
    return _page(tmp_path, "en", _HELD + scenario)


@needs_node
@pytest.mark.parametrize("status", [200, 500], ids=["disks", "failure"])
def test_close_pressed_while_a_disk_answer_arrives_closes_the_card(
    tmp_path: Path, status: int
) -> None:
    out = _held(
        tmp_path,
        f"""
if ({status} === 500) routes["{_DISKS}"] = () => [500, {{ error: "boom" }}];
hold("{_DISKS}");
await click("btn-emergency-open");
const before = card();
await press();
await free("{_DISKS}");
out.held = [before, card()];
await releaseAndClick("btn-emergency-close");
out.closed = [shown("emergency-view"), shown("btn-emergency-open"), EMERGENCY.disks,
  EMERGENCY.error];
""",
    )

    assert out["held"][0] == out["held"][1]
    assert out["closed"] == [False, True, None, ""]


@needs_node
@pytest.mark.parametrize("status", [200, 500], ids=["sizes", "failure"])
def test_close_pressed_while_the_sizes_arrive_closes_the_card(tmp_path: Path, status: int) -> None:
    out = _held(
        tmp_path,
        f"""
routes["{_MEASURE}"] = () => [{status}, measured({{ files: 25000, minutes: 5 }})];
hold("{_MEASURE}");
await click("btn-emergency-open");
const before = card();
await press();
await free("{_MEASURE}");
out.held = [before, card(), EMERGENCY.measure];
await releaseAndClick("btn-emergency-close");
out.closed = [shown("emergency-view"), shown("btn-emergency-open"), EMERGENCY.measure];
""",
    )

    assert out["held"][0] == out["held"][1]
    assert out["held"][2] is None
    assert out["closed"] == [False, True, None]


@needs_node
def test_a_look_superseded_by_the_click_does_not_redraw(tmp_path: Path) -> None:
    out = _held(
        tmp_path,
        f"""
disks = [listed([stick()]), listed([other()])];
hold("{_DISKS}");
await click("btn-emergency-open");
await press();
const first = gates["{_DISKS}"];
hold("{_DISKS}");
first.forEach((resolve) => resolve());
await settle();
out.held = radios().length;
// The click asks again: the answer that waited for it is of no use any more.
await releaseAndClick("btn-emergency-again");
out.after = radios().length;
await free("{_DISKS}");
out.last = radios().map((row) => row.text);
""",
    )

    assert (out["held"], out["after"]) == (0, 0)
    assert len(out["last"]) == 1
    assert "SAVE (H:)" in out["last"][0]


@needs_node
@pytest.mark.parametrize("valid", [False, True], ids=["invalid-settings", "valid-settings"])
def test_the_damage_line_follows_the_settings_of_the_state_it_is_given(
    tmp_path: Path, valid: bool
) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + f"""
await click("btn-global-refresh");
const state = copy(STATE);
state.vault_config_snapshot.valid = {str(valid).lower()};
renderVaultsIndexDamage(state);
out.given = byId("vaults-index-damaged").hidden;
STATE.vault_config_snapshot.valid = {str(valid).lower()};
await click("btn-global-refresh");
out.read = byId("vaults-index-damaged").hidden;
""",
    )

    assert out == {"given": not valid, "read": not valid}


# A diagnosis on screen, and a panel whose state cannot be read.
_DIAGNOSED: Final[str] = (
    _DAMAGED_THEN_REPAIRED
    + r"""
STATE.readiness.index_stats = HEALTHY;
await click("btn-global-refresh");
await openDiagnostics();
const answering = routes["/api/state"];
const stop = () => { routes["/api/state"] = () => { throw new Error("gone"); }; };
"""
)


@needs_node
def test_a_stopped_panel_leaves_the_diagnosis_and_its_return_outdates_it(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _DIAGNOSED
        + r"""
stop();
await click("btn-global-refresh");
out.stopped = [PANEL_STOPPED, DOCTOR_LOADED, shown()];
// Any answer says that the panel is back, not only a state read.
await apiCall("/api/stats");
out.back = [PANEL_STOPPED, DOCTOR_LOADED, shown()];
out.asked = await openDiagnostics();
// Remembered once: a later return says nothing about the new result.
showPanelStopped();
await apiCall("/api/stats");
out.later = DOCTOR_LOADED;
""",
    )

    assert out["stopped"][:2] == [True, True]
    assert "INDEX OK" in out["stopped"][2]
    assert out["back"] == [False, False, ""]
    assert out["asked"] == 2
    assert out["later"] is True


@needs_node
def test_a_refusal_of_the_state_still_empties_the_diagnosis(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _DIAGNOSED
        + r"""
routes["/api/state"] = () => [500, { error: "boom" }];
await click("btn-global-refresh");
out.kept = [PANEL_STOPPED, DOCTOR_LOADED, shown()];
""",
    )

    assert out["kept"] == [False, False, ""]


@needs_node
def test_folders_saved_and_not_read_again_leave_no_line_of_the_former_folder(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + r"""
await click("btn-global-refresh");
const line = () => byId("vaults-index-damaged").hidden;
const home = () => [byId("home-status-badge").textContent, byId("home-cta-retry").hidden,
  byId("home-cta-retry").className, STATE_OLD];
out.before = line();
byId("inp-vault").value = "C:/elsewhere";
routes["/api/topology"] = () => [500, { error: "not loaded again",
  code: "saved_reload_failed" }];
await click("btn-save-topology");
out.saved = [line(), home(), byId("status-error").textContent];
await click("btn-global-refresh");
out.read = [line(), home()];
""",
    )
    old = t("companion.home.state_old", locale="en")

    assert out["before"] is False
    assert out["saved"][0] is True
    assert out["saved"][1] == [old, False, "btn btn-primary", True]
    assert "not loaded again" in out["saved"][2]
    assert out["read"][0] is False
    assert out["read"][1][0] != old
    assert out["read"][1][1] is True
    assert out["read"][1][3] is False


@needs_node
def test_a_stopped_panel_keeps_its_own_words_when_folders_are_taken(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
showPanelStopped();
const before = byId("home-status-badge").textContent;
acceptSavedTopology({ vault_path: "C:/elsewhere" });
out.badge = [before, byId("home-status-badge").textContent, STATE_OLD];
""",
    )

    assert out["badge"][0] == out["badge"][1]
    assert out["badge"][2] is False


@needs_node
def test_a_diagnosis_drawn_after_a_failed_state_read_outlives_the_next_answer(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + r"""
STATE.readiness.index_stats = HEALTHY;
await click("btn-global-refresh");
// The index is damaged now, and the read of the state that follows the diagnosis fails once.
STATE.readiness.index_stats = DAMAGED;
const answering = routes["/api/state"];
routes["/api/state"] = () => { routes["/api/state"] = answering; throw new Error("gone"); };
// The diagnosis itself says "damaged", which has the state read again.
routes["/api/doctor"] = () => [200, { overall: "error", checks: [{ name: "search_index",
  status: "error", summary: "BROKEN INDEX", details: { damaged: true } }] }];
// The next answer is that of the figures, asked once the result is drawn.
routes["/api/stats"] = () => { out.stoppedBefore = PANEL_STOPPED; return [200, {}]; };
await openDiagnostics();
out.after = [PANEL_STOPPED, DOCTOR_LOADED, shown()];
""",
    )

    assert out["stoppedBefore"] is True
    assert out["after"][:2] == [False, True]
    assert "BROKEN INDEX" in out["after"][2]


@needs_node
def test_damage_refused_after_the_settings_were_repaired_reads_the_state_once(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + r"""
STATE.vault_config_snapshot.valid = false;
await click("btn-global-refresh");
const line = () => byId("vaults-index-damaged").hidden;
const reads = () => calls.filter((c) => c[0] === "/api/state").length;
routes["/api/search"] = () => [409, { error: "damaged", code: "index_damaged" }];
const search = async () => {
  calls.length = 0;
  byId("inp-search-query").value = "q";
  await click("btn-search-run");
  return [reads(), line()];
};
out.invalid = await search();
// Repaired in an editor, without a Refresh.
STATE.vault_config_snapshot.valid = true;
out.repaired = await search();
out.known = await search();
""",
    )

    assert out == {"invalid": [1, True], "repaired": [1, False], "known": [0, False]}
