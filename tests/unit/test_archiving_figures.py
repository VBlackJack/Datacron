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
from typing import TYPE_CHECKING, Any, Final

import pytest
from typer.testing import CliRunner

from datacron import bootstrap, memory_compaction
from datacron.cli import app
from datacron.core.config import Settings
from datacron.core.durability import read_bytes_with_windows_retry
from datacron.i18n import t
from datacron.i18n import t as catalog_t
from datacron.memory_compaction import MemoryCompactionReport, compact_vault_memory

if TYPE_CHECKING:
    from collections.abc import Callable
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


@pytest.mark.parametrize("cause", ["frontmatter", "secret", "encoding", "yaml", "key"])
async def test_a_preview_leaves_aside_the_month_an_apply_refuses(
    tmp_path: Path, cause: str
) -> None:
    memory = _vault(tmp_path)
    digest = memory / "_memory" / "archive" / "journal-2026-01.md"
    unwritable = {
        "frontmatter": _FLOW_DIGEST,
        "encoding": b"# Digest \xff\n",
        "yaml": b"---\ntitle: a: b\n---\n# Digest\n",
        "key": b"---\n1: x\n---\n# Digest\n",
    }.get(cause)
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


def test_the_command_counts_no_note_when_only_a_digest_is_at_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = _vault(tmp_path)
    _journal(memory, "2026-01-10", 1)
    mark = memory_compaction._mark_source_note_compacted

    async def mark_then_lose(*args: Any) -> bool:
        done = await mark(*args)
        (memory / "_memory" / "archive" / "journal-2026-01.md").unlink()
        return done

    monkeypatch.setattr(memory_compaction, "_mark_source_note_compacted", mark_then_lose)

    result = CliRunner().invoke(app, ["compact-memory", "--vault", str(memory), "--apply"])

    assert result.exit_code == 3, result.output
    summary = t(
        "cli.compact_memory.digest_summary",
        compacted_count=1,
        digests_written=1,
        digest_count=1,
    )
    assert summary in result.stdout
    assert ": 0." not in result.stdout


_DIGEST_REL: Final[str] = "_memory/archive/journal-2026-01.md"


def _reason(key: str, locale: str = "en", **values: str) -> str:
    return catalog_t(f"cli.compact_memory.reason.{key}", locale=locale, **values)


def _reasons(report: MemoryCompactionReport) -> dict[str, str]:
    return {item.rel_path: item.reason for item in report.skipped_notes}


@pytest.mark.parametrize(
    ("digest", "key"),
    [(b"# Digest \xff\n", "not_utf8"), (b"---\ntitle: a: b\n---\n", "bad_frontmatter")],
)
async def test_a_waiting_note_is_not_given_the_error_of_the_digest(
    tmp_path: Path, digest: bytes, key: str
) -> None:
    memory = _vault(tmp_path)
    (memory / "_memory" / "archive").mkdir(parents=True, exist_ok=True)
    (memory / _DIGEST_REL).write_bytes(digest)
    _journal(memory, "2026-01-10", 1)

    for dry_run in (True, False):
        assert _reasons(await _run(memory, dry_run=dry_run)) == {
            _DIGEST_REL: _reason(key),
            "_memory/journal/2026-01-10.md": _reason("summary_waits", month="2026-01"),
        }


@pytest.mark.parametrize("header", [b"title: a: b", b"1: x"])
async def test_a_journal_note_with_an_unreadable_header_is_left_aside(
    tmp_path: Path, header: bytes
) -> None:
    memory = _vault(tmp_path)
    _journal(memory, "2026-01-10", 1)
    broken = memory / "_memory" / "journal" / "2026-01-20.md"
    broken.write_bytes(b"---\n" + header + b"\n---\nEntry.\n")
    before = broken.read_bytes()

    for dry_run in (True, False):
        report = await _run(memory, dry_run=dry_run)
        assert _figures(report) == (1, [("2026-01", 1)], ["2026-01-20.md"])
        assert report.skipped_notes[0].reason == _reason("bad_frontmatter")
    assert broken.read_bytes() == before


@pytest.mark.parametrize("error", [PermissionError, OSError])
async def test_a_digest_that_cannot_be_read_leaves_its_month_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[OSError]
) -> None:
    memory = _vault(tmp_path)
    (memory / "_memory" / "archive").mkdir(parents=True, exist_ok=True)
    (memory / _DIGEST_REL).write_bytes(b"# Digest\n")
    _journal(memory, "2026-01-10", 1)
    _journal(memory, "2026-02-10", 2)
    read = read_bytes_with_windows_retry

    def locked(path: Path) -> bytes:
        if path.name == "journal-2026-01.md":
            raise error("held")
        return read(path)

    monkeypatch.setattr(memory_compaction, "read_bytes_with_windows_retry", locked)

    for dry_run in (True, False):
        report = await _run(memory, dry_run=dry_run)
        assert _figures(report) == (
            1,
            [("2026-02", 1)],
            ["journal-2026-01.md", "2026-01-10.md"],
        )
        assert report.skipped_notes[0].reason == _reason("unreadable")


