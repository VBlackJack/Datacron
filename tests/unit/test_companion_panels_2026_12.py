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
"""Result boxes, page titles, the backup command, a page with no vault and what is to do."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from datacron.companion import api as companion_api
from datacron.companion.api import companion_i18n_bundle
from datacron.companion.theme import verify_theme_wcag_aa
from datacron.companion.ui import render_companion_html
from datacron.core.config import Settings

from .test_audit_20261221_companion import _run_page, needs_node

_PAGES = (
    "home",
    "vaults",
    "search",
    "graph",
    "mcp",
    "history",
    "inbox",
    "doctor",
    "settings",
)
_RESULT_PANELS = (
    "vaults-output",
    "search-preview-box",
    "graph-output",
    "compact-output",
    "history-output",
)


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="module")
def html() -> str:
    return render_companion_html("t", i18n=companion_i18n_bundle("en"), lang="en", nonce="n")


def test_an_empty_result_box_is_hidden_and_a_sentence_stands_for_it(html: str) -> None:
    for panel in _RESULT_PANELS:
        tag = re.search(rf'<div[^>]*id="{panel}"[^>]*>', html)
        assert tag is not None
        assert " hidden" in tag.group(0), panel
        assert re.search(rf'id="{panel}-hint"[^>]*>[^<]+</p>', html), panel
    # The result of an update is under the buttons that start it, not inside the migration.
    assert html.index('id="btn-sync-rebuild"') < html.index('id="vaults-output"')
    assert html.index('id="vaults-output"') < html.index('data-i18n="vaults.migrate_title"')
    assert 'id="doctor-output" class="mono-box panel" aria-live="polite"></div>' in html


@needs_node
def test_each_writer_shows_its_box_and_a_vault_change_hides_them_again(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        f"""
const ids = {list(_RESULT_PANELS)};
const hidden = () => ids.map((id) => byId(id).hidden);
renderSync({{ mode: "incremental", stats: {{}} }});
renderSearchPreview({{ note_rel_path: "a.md" }});
renderGraph({{ broken_link_count: 0, orphan_note_count: 0, cross_vault_link_count: 0 }});
renderCompaction({{ compacted_count: 0 }});
renderHistory({{ operations: [] }});
out.shown = hidden();
const moved = copy(STATE);
moved.profile_snapshot.profile.vault_path = "D:/elsewhere";
renderState(moved);
await settle();
out.again = hidden();
""",
    )

    assert out["shown"] == [False] * len(_RESULT_PANELS)
    assert out["again"] == [True] * len(_RESULT_PANELS)


def test_every_page_is_titled_as_the_menu_names_it(html: str) -> None:
    for page in _PAGES:
        section = html[html.index(f'<section id="tab-{page}"') :]
        heading = re.search(r'<h1 class="headline"[^>]*data-i18n="([^"]+)">([^<]+)</h1>', section)
        assert heading is not None
        assert heading.group(1) == f"nav.{page}"
    for title in (
        "vaults.folders_title",
        "graph.check_title",
        "mcp.setup_title",
        "history.recent_title",
        "doctor.checks_title",
        "settings.vault_title",
    ):
        assert f'<h2 data-i18n="{title}">' in html


@needs_node
def test_the_window_is_named_after_the_page_shown(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
document.querySelector = (s) => (s === ".nav-btn.active"
  ? { getAttribute: () => "nav.graph" } : null);
activateTab("graph", false);
out.title = document.title;
""",
    )

    assert out["title"] == "Graph & Memory - Datacron"


@needs_node
def test_the_backup_command_is_copied_and_the_help_page_is_linked(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderBackup({ state: "none", command: "datacron backup configure --vault 'D:/n'" });
out.buttons = [byId("btn-copy-backup-command").hidden, byId("btn-copy-docs-command").hidden,
  byId("backup-command-where").hidden];
out.link = byId("backup-help-link").getAttribute("href");
const copied = [];
Object.defineProperty(globalThis, "navigator",
  { value: { clipboard: { writeText: async (v) => copied.push(v) } }, configurable: true });
await click("btn-copy-backup-command");
out.copied = copied;
out.said = byId("status-message").textContent;
renderBackup({ state: "ok" });
out.after = [byId("btn-copy-backup-command").hidden, byId("backup-command-where").hidden];
""",
    )

    assert out["buttons"] == [False, True, False]
    assert out["link"].endswith("/docs/en/backup-and-transfer.md")
    assert out["copied"] == ["datacron backup configure --vault 'D:/n'"]
    assert out["said"] == "Copied."
    assert out["after"] == [True, True]
    assert verify_theme_wcag_aa()["link_on_card"] >= 4.5
    for lang in ("en", "fr"):
        assert (Path(__file__).parents[2] / "docs" / lang / "backup-and-transfer.md").is_file()


@needs_node
def test_with_no_vault_the_inbox_and_history_say_to_choose_one(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
APP_STATE.readiness.vault_ready = false;
INBOX.loaded = true;
INBOX.rows = [];
INBOX.writesEnabled = false;
renderInboxList();
out.inbox = [byId("inbox-list").textContent, byId("inbox-summary").textContent,
  byId("inbox-writes-hint").hidden];
renderHistory({ operations: [] });
out.history = byId("history-output").textContent;
""",
    )

    assert out["inbox"] == ["Choose a notes folder first.\nChoose the folders", "", True]
    assert out["history"] == "Choose a notes folder first.\nChoose the folders"


@needs_node
def test_a_missing_backup_is_listed_first_as_something_to_do(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const report = (state) => ({ overall: "ok", checks: [
  { name: "vault", status: "ok", summary: "Fine." },
  { name: "backup", status: "ok", summary: "No backup.", details: { state: state } } ] });
const items = (node) => node.children.flatMap(
  (c) => c.className === "doctor-item" ? [c] : items(c));
const rows = () => items(byId("doctor-checks"))
  .map((li) => [li.children[0].textContent, li.children[0].className]);
const headings = () => byId("doctor-checks").children
  .map((c) => c.textContent).filter((t) => t.startsWith("What to do"));
renderDoctor(report("none"));
out.none = [rows(), headings(), byId("doctor-overall-badge").textContent];
renderDoctor(report("ok"));
out.fine = [rows(), headings()];
""",
    )

    first, second = out["none"][0]
    assert first == ["TO DO", "badge badge-warn"]
    assert second == ["OK", "badge badge-ok"]
    assert out["none"][1] == ["What to do (1)"]
    assert "OK" in out["none"][2]
    assert [row[0] for row in out["fine"][0]] == ["OK", "OK"]
    assert out["fine"][1] == []


@needs_node
def test_a_notice_in_place_of_a_command_has_no_copy_button(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const read = () => ["btn-copy-backup-command", "btn-copy-docs-command", "backup-command-where"]
  .map((id) => byId(id).hidden);
renderBackup({ state: "none", command: "A folder name...", command_is_notice: true });
out.command = read();
renderBackup({ state: "ok", documents_excluded: true, docs_command: "A folder name...",
  docs_command_is_notice: true });
out.docs = read();
""",
    )

    assert out["command"] == [True, True, True]
    assert out["docs"] == [True, True, True]


@pytest.mark.parametrize("shown", [True, False])
def test_the_backup_view_says_when_it_holds_no_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: bool
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    if not shown:
        # A folder name with an invisible character, without creating one on disk.
        monkeypatch.setattr(companion_api, "configure_command", lambda _vault, _memory: None)

    view = companion_api._backup_view(vault, Settings(vault_root=vault), "en")

    assert view["state"] == "none"
    assert view.get("command_is_notice", False) is not shown
