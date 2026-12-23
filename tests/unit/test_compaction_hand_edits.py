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
"""Text written by hand survives the archiving, and is never archived unread."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any, Final

import pytest

from datacron import memory_compaction
from datacron.core.config import Settings
from datacron.core.durability import read_bytes_with_windows_retry
from datacron.core.operation_log import OperationContext
from datacron.core.vault_writer import FilesystemVaultWriter
from datacron.i18n import t
from datacron.memory_compaction import MemoryCompactionReport, compact_vault_memory

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_TODAY: Final[date] = date(2026, 6, 1)
_NOTE_REL: Final[str] = "_memory/journal/2026-01-10.md"
_DIGEST_REL: Final[str] = "_memory/archive/journal-2026-01.md"
_BOM: Final[bytes] = b"\xef\xbb\xbf"
_SHAPES: Final[tuple[str, ...]] = ("lf", "crlf", "bom")


class _Vaults:
    """One vault, or a documentation vault with its memory vault."""

    def __init__(self, tmp_path: Path, *, dual: bool = False) -> None:
        self.docs = tmp_path / "docs"
        self.memory = tmp_path / "memory" if dual else self.docs
        self.docs.mkdir()
        (self.memory / "_memory").mkdir(parents=True)
        self.settings = Settings(
            vault_root=self.docs,
            memory_root=self.memory if dual else None,
            read_paths=[self.docs, self.memory],
            write_paths=[self.memory / "_memory"],
        )

    def path(self, rel_path: str) -> Path:
        return self.memory / rel_path

    async def write(self, rel_path: str, number: int, body: str = "Entry.") -> Path:
        """Write a journal note through the writer, which records what it wrote."""
        writer = FilesystemVaultWriter(self.docs, self.settings)
        note_id = f"01J000000000000000000009{number:02d}"
        await writer.write_note_atomic(
            rel_path,
            f"---\nid: {note_id}\ntitle: entry\n---\n{body}\n",
            overwrite=False,
            note_id=note_id,
            operation=OperationContext("create", "test", "test", {}),
        )
        return self.path(rel_path)

    async def run(self, *, dry_run: bool = False) -> MemoryCompactionReport:
        return await compact_vault_memory(
            self.docs, settings=self.settings, dry_run=dry_run, reference_date=_TODAY
        )


def _edit_by_hand(path: Path, shape: str, added: str) -> bytes:
    """Save ``path`` as an editor would, with one more line, and return its bytes."""
    data = path.read_bytes() + added.encode("utf-8") + b"\n"
    if shape == "crlf":
        data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if shape == "bom":
        data = _BOM + data
    path.write_bytes(data)
    return data


def _body(data: bytes) -> bytes:
    """What follows the closing delimiter of the frontmatter."""
    return data.removeprefix(_BOM).split(b"---", 2)[2]


def _figures(report: MemoryCompactionReport) -> tuple[int, list[tuple[str, int]], list[str]]:
    return (
        len(report.candidate_journals),
        [(digest.month_bucket, digest.source_note_count) for digest in report.digests_planned],
        [item.rel_path for item in report.skipped_notes],
    )


def _reason(key: str, **values: str) -> str:
    return t(f"cli.compact_memory.reason.{key}", locale="en", **values)


def _reasons(report: MemoryCompactionReport) -> dict[str, str]:
    return {item.rel_path: item.reason for item in report.skipped_notes}


def _before_call(monkeypatch: pytest.MonkeyPatch, name: str, action: Callable[[], object]) -> None:
    """Run ``action`` just before the engine calls its function ``name``."""
    wrapped = getattr(memory_compaction, name)

    async def first(*args: Any) -> Any:
        action()
        return await wrapped(*args)

    monkeypatch.setattr(memory_compaction, name, first)


@pytest.mark.parametrize("dual", [False, True])
@pytest.mark.parametrize("shape", _SHAPES)
async def test_a_note_edited_by_hand_is_archived_and_keeps_its_bytes(
    tmp_path: Path, shape: str, dual: bool
) -> None:
    vaults = _Vaults(tmp_path, dual=dual)
    note = await vaults.write(_NOTE_REL, 1)
    edited = _edit_by_hand(note, shape, "Written by hand.  ")
    await vaults.write("_memory/journal/2026-02-10.md", 2)

    preview = await vaults.run(dry_run=True)
    assert note.read_bytes() == edited
    applied = await vaults.run()

    expected: tuple[int, list[tuple[str, int]], list[str]] = (
        2,
        [("2026-01", 1), ("2026-02", 1)],
        [],
    )
    assert _figures(preview) == expected
    assert _figures(applied) == expected
    marked = note.read_bytes()
    assert b"compacted_into: " + _DIGEST_REL.encode() in marked
    assert _body(marked) == _body(edited)
    assert marked.startswith(_BOM) == edited.startswith(_BOM)
    assert b"Written by hand." in vaults.path(_DIGEST_REL).read_bytes()


@pytest.mark.parametrize("dual", [False, True])
@pytest.mark.parametrize("shape", _SHAPES)
async def test_a_digest_edited_by_hand_is_completed_and_keeps_its_text(
    tmp_path: Path, shape: str, dual: bool
) -> None:
    vaults = _Vaults(tmp_path, dual=dual)
    await vaults.write(_NOTE_REL, 1)
    await vaults.run()
    digest = vaults.path(_DIGEST_REL)
    edited = _edit_by_hand(digest, shape, "My remark on the month.")
    await vaults.write("_memory/journal/2026-01-20.md", 2, "Second entry.")

    preview = await vaults.run(dry_run=True)
    assert digest.read_bytes() == edited
    applied = await vaults.run()

    assert _figures(preview) == (1, [("2026-01", 1)], [])
    assert _figures(applied) == (1, [("2026-01", 1)], [])
    completed = digest.read_bytes()
    assert _body(completed).startswith(_body(edited))
    assert b"Second entry." in completed


async def test_a_note_edited_during_the_run_is_not_marked_and_is_added_by_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1)
    await vaults.write("_memory/journal/2026-01-20.md", 2)
    edits: list[bytes] = []

    def edit_once() -> None:
        if not edits:
            edits.append(_edit_by_hand(note, "crlf", "Added during the run."))

    with monkeypatch.context() as patch:
        _before_call(patch, "_mark_source_note_compacted", edit_once)
        report = await vaults.run()

    assert _figures(report) == (1, [("2026-01", 1)], [_NOTE_REL])
    assert _reasons(report) == {_NOTE_REL: _reason("note_edited", month="2026-01")}
    assert note.read_bytes() == edits[0]

    later = await vaults.run()

    assert _figures(later) == (1, [("2026-01", 1)], [])
    digest = vaults.path(_DIGEST_REL).read_bytes()
    assert b"Added during the run." in digest
    assert _body(note.read_bytes()) == _body(edits[0])


async def test_a_note_deleted_after_the_presence_check_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1)
    mutate = FilesystemVaultWriter.mutate_note_atomic

    async def gone(self: FilesystemVaultWriter, rel_path: str, *args: Any, **kwargs: Any) -> str:
        note.unlink()
        return await mutate(self, rel_path, *args, **kwargs)

    monkeypatch.setattr(FilesystemVaultWriter, "mutate_note_atomic", gone)

    report = await vaults.run()

    assert _reasons(report) == {_NOTE_REL: _reason("note_vanished", month="2026-01")}
    assert not note.exists()


@pytest.mark.parametrize("change", ["edited", "removed", "created"])
async def test_a_digest_changed_during_the_run_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    vaults = _Vaults(tmp_path)
    digest = vaults.path(_DIGEST_REL)
    if change != "created":
        await vaults.write("_memory/journal/2026-01-05.md", 3, "Earlier entry.")
        await vaults.run()
    note = await vaults.write(_NOTE_REL, 1)
    before = note.read_bytes()
    other = b"# Written meanwhile\r\n"

    def act() -> None:
        if change == "removed":
            digest.unlink()
            return
        digest.parent.mkdir(parents=True, exist_ok=True)
        digest.write_bytes(other)

    _before_call(monkeypatch, "_write_monthly_digest", act)

    report = await vaults.run()

    assert _figures(report) == (0, [], [_DIGEST_REL, _NOTE_REL])
    assert _reasons(report)[_DIGEST_REL] == _reason("summary_changed", month="2026-01")
    assert note.read_bytes() == before
    if change == "removed":
        assert not digest.exists()
    else:
        assert digest.read_bytes() == other


@pytest.mark.parametrize("edited", [False, True])
async def test_a_run_interrupted_before_the_marking_loses_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1, "First text.")

    def stop() -> None:
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        _before_call(patch, "_mark_source_note_compacted", stop)
        with pytest.raises(RuntimeError, match="interrupted"):
            await vaults.run()
    assert b"compacted_into" not in note.read_bytes()
    if edited:
        _edit_by_hand(note, "crlf", "Added after the interruption.")

    report = await vaults.run()

    assert _figures(report) == (1, [("2026-01", 1)], [])
    assert b"compacted_into" in note.read_bytes()
    digest = vaults.path(_DIGEST_REL).read_bytes()
    assert (b"Added after the interruption." in digest) is edited
    # An unchanged note is not written twice.
    assert digest.count(b"First text.") == (2 if edited else 1)
    # An older text stays, and the newer one says that it replaces it.
    assert (b"it replaces the earlier section" in digest) is edited


async def test_a_copy_made_after_its_original_was_archived_is_not_marked_unread(
    tmp_path: Path,
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1, "Original text.")
    original = note.read_bytes()
    await vaults.run()
    copy = note.with_name("2026-01-10 copy.md")
    copy.write_bytes(original.replace(b"Original text.", b"Text of the copy."))

    report = await vaults.run()

    assert _figures(report) == (1, [("2026-01", 1)], [])
    assert b"compacted_into" in copy.read_bytes()
    digest = vaults.path(_DIGEST_REL).read_bytes()
    assert b"Original text." in digest
    assert b"Text of the copy." in digest


async def _interrupted(vaults: _Vaults, monkeypatch: pytest.MonkeyPatch) -> None:
    """Archive up to the digest, then stop before the first note is marked."""

    def stop() -> None:
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        _before_call(patch, "_mark_source_note_compacted", stop)
        with pytest.raises(RuntimeError, match="interrupted"):
            await vaults.run()


def _lose_digest(digest: Path, change: str) -> None:
    if change == "deleted":
        digest.unlink()
    else:
        digest.write_bytes(b"My text of January\r\n")


@pytest.mark.parametrize("dual", [False, True])
@pytest.mark.parametrize("change", ["overwritten", "deleted"])
@pytest.mark.parametrize("marks_before", [0, 1])
async def test_a_digest_lost_after_its_write_stops_the_marking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dual: bool,
    change: str,
    marks_before: int,
) -> None:
    vaults = _Vaults(tmp_path, dual=dual)
    first = await vaults.write(_NOTE_REL, 1, "First entry.")
    second = await vaults.write("_memory/journal/2026-01-20.md", 2, "Second entry.")
    untouched = second.read_bytes()
    digest = vaults.path(_DIGEST_REL)
    calls: list[int] = []

    def act() -> None:
        if len(calls) == marks_before:
            _lose_digest(digest, change)
        calls.append(1)

    with monkeypatch.context() as patch:
        _before_call(patch, "_mark_source_note_compacted", act)
        report = await vaults.run()

    lost = _reason("summary_lost_text", month="2026-01")
    assert _reasons(report)["_memory/journal/2026-01-20.md"] == lost
    assert second.read_bytes() == untouched
    assert report.compacted_count == marks_before
    if marks_before:
        # The note marked before the loss is named with the digest that lost it.
        assert _reasons(report)[_DIGEST_REL] == _reason("summary_lost_after", notes=_NOTE_REL)
    else:
        assert _reasons(report)[_NOTE_REL] == lost
        assert b"compacted_into" not in first.read_bytes()

    await vaults.run()

    assert b"compacted_into" in second.read_bytes()
    assert b"Second entry." in digest.read_bytes()


@pytest.mark.parametrize("change", ["overwritten", "deleted"])
async def test_a_digest_lost_after_the_last_mark_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    vaults = _Vaults(tmp_path)
    await vaults.write(_NOTE_REL, 1)
    mark = memory_compaction._mark_source_note_compacted

    async def mark_then_lose(*args: Any) -> bool:
        done = await mark(*args)
        _lose_digest(vaults.path(_DIGEST_REL), change)
        return done

    monkeypatch.setattr(memory_compaction, "_mark_source_note_compacted", mark_then_lose)

    report = await vaults.run()

    assert _reasons(report) == {_DIGEST_REL: _reason("summary_lost_after", notes=_NOTE_REL)}
    assert report.compacted_count == 1


def _hold_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    """From now on, another program holds the digest and no read of it succeeds."""
    read = read_bytes_with_windows_retry

    def held(path: Path) -> bytes:
        if path.name == _DIGEST_REL.rsplit("/", 1)[-1]:
            raise PermissionError(13, "held by another program", str(path))
        return read(path)

    monkeypatch.setattr(memory_compaction, "read_bytes_with_windows_retry", held)


async def test_a_digest_that_cannot_be_read_back_is_not_said_to_have_lost_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1)
    untouched = note.read_bytes()

    with monkeypatch.context() as patch:
        _before_call(patch, "_mark_source_note_compacted", lambda: _hold_digest(patch))
        report = await vaults.run()

    assert _reasons(report) == {
        _NOTE_REL: _reason("summary_unread", month="2026-01", cause=_reason("unreadable"))
    }
    assert note.read_bytes() == untouched
    assert report.compacted_count == 0


async def test_a_digest_that_cannot_be_read_after_the_last_mark_is_said_to_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vaults = _Vaults(tmp_path)
    await vaults.write(_NOTE_REL, 1)
    mark = memory_compaction._mark_source_note_compacted

    async def mark_then_hold(*args: Any) -> bool:
        done = await mark(*args)
        _hold_digest(monkeypatch)
        return done

    monkeypatch.setattr(memory_compaction, "_mark_source_note_compacted", mark_then_hold)

    report = await vaults.run()

    assert _reasons(report) == {
        _DIGEST_REL: _reason("summary_unread_after", notes=_NOTE_REL, cause=_reason("unreadable"))
    }
    assert report.compacted_count == 1


def _break_digest(digest: Path, fault: str) -> None:
    """Make the digest unreadable while its text stays in it."""
    text = digest.read_bytes().decode("utf-8")
    if fault == "header":
        digest.write_bytes(text.replace("title: ", "title: Journal: ", 1).encode("utf-8"))
    else:
        digest.write_bytes(text.encode("utf-16"))


_BROKEN: Final[dict[str, str]] = {"header": "bad_frontmatter", "encoding": "not_utf8"}


@pytest.mark.parametrize("fault", sorted(_BROKEN))
async def test_a_digest_broken_during_the_run_is_not_said_to_have_lost_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1)
    untouched = note.read_bytes()

    with monkeypatch.context() as patch:
        _before_call(
            patch,
            "_mark_source_note_compacted",
            lambda: _break_digest(vaults.path(_DIGEST_REL), fault),
        )
        report = await vaults.run()

    unread = _reason("summary_unread", month="2026-01", cause=_reason(_BROKEN[fault]))
    assert _reasons(report) == {_NOTE_REL: unread}
    assert note.read_bytes() == untouched
    assert report.compacted_count == 0


@pytest.mark.parametrize("fault", sorted(_BROKEN))
async def test_a_digest_broken_after_the_last_mark_is_said_to_be_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    vaults = _Vaults(tmp_path)
    await vaults.write(_NOTE_REL, 1)
    mark = memory_compaction._mark_source_note_compacted

    async def mark_then_break(*args: Any) -> bool:
        done = await mark(*args)
        _break_digest(vaults.path(_DIGEST_REL), fault)
        return done

    monkeypatch.setattr(memory_compaction, "_mark_source_note_compacted", mark_then_break)

    report = await vaults.run()

    unread = _reason("summary_unread_after", notes=_NOTE_REL, cause=_reason(_BROKEN[fault]))
    assert _reasons(report) == {_DIGEST_REL: unread}
    assert report.compacted_count == 1


@pytest.mark.parametrize("shape", _SHAPES)
async def test_a_digest_keeps_its_title_its_properties_and_its_indentation(
    tmp_path: Path, shape: str
) -> None:
    vaults = _Vaults(tmp_path)
    await vaults.write(_NOTE_REL, 1)
    await vaults.run()
    digest = vaults.path(_DIGEST_REL)
    head, body = digest.read_bytes().split(b"\n---\n", 1)
    lines = [
        b"title: January, the trip to Lyon" if line.startswith(b"title:") else line
        for line in head.split(b"\n")
    ]
    data = b"\n".join([*lines, b"mood: good  # by hand"])
    data += b"\n---\n    code by hand\n" + body + b"last line  "
    if shape == "crlf":
        data = data.replace(b"\n", b"\r\n")
    if shape == "bom":
        data = _BOM + data
    digest.write_bytes(data)
    await vaults.write("_memory/journal/2026-01-20.md", 2, "Second entry.")

    await vaults.run()

    completed = digest.read_bytes()
    assert b"title: January, the trip to Lyon" in completed
    assert b"mood: good  # by hand" in completed
    assert _body(completed).startswith(_body(data))
    assert b"Second entry." in completed


@pytest.mark.parametrize(
    ("body", "kept"),
    [
        ("# Call Paul back before Friday", "### Call Paul back before Friday"),
        ("# Monday ##\n\nText.", "### Monday\n\nText."),
        ("    code by hand\nand text", "    code by hand\nand text"),
        ("# 2026-01-10\n\nText.", "(id: `01J00000000000000000000901`)\n\nText."),
    ],
)
async def test_the_digest_holds_the_first_heading_and_the_indentation(
    tmp_path: Path, body: str, kept: str
) -> None:
    vaults = _Vaults(tmp_path)
    await vaults.write(_NOTE_REL, 1, body)

    report = await vaults.run()

    assert report.compacted_count == 1
    assert kept in vaults.path(_DIGEST_REL).read_text(encoding="utf-8")


async def test_a_heading_edited_after_a_stopped_run_reaches_the_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1, "# Monday")
    await _interrupted(vaults, monkeypatch)
    note.write_bytes(note.read_bytes().replace(b"# Monday", b"# Meeting moved, room 4"))

    await vaults.run()

    digest = vaults.path(_DIGEST_REL).read_text(encoding="utf-8")
    assert "### Meeting moved, room 4" in digest
    assert digest.count("it replaces the earlier section") == 1
    assert digest.index("### Monday") < digest.index("### Meeting moved")


async def test_a_digest_that_cannot_be_created_gives_the_system_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vaults = _Vaults(tmp_path)
    await vaults.write(_NOTE_REL, 1)

    async def refuse(*args: Any) -> str:
        raise FileExistsError("cannot make the folder")

    monkeypatch.setattr(memory_compaction, "_write_monthly_digest", refuse)

    report = await vaults.run()

    assert _reasons(report)[_DIGEST_REL] == "cannot make the folder"


async def test_an_archive_folder_that_is_a_file_is_named_by_preview_and_run(
    tmp_path: Path,
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1)
    before = note.read_bytes()
    vaults.path("_memory/archive").write_text("a file\n", encoding="utf-8")

    for dry_run in (True, False):
        report = await vaults.run(dry_run=dry_run)
        assert _reasons(report)[_DIGEST_REL] == _reason("archive_not_folder")
        assert report.compacted_count == 0
    assert note.read_bytes() == before


async def test_a_note_marked_by_another_run_is_said_to_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vaults = _Vaults(tmp_path)
    note = await vaults.write(_NOTE_REL, 1)

    def other_run() -> None:
        marked = memory_compaction._render_compacted_source(
            note.read_bytes().decode("utf-8"), "unused", _DIGEST_REL, "2026-06-01T00:00:00+00:00"
        )
        note.write_bytes(marked.encode("utf-8"))

    _before_call(monkeypatch, "_mark_source_note_compacted", other_run)

    report = await vaults.run()

    assert _reasons(report) == {_NOTE_REL: _reason("note_marked_elsewhere")}


@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
async def test_marking_adds_lines_to_the_header_and_nothing_else(
    tmp_path: Path, eol: bytes
) -> None:
    vaults = _Vaults(tmp_path)
    note = vaults.path(_NOTE_REL)
    note.parent.mkdir(parents=True)
    written = [
        b"---",
        b"id: 01J000000000000000000009001",
        b"tags:",
        b"  - trip  # booked by Anna",
        b"  # ask Paul",
        b"  - 2026",
        b"---",
        b"No final newline.",
    ]
    note.write_bytes(eol.join(written))

    report = await vaults.run()

    assert report.compacted_count == 1
    marked = note.read_bytes()
    assert not marked.endswith(b"\n")
    lines = marked.split(eol)
    remaining = iter(lines)
    # Every written line is still there, in its order.
    assert all(line in remaining for line in written)
    assert b"  - archive/compacted" in lines


@pytest.mark.parametrize(
    ("locale", "start", "end"),
    [
        (
            "en",
            "this note was not marked, because the digest of 2026-01 could not be read again. "
            "About the digest: ",
            ". Correct it if needed, then run the archiving again",
        ),
        (
            "fr",
            "cette note n'a pas été marquée, car le digest de 2026-01 n'a pas pu être relu. "
            "Au sujet du digest : ",
            ". Corrigez-le si nécessaire, puis relancez l'archivage",
        ),
    ],
)
def test_an_unread_digest_is_named_apart_from_the_note(locale: str, start: str, end: str) -> None:
    cause = t("cli.compact_memory.reason.unreadable", locale=locale)

    said = t(
        "cli.compact_memory.reason.summary_unread", locale=locale, month="2026-01", cause=cause
    )

    assert said == f"{start}{cause}{end}"