def _after_the_digest(monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]) -> None:
    """Run ``action`` between the writing of a digest and the marking of its notes."""
    write = memory_compaction._write_monthly_digest

    async def then(*args: Any) -> str:
        written = await write(*args)
        action()
        return written

    monkeypatch.setattr(memory_compaction, "_write_monthly_digest", then)


@pytest.mark.parametrize("only_note", [False, True])
async def test_a_note_that_disappears_during_the_run_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, only_note: bool
) -> None:
    memory = _vault(tmp_path)
    _journal(memory, "2026-01-10", 1)
    if not only_note:
        _journal(memory, "2026-01-12", 2)
    gone = memory / "_memory" / "journal" / "2026-01-10.md"
    _after_the_digest(monkeypatch, gone.unlink)

    report = await _run(memory, dry_run=False)

    left = 0 if only_note else 1
    assert _figures(report) == (left, [("2026-01", left)], ["2026-01-10.md"])
    assert report.compacted_count == left
    assert report.left_aside_count == 1
    assert report.skipped_notes[0].reason == _reason("note_vanished", month="2026-01")


async def test_a_note_that_changes_during_the_run_says_its_text_is_in_the_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = _vault(tmp_path)
    _journal(memory, "2026-01-10", 1)
    _journal(memory, "2026-01-20", 3)
    changed = memory / "_memory" / "journal" / "2026-01-20.md"
    _after_the_digest(monkeypatch, lambda: changed.write_bytes(b"---\ntitle: a: b\n---\n"))

    report = await _run(memory, dry_run=False)

    assert _figures(report) == (1, [("2026-01", 1)], ["2026-01-20.md"])
    assert report.skipped_notes[0].reason == _reason(
        "note_changed", cause=_reason("bad_frontmatter"), month="2026-01"
    )


async def test_a_copied_note_left_aside_is_not_counted_through_its_original(
    tmp_path: Path,
) -> None:
    memory = _vault(tmp_path)
    _journal(memory, "2026-01-10", 3)
    (memory / "_memory" / "journal" / "2026-01-20.md").write_bytes(_FLOW_NOTE)

    for dry_run in (True, False):
        report = await _run(memory, dry_run=dry_run)
        assert _figures(report) == (1, [("2026-01", 1)], ["2026-01-20.md"])


async def test_an_old_journal_note_that_cannot_be_read_is_left_aside(tmp_path: Path) -> None:
    memory = _vault(tmp_path)
    _journal(memory, "2026-01-10", 1)
    folder = memory / "_memory" / "journal"
    (folder / "2026-01-20.md").write_bytes("Entr\u00e9e.\n".encode("latin-1"))
    # Dated after the cutoff: not due, so nothing is said about it.
    (folder / "2026-05-30.md").write_bytes("Entr\u00e9e.\n".encode("latin-1"))

    for dry_run in (True, False):
        report = await _run(memory, dry_run=dry_run)
        assert _figures(report) == (1, [("2026-01", 1)], ["2026-01-20.md"])
        assert report.skipped_notes[0].reason == _reason("note_unreadable")

    alone = await _run(memory, dry_run=False)
    assert _figures(alone) == (0, [], ["2026-01-20.md"])
    assert alone.left_aside_count == 1


@pytest.mark.parametrize(("flags", "locale"), [([], "fr"), (["--json"], "en")])
def test_the_command_gives_the_reasons_in_the_language_of_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str], locale: str
) -> None:
    memory = _vault(tmp_path)
    (memory / "_memory" / "journal").mkdir(parents=True, exist_ok=True)
    (memory / "_memory" / "journal" / "2026-01-20.md").write_bytes(b"\xff\n")
    monkeypatch.setenv("DATACRON_LANG", "fr")

    result = CliRunner().invoke(app, ["compact-memory", "--vault", str(memory), *flags])

    assert result.exit_code == 0, result.output
    shown = json.loads(result.stdout)["skipped_notes"][0]["reason"] if flags else result.stdout
    assert _reason("note_unreadable", locale) in shown


def test_the_command_reports_a_system_error_instead_of_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = _vault(tmp_path)

    async def fail(*args: object, **kwargs: object) -> MemoryCompactionReport:
        raise OSError("the file is not available")

    monkeypatch.setattr(memory_compaction, "compact_vault_memory", fail)

    result = CliRunner().invoke(app, ["compact-memory", "--vault", str(memory)])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "the file is not available" in result.output


def test_the_command_counts_every_digest_at_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = _vault(tmp_path)
    _journal(memory, "2026-01-10", 1)
    _journal(memory, "2026-02-10", 2)
    mark = memory_compaction._mark_source_note_compacted

    async def mark_then_lose(*args: Any) -> bool:
        done = await mark(*args)
        for digest in (memory / "_memory" / "archive").glob("journal-*.md"):
            digest.unlink()
        return done

    monkeypatch.setattr(memory_compaction, "_mark_source_note_compacted", mark_then_lose)

    result = CliRunner().invoke(app, ["compact-memory", "--vault", str(memory), "--apply"])

    assert result.exit_code == 3, result.output
    summary = t(
        "cli.compact_memory.digest_summary",
        compacted_count=2,
        digests_written=2,
        digest_count=2,
    )
    assert summary in result.stdout
    assert "with the reason: 2." in result.stdout
