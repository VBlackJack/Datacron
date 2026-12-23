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
"""The count of changes to review writes nothing and leaves the person's own undos out."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

from datacron.companion.inbox import revert_companion_inbox
from datacron.core.config import COMPANION_REVERT_ACTOR, SIDECAR_DIR_NAME

from .test_companion_inbox import NOTE_REL, _list, _profile, _seed_four, _vault


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else b""
        for path in sorted(root.rglob("*"))
    }


def test_the_count_of_a_folder_never_indexed_creates_nothing(tmp_path: Path) -> None:
    vault = tmp_path / "plain"
    vault.mkdir()
    (vault / "a.md").write_bytes(b"# A\n")
    profile = _profile(tmp_path, vault, enable_write=False)
    before = _tree(vault)

    assert _list(profile, count_only="true") == {"total": 0}
    assert _tree(vault) == before


def test_the_count_leaves_an_old_journal_as_it_is(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    profile = _profile(tmp_path, vault, enable_write=False)
    journal = next((vault / SIDECAR_DIR_NAME).rglob("operations.jsonl"))
    records = [json.loads(line) for line in journal.read_bytes().splitlines()]
    for record in records:
        record.pop("format_version")
        record.pop("prev_hash", None)
    journal.write_bytes(b"".join(json.dumps(record).encode("ascii") + b"\n" for record in records))
    shutil.rmtree(vault / SIDECAR_DIR_NAME / "locks")
    before = _tree(vault)

    assert _list(profile, count_only="true") == {"total": len(records)}
    assert _tree(vault) == before


def test_your_own_undo_is_not_counted_and_stays_listed(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    profile = _profile(tmp_path, vault)
    listed = _list(profile)
    row = next(row for row in listed["operations"] if row["tool"] == "append_journal")
    asyncio.run(
        revert_companion_inbox(
            {"operation_id": row["operation_id"], "expected_hash": row["content_hash"]},
            profile_path=profile,
        )
    )
    assert row["rel_path"] == NOTE_REL

    everything = _list(profile, unreviewed="false")["operations"]
    to_review = _list(profile)["operations"]

    assert everything[0]["actor"] == COMPANION_REVERT_ACTOR
    assert len(everything) == listed["total"] + 1
    assert [row["actor"] for row in to_review].count(COMPANION_REVERT_ACTOR) == 0
    # The person's restore took the addition and the later restore back: neither is left.
    assert sorted(row["tool"] for row in to_review) == ["create_note_ai", "patch_note_section"]
    assert _list(profile, count_only="true") == {"total": listed["total"] - 2}
