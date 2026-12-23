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

from datacron import bootstrap
from datacron.companion import api as companion_api
from datacron.companion.api import run_companion_compaction
from datacron.core.config import reset_settings_cache
from datacron.i18n import t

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


@needs_node
@pytest.mark.parametrize(
    ("aside", "said"),
    [
        (
            ["_memory/archive/journal-2026-01.md"],
            "Done in part: 1 journal note archived. "
            "The report says what to check in the monthly summaries.",
        ),
        (
            ["_memory/archive/journal-2026-01.md", "j/two.md"],
            "Done in part: 1 journal note archived. The report lists the notes left aside.",
        ),
        ([], "Monthly summaries written, 1 journal note archived."),
    ],
)
def test_the_apply_says_notes_were_left_aside_only_when_one_was(
    tmp_path: Path, aside: list[str], said: str
) -> None:
    listed = json.dumps([{"rel_path": path, "reason": "x"} for path in aside])
    out = _run_page(
        tmp_path,
        f"""
routes["/api/compact-memory"] = (body) => [200, {{ dry_run: body.dry_run, older_than_days: 30,
  compacted_count: 1, candidate_journals: [{{ rel_path: "j/one.md" }}],
  digests_planned: [{{ month_bucket: "2026-01",
    digest_rel_path: "_memory/archive/journal-2026-01.md", source_note_count: 1 }}],
  skipped_notes: body.dry_run ? [] : {listed} }}];
APP_STATE.read_only = false;
APP_STATE.profile_write_enabled = true;
byId("inp-compact-days").value = "30";
window.confirm = () => true;
await runAction(null, runCompactionPreview);
await runAction(null, runCompactionApply);
out.said = byId("status-message").textContent;
""",
    )

    assert out == {"said": said}


@pytest.mark.asyncio
async def test_the_panel_gives_the_reasons_of_the_archiving_in_its_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = tmp_path / "memory"
    bootstrap.initialize_vault(memory)
    journal = memory / "_memory" / "journal"
    journal.mkdir(parents=True, exist_ok=True)
    (journal / "2020-01-10.md").write_bytes(b"\xff\xfe not UTF-8")
    monkeypatch.setattr(companion_api, "companion_locale", lambda _path=None: "fr")
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(memory))
    monkeypatch.setenv("DATACRON_READ_PATHS", str(memory))
    reset_settings_cache()

    out = await run_companion_compaction(
        {"older_than_days": 30, "dry_run": True}, profile_path=tmp_path / "companion.json"
    )

    reasons = [entry["reason"] for entry in out["skipped_notes"]]
    assert reasons == [t("cli.compact_memory.reason.note_unreadable", locale="fr")]
