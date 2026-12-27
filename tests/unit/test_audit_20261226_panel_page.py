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
"""Page defects: the printed sheet, a late diagnosis, the restart line, layout and search."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from datacron.companion.api import companion_i18n_bundle
from datacron.companion.ui import render_companion_html
from datacron.i18n import t

from .test_audit_20261221_companion import _run_page, needs_node
from .test_companion_after_repair_2026_12 import _DAMAGED_THEN_REPAIRED
from .test_companion_locked_page import _page


@needs_node
def test_the_sheet_leaves_the_page_with_home_and_comes_back(tmp_path: Path) -> None:
    out = _page(
        tmp_path,
        "en",
        r"""
await toWords();
await click("btn-locked-new-first");
const sheet = () => ["data-sheet" in document.body.attrs,
  byId("locked-sheet").children.map((page) => page.textContent).join("|")];
out.home = sheet();
activePage = { id: "tab-search" };
activateTab("search");
out.away = sheet();
activePage = { id: "tab-home" };
activateTab("home");
out.back = sheet();
""",
    )

    assert out["home"][0] is True
    assert out["away"] == [False, ""]
    assert out["back"] == out["home"]


@needs_node
def test_a_page_without_a_sheet_box_can_still_change_tab(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
document.getElementById = (id) => (id === "locked-sheet" ? null : byId(id));
activateTab("graph", false);
out.done = true;
""",
    )

    assert out["done"] is True


_CHECK_WHILE_DIAGNOSING: str = r"""
await openDiagnostics();
activePage = { id: "tab-doctor" };
BACKUP_LIST = { rows: [], last: "full.zip" };
const said = [];
const say = setStatus;
setStatus = (text, kind) => { said.push(String(text)); say(text, kind); };
const later = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
"""


@needs_node
def test_a_diagnosis_run_as_a_check_ends_is_not_emptied_under_it(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + _CHECK_WHILE_DIAGNOSING
        + r"""
loadStats = () => later(500);
reloadOpenBackupList = () => {
  byId("btn-doctor-run").listeners.click.forEach((fn) => fn());
  return later(50);
};
await followBackupCheck("full.zip", async () => ({ status: "verified", files: 5 }), false);
await later(2000);
out.said = said;
out.loaded = DOCTOR_LOADED;
""",
    )

    assert not [text for text in out["said"] if "null" in text]
    assert out["loaded"] is True


@needs_node
def test_a_diagnosis_emptied_while_it_loads_is_not_announced(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _DAMAGED_THEN_REPAIRED
        + _CHECK_WHILE_DIAGNOSING
        + r"""
loadStats = async () => { outdateDiagnosis(); };
await click("btn-doctor-run");
out.said = said;
""",
    )

    assert not [text for text in out["said"] if "null" in text]


@needs_node
def test_a_move_that_rewrote_assistants_asks_to_restart_them(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
const install = (name, installed) => ({ client_id: name, display_name: name,
  scope: "user", installed: installed, detail: "", write: false });
routes["/api/migrate"] = (body) => (body.preview
  ? [200, { preview: { memory_missing: false } }]
  : [200, { migration: { vault_path: body.vault_path,
      memory_vault_path: body.memory_vault_path, copied_sidecar_files: 1,
      copied_memory_files: 1, verified_files: 2, resumed_files: 0, indexed_notes: 3,
      indexed_chunks: 3, source_cleaned: false, clients_reconfigured: true,
      client_installs: [install("Cursor", true), install("Broken", false)],
      client_errors: [], profile_updated: true, warnings: [] } }]);
await click("btn-global-refresh");
byId("inp-vault").value = "C:/notes";
byId("inp-mem-vault").value = "C:/memory";
byId("chk-keep-source").checked = true;
byId("chk-migrate-clients").checked = true;
await runAction(null, runMigration);
await settle();
out.pending = RESTART_PENDING;
out.line = [byId("home-restart").hidden, byId("home-restart-text").textContent];
""",
    )

    assert out["pending"] == ["Cursor"]
    assert out["line"][0] is False
    assert "Cursor" in out["line"][1]


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
def test_a_search_that_could_not_cover_a_folder_says_so(tmp_path: Path, lang: str) -> None:
    out = _run_page(
        tmp_path,
        f"STATE.i18n = {json.dumps(companion_i18n_bundle(lang))};\n"
        + r"""
await click("btn-global-refresh");
const shown = (res) => { renderSearchResults(res);
  return byId("search-results-list").textContent; };
LAST_SEARCH_REQUEST = { query: "x", folder: "", mode: "regex" };
out.empty = shown({ results: [], search_incomplete: true });
out.found = shown({ results: [{ note_title: "A", note_rel_path: "a.md" }],
  search_incomplete: true });
out.whole = shown({ results: [] });
""",
    )

    text = t("companion.search.results_incomplete", locale=lang)
    assert text in out["empty"]
    assert text in out["found"]
    assert text not in out["whole"]


def test_the_diagnosis_wraps_long_paths_and_disclosures_are_tall_enough() -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    css = html[html.index("<style") : html.index("</style>")]

    assert "#doctor-checks { overflow-wrap: anywhere; }" in css
    assert "#doctor-checks ul { padding-inline-start: 1.5em; }" in css
    assert (
        "summary {\n  line-height: 1.5;\n"
        "  padding-block: calc((var(--control-height) - 1.5em) / 2);\n  cursor: pointer;\n}"
    ) in css
    assert (
        "#mcp-targets-box summary { padding-block: calc((var(--control-height) - 1.5em) / 4); }"
    ) in css
    assert "summary h2 { display: inline; }" in css
