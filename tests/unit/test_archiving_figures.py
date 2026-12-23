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
"""The figures of the archiving count what is archived, and nothing left aside."""

from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING, Final

import pytest
from typer.testing import CliRunner

from datacron import bootstrap
from datacron.cli import app
from datacron.core.config import Settings
from datacron.i18n import t
from datacron.memory_compaction import MemoryCompactionReport, compact_vault_memory

if TYPE_CHECKING:
    from pathlib import Path

_TODAY: Final[date] = date(2026, 6, 1)
_FLOW_NOTE: Final[bytes] = (
    b"---\n{id: 01J00000000000000000000903, title: flow, tags: [journal]}\n---\n"
    b"# 2026-01-20\n\nFlow entry.\n"
)
_FLOW_DIGEST: Final[bytes] = (
    b"---\n{id: 01J00000000000000000000999, title: digest}\n---\n# Digest\n"
)
_SECRET: Final[str] = "token: ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2
_JSON_KEYS: Final[frozenset[str]] = frozenset(
    {
        "dry_run",
        "older_than_days",
        "cutoff_date",
        "compacted_count",
        "digests_written",
        "candidate_journals",
        "digests_planned",
        "superseded_notes",
        "skipped_notes",
    }
)


def _journal(memory: Path, stem: str, number: int, body: str = "Entry.") -> None:
    folder = memory / "_memory" / "journal"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{stem}.md").write_text(
        f"---\nid: 01J000000000000000000009{number:02d}\ntitle: {stem}\n---\n{body}\n",
        encoding="utf-8",
    )


def _vault(tmp_path: Path) -> Path:
    memory = tmp_path / "memory"
    bootstrap.initialize_vault(memory)
    return memory


async def _run(memory: Path, *, dry_run: bool, block: bool = False) -> MemoryCompactionReport:
    settings = Settings(
        vault_root=memory,
        read_paths=[memory],
        write_paths=[memory / "_memory"],
        block_secret_writes=block,
    )
    return await compact_vault_memory(
        memory, settings=settings, dry_run=dry_run, reference_date=_TODAY
    )


def _figures(report: MemoryCompactionReport) -> tuple[int, list[tuple[str, int]], list[str]]:
    """The total, the count of each month, and the notes left aside."""
    return (
        len(report.candidate_journals),
        [(digest.month_bucket, digest.source_note_count) for digest in report.digests_planned],
        [item.rel_path.rsplit("/", 1)[-1] for item in report.skipped_notes],
    )


async def test_a_note_left_aside_is_in_no_count_before_during_and_after(tmp_path: Path) -> None:
    memory = _vault(tmp_path)
    _journal(memory, "2026-01-10", 1)
    _journal(memory, "2026-01-12", 2)
    (memory / "_memory" / "journal" / "2026-01-20.md").write_bytes(_FLOW_NOTE)
    expected = (2, [("2026-01", 2)], ["2026-01-20.md"])

    preview = await _run(memory, dry_run=True)
    applied = await _run(memory, dry_run=False)

    assert _figures(preview) == expected
    assert _figures(applied) == expected
    assert applied.compacted_count == 2
    assert preview.left_aside_count == applied.left_aside_count == 1
    assert applied.skipped_notes[0].reason
    assert applied.digests_planned[0].source_rel_paths == [
        "_memory/journal/2026-01-10.md",
        "_memory/journal/2026-01-12.md",
    ]
    assert set(applied.to_dict()) == _JSON_KEYS

    # Only the note left aside remains: nothing to archive, and no month says one note.
    again = await _run(memory, dry_run=True)
    assert _figures(again) == (0, [], ["2026-01-20.md"])

    _journal(memory, "2026-01-25", 4)
    later = await _run(memory, dry_run=False)
    assert _figures(later) == (1, [("2026-01", 1)], ["2026-01-20.md"])
    assert later.compacted_count == 1


@pytest.mark.parametrize("cause", ["frontmatter", "secret", "encoding"])
async def test_a_preview_leaves_aside_the_month_an_apply_refuses(
    tmp_path: Path, cause: str
) -> None:
    memory = _vault(tmp_path)
    digest = memory / "_memory" / "archive" / "journal-2026-01.md"
    unwritable = {"frontmatter": _FLOW_DIGEST, "encoding": b"# Digest \xff\n"}.get(cause)
    if unwritable is None:
        _journal(memory, "2026-01-10", 1, _SECRET)
    else:
        digest.parent.mkdir(parents=True, exist_ok=True)
        digest.write_bytes(unwritable)
        _journal(memory, "2026-01-10", 1)
    _journal(memory, "2026-02-10", 2)
    block = cause == "secret"
    expected = (1, [("2026-02", 1)], ["journal-2026-01.md", "2026-01-10.md"])

    preview = await _run(memory, dry_run=True, block=block)
    untouched = digest.read_bytes() if digest.exists() else None
    applied = await _run(memory, dry_run=False, block=block)

    assert untouched == unwritable
    assert _figures(preview) == expected
    assert _figures(applied) == expected
    assert [item.reason for item in preview.skipped_notes] == [
        item.reason for item in applied.skipped_notes
    ]
    assert preview.left_aside_count == applied.left_aside_count == 1
    assert applied.compacted_count == 1


@pytest.mark.parametrize("apply", [False, True])
def test_the_command_counts_the_notes_left_aside_apart(tmp_path: Path, apply: bool) -> None:
    memory = _vault(tmp_path)
    digest = memory / "_memory" / "archive" / "journal-2026-01.md"
    digest.parent.mkdir(parents=True, exist_ok=True)
    digest.write_bytes(_FLOW_DIGEST)
    _journal(memory, "2026-01-10", 1)
    _journal(memory, "2026-01-11", 2)
    _journal(memory, "2026-02-10", 3)
    arguments = ["compact-memory", "--vault", str(memory), "--apply" if apply else "--dry-run"]

    result = CliRunner().invoke(app, arguments)
    shown = result.stdout

    if apply:
        assert result.exit_code == 3, result.output
        summary = t(
            "cli.compact_memory.incomplete_summary",
            compacted_count=1,
            digests_written=1,
            skipped_count=2,
        )
        assert summary in shown
    else:
        assert result.exit_code == 0, result.output
        assert t("cli.compact_memory.left_aside", skipped_count=2) in shown
        payload = json.loads(CliRunner().invoke(app, [*arguments, "--json"]).stdout)
        assert set(payload) == _JSON_KEYS
        assert len(payload["candidate_journals"]) == 1
