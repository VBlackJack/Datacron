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
"""The owner learns about a failed, late or missing backup without asking for it."""

from __future__ import annotations

from pathlib import Path

from .test_audit_20261221_companion import _iss, _routine, _run_page, needs_node


def test_the_uninstaller_removes_the_scheduled_backup_and_never_blocks() -> None:
    remover = _routine("CurUninstallStepChanged")
    command = remover.index("'backup schedule --remove'")
    step = remover[command : remover.index("'protocol uninstall", command)]

    assert "Exec(" in step
    assert "Log(" in step
    assert "Abort" not in step and "MsgBox" not in step
    assert command < remover.index("usPostUninstall")
    assert "backup.json" not in _iss()


@needs_node
def test_the_search_results_say_how_many_locked_notes_were_left_out(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderSearchResults({ results: [], skipped_unreadable_notes: 2 });
out.empty = byId("search-results-list").textContent;
renderSearchResults({
  results: [{ note_rel_path: "a.md" }], skipped_unreadable_notes: 1 });
out.found = byId("search-results-list").textContent;
""",
    )

    assert "2 locked or unreadable notes were left out" in out["empty"]
    assert "1 locked or unreadable note was left out" in out["found"]


@needs_node
def test_a_compaction_that_skipped_a_month_says_done_in_part(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let skipped = [{ rel_path: "_memory/_archive/journal-2026-01.md", reason: "refused" }];
routes["/api/compact-memory"] = (body) => [200, {
  dry_run: body.dry_run, compacted_count: 1, skipped_notes: body.dry_run ? [] : skipped }];
await click("btn-compact-preview");
await click("btn-compact-apply");
out.partial = byId("status-message").textContent;
skipped = [];
await click("btn-compact-preview");
await click("btn-compact-apply");
out.complete = byId("status-message").textContent;
""",
    )

    assert out["partial"].startswith("Compaction done in part: 1 note compacted.")
    assert out["complete"] == "Compaction applied, 1 note compacted."
