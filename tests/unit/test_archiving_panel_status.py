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

from typing import TYPE_CHECKING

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
