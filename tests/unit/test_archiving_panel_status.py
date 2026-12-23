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
"""The panel says how many journal notes a preview would archive."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from .test_audit_20261221_companion import _run_page, needs_node

if TYPE_CHECKING:
    from pathlib import Path


@needs_node
def test_a_preview_does_not_subtract_the_left_aside_notes_twice(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/compact-memory"] = () => [200, { dry_run: true, older_than_days: 30,
  compacted_count: 0, digests_written: 0, digests_planned: [], superseded_notes: [],
  candidate_journals: [{ rel_path: "j/one.md" }, { rel_path: "j/two.md" }],
  skipped_notes: [{ rel_path: "j/three.md", reason: "locked" }] }];
let said = "";
const tell = setStatus;
setStatus = (text, ...rest) => { said = text; return tell(text, ...rest); };
await click("btn-compact-preview");
out.said = said;
""",
    )

    assert out["said"] == "Preview finished, 2 journal notes would be archived."


@needs_node
@pytest.mark.parametrize(
    ("candidates", "locked", "said"),
    [
        (["j/one.md"], False, "Preview finished, 1 journal note would be archived."),
        ([], True, "Preview finished, 0 journal notes would be archived."),
    ],
)
def test_a_left_aside_note_neither_lowers_the_count_nor_locks_the_apply(
    tmp_path: Path, candidates: list[str], locked: bool, said: str
) -> None:
    listed = json.dumps([{"rel_path": path} for path in candidates])
    out = _run_page(
        tmp_path,
        f"""
routes["/api/compact-memory"] = () => [200, {{ dry_run: true, older_than_days: 30,
  candidate_journals: {listed},
  skipped_notes: [{{ rel_path: "j/two.md", reason: "locked" }}] }}];
APP_STATE.read_only = false;
APP_STATE.profile_write_enabled = true;
byId("inp-compact-days").value = "30";
await runAction(null, runCompactionPreview);
const apply = byId("btn-compact-apply");
out.locked = Boolean(apply.dataset.locked);
out.why = apply.getAttribute("aria-describedby") || null;
out.said = byId("status-message").textContent;
""",
    )

    why = "compact-nothing" if locked else None
    assert out == {"locked": locked, "why": why, "said": said}
