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
"""Smart memory compaction and monthly journal digest consolidation engine."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from ulid import ULID

from datacron.core.config import (
    MEMORY_SUBFOLDER_NAME,
    Settings,
    VaultConfig,
    enforce_system_policy,
    get_settings,
    load_vault_config,
)
from datacron.core.durability import (
    ReadOnlyModeError,
    ReadOnlyVaultError,
    read_bytes_with_windows_retry,
)
from datacron.core.frontmatter import (
    FrontmatterError,
    coerce_string_list,
    parse_preserving_bom_and_body_eols,
    serialize,
)
from datacron.core.frontmatter_edit import (
    FrontmatterEditRefusedError,
    serialize_preserving_frontmatter,
)
from datacron.core.hashing import sha256_bytes
from datacron.core.operation_log import OperationContext
from datacron.core.paths import (
    effective_memory_root,
    resolve_vault_rel_target,
    sidecar_index_db,
    sidecar_vault_config,
)
from datacron.core.scope import assert_path_chain_without_links
from datacron.core.security import SecretRedactor
from datacron.core.vault import build_configured_reader, collect_unreadable_notes
from datacron.core.vault_writer import (
    FilesystemVaultWriter,
    SecretWriteBlockedError,
    WriteConflictError,
    secret_write_refusal,
)
from datacron.i18n import DEFAULT_LOCALE, t
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.reconcile import reconcile

if TYPE_CHECKING:
    from pathlib import Path

    from datacron.core.models import Note

__all__ = [
    "DEFAULT_COMPACTION_DAYS",
    "CompactionCandidate",
    "CompactionIndexError",
    "MemoryCompactionReport",
    "MonthlyDigestSummary",
    "ReadOnlyModeError",
    "ReadOnlyVaultError",
    "SkippedCompactionNote",
    "compact_vault_memory",
]

DEFAULT_COMPACTION_DAYS: Final[int] = 30
_JOURNAL_REL_PREFIX: Final[str] = f"{MEMORY_SUBFOLDER_NAME}/journal/"
_ARCHIVE_REL_DIR: Final[str] = f"{MEMORY_SUBFOLDER_NAME}/archive"
_COMPACTED_TAG: Final[str] = "archive/compacted"
_MEMORY_ARCHIVE_TAG: Final[str] = "memory/archive"
_SUPERSEDED_TAG: Final[str] = "archive/superseded"
# Compacted notes and digests also carry ``archived: true``. The index honours
# that key under any archive tag list, so a vault that declares its own list
# without the compaction tags still demotes them.
_ARCHIVED_KEY: Final[str] = "archived"
_DIGEST_TAGS: Final[tuple[str, ...]] = (
    "type/archive",
    "archive/journal-digest",
    _MEMORY_ARCHIVE_TAG,
)
_DATE_STEM_RE: Final[re.Pattern[str]] = re.compile(r"^(?P<ymd>\d{4}-\d{2}-\d{2})\b")
_TOP_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^ {0,3}#(?:[ \t]+(?P<text>.*))?$")
_CLOSING_HASHES_RE: Final[re.Pattern[str]] = re.compile(r"(?:^|[ \t]+)#+$")
# The level a note's first heading takes in the digest, under its entry heading.
_KEPT_HEADING_PREFIX: Final[str] = "### "
# Line breaks between the text already in a digest and a section added to it.
_SECTION_GAP: Final[int] = 2


@dataclass(frozen=True, slots=True)
class CompactionCandidate:
    """One historical journal note eligible for monthly digest consolidation."""

    note_id: str
    rel_path: str
    title: str
    entry_date: str
    month_bucket: str
    digest_rel_path: str
    byte_size: int


@dataclass(frozen=True, slots=True)
class MonthlyDigestSummary:
    """Summary of one monthly journal digest planned or written."""

    month_bucket: str
    digest_rel_path: str
    source_note_count: int
    source_rel_paths: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SkippedCompactionNote:
    """One candidate journal left uncompacted, with the reason it was skipped."""

    rel_path: str
    reason: str


@dataclass(frozen=True, slots=True)
class MemoryCompactionReport:
    """Outcome of a dry-run or applied memory compaction pass.

    ``skipped_notes`` lists what a preview would leave aside and what an apply did:

    - journal notes that cannot be read, or whose frontmatter cannot be read or
      edited without rewriting keys compaction does not set;
    - the months whose digest is refused (it cannot be read, it is not UTF-8, its
      frontmatter cannot be read or edited, or the secret guard blocks it), each
      with its notes;
    - on apply only, a note that changed or disappeared during the run, or whose
      text the digest no longer holds, or cannot be read to show, when it is to be
      marked, and a month whose digest changed before it was written, or changed
      or could not be read after its notes were marked.

    The first two are left untouched and kept out of the digest.

    ``candidate_journals`` and ``digests_planned`` count only what a preview would
    archive, or what an apply did archive: nothing left aside is in them, with one
    exception. A digest that lost its text or could not be read after its notes
    were marked is in ``skipped_notes`` and, the run having written it, in
    ``digests_planned``. On apply ``digests_planned`` holds only the digests that
    were written.
    """

    dry_run: bool
    older_than_days: int
    cutoff_date: str
    compacted_count: int
    digests_written: int
    candidate_journals: list[CompactionCandidate] = field(default_factory=list)
    digests_planned: list[MonthlyDigestSummary] = field(default_factory=list)
    superseded_notes: list[str] = field(default_factory=list)
    skipped_notes: list[SkippedCompactionNote] = field(default_factory=list)

    @property
    def left_aside_count(self) -> int:
        """Count the journal notes left aside; a refused digest is not a note."""
        return sum(
            1 for item in self.skipped_notes if not item.rel_path.startswith(f"{_ARCHIVE_REL_DIR}/")
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize the compaction report to a JSON-compatible dictionary."""
        return asdict(self)


def _stem_date(rel_path: str) -> date | None:
    stem = rel_path.rsplit("/", 1)[-1].removesuffix(".md")
    match = _DATE_STEM_RE.match(stem)
    if match is not None:
        try:
            return date.fromisoformat(match.group("ymd"))
        except ValueError:
            pass
    return None


def _extract_journal_date(note: Note) -> date | None:
    return _stem_date(note.rel_path) or note.updated.astimezone(UTC).date()


def _reason(key: str, locale: str, **values: str) -> str:
    return t(f"cli.compact_memory.reason.{key}", locale=locale, **values)


def _cause(exc: Exception, locale: str) -> str:
    """Say why one file cannot be used, about that file."""
    if isinstance(exc, UnicodeDecodeError):
        return _reason("not_utf8", locale)
    if isinstance(exc, FrontmatterError):
        return _reason("bad_frontmatter", locale)
    if isinstance(exc, OSError):
        return _reason("unreadable", locale)
    return str(exc)


def _unreadable_journals(
    rel_paths: list[str], cutoff: date, locale: str
) -> list[SkippedCompactionNote]:
    """Name the journal notes the listing could not read and that may be due.

    A file name dated after the cutoff says the note is not due, so a recent note
    another program holds for a moment is not reported.
    """
    skipped: list[SkippedCompactionNote] = []
    for rel_path in sorted(path.replace("\\", "/") for path in rel_paths):
        if not rel_path.casefold().startswith(_JOURNAL_REL_PREFIX.casefold()):
            continue
        entry_date = _stem_date(rel_path)
        if entry_date is None or entry_date < cutoff:
            skipped.append(SkippedCompactionNote(rel_path, _reason("note_unreadable", locale)))
    return skipped


def _is_already_archived(note: Note) -> bool:
    folded_tags = {tag.casefold() for tag in note.tags}
    return (
        _COMPACTED_TAG in folded_tags
        or _SUPERSEDED_TAG in folded_tags
        or "compacted_into" in note.frontmatter
    )


def _collect_superseded_paths(notes: list[Note]) -> list[str]:
    notes_by_id = {note.id: note for note in notes}
    superseded_ids: set[str] = set()
    for note in notes:
        raw_sup = note.frontmatter.get("supersedes")
        if isinstance(raw_sup, list):
            for item in raw_sup:
                if isinstance(item, str) and item in notes_by_id:
                    superseded_ids.add(item)
        elif isinstance(raw_sup, str) and raw_sup in notes_by_id:
            superseded_ids.add(raw_sup)
        if note.frontmatter.get("superseded_by"):
            superseded_ids.add(note.id)
    return sorted(notes_by_id[nid].rel_path for nid in superseded_ids if nid in notes_by_id)


def _find_candidates(
    notes: list[Note],
    cutoff: date,
) -> tuple[list[CompactionCandidate], dict[str, list[Note]]]:
    candidates: list[CompactionCandidate] = []
    grouped_notes: dict[str, list[Note]] = defaultdict(list)
    for note in notes:
        normalized = note.rel_path.replace("\\", "/")
        if not normalized.casefold().startswith(_JOURNAL_REL_PREFIX.casefold()):
            continue
        if _is_already_archived(note):
            continue
        entry_date = _extract_journal_date(note)
        if entry_date is None or entry_date >= cutoff:
            continue
        month_bucket = entry_date.strftime("%Y-%m")
        digest_rel_path = f"{_ARCHIVE_REL_DIR}/journal-{month_bucket}.md"
        candidates.append(
            CompactionCandidate(
                note_id=note.id,
                rel_path=normalized,
                title=note.title,
                entry_date=entry_date.isoformat(),
                month_bucket=month_bucket,
                digest_rel_path=digest_rel_path,
                byte_size=len(note.content.encode("utf-8")),
            )
        )
        grouped_notes[month_bucket].append(note)
    candidates.sort(key=lambda item: (item.entry_date, item.rel_path))
    return candidates, grouped_notes


def _without_leading_blank_lines(lines: list[str]) -> list[str]:
    first = next((index for index, line in enumerate(lines) if line.strip()), len(lines))
    return lines[first:]


def _section_body(body: str, entry_date: str) -> str:
    """Return the text of a note as its digest section holds it.

    The indentation of the first line is kept. A first ``# `` heading moves one
    level under the entry heading, and is left out only when it is the entry date.
    """
    lines = _without_leading_blank_lines(_unix_eols(body).rstrip().split("\n"))
    match = _TOP_HEADING_RE.match(lines[0]) if lines else None
    if match is not None:
        text = _CLOSING_HASHES_RE.sub("", (match.group("text") or "").strip())
        kept = [f"{_KEPT_HEADING_PREFIX}{text}"] if text and text != entry_date else []
        lines = _without_leading_blank_lines(kept + lines[1:])
    return "\n".join(lines)


def _note_section(note: Note) -> tuple[str, str]:
    """Return the head of the digest section of ``note``, and the whole section."""
    entry_date_obj = _extract_journal_date(note)
    entry_date = entry_date_obj.isoformat() if entry_date_obj else note.title
    target_no_ext = note.rel_path.removesuffix(".md")
    source_line = f"Source: [[{target_no_ext}|{note.rel_path}]] (id: `{note.id}`)"
    head = f"## {entry_date} ({note.id})\n\n{source_line}"
    # From the file's own text: the parsed content has lost its outer whitespace.
    body = parse_preserving_bom_and_body_eols(note.raw_content)[1]
    return head, f"{head}\n\n{_section_body(body, entry_date)}"


def _verify_memory_paths_without_links(resolved_root: Path, settings: Settings) -> Path:
    memory_base = effective_memory_root(resolved_root, settings=settings) or resolved_root
    memory_dir = memory_base / MEMORY_SUBFOLDER_NAME
    assert_path_chain_without_links(memory_dir, anchor=memory_base, allow_missing=True)
    for subdir_name in ("journal", "archive"):
        subdir = memory_dir / subdir_name
        assert_path_chain_without_links(subdir, anchor=memory_base, allow_missing=True)
        if subdir.exists():
            for entry in subdir.rglob("*"):
                assert_path_chain_without_links(entry, anchor=memory_base, allow_missing=True)
    return memory_dir


def _unix_eols(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _holds_section(digest_body: str, section: str) -> bool:
    """Whether the digest already holds this text, under its heading and source.

    The heading alone does not say so: the note may have been edited since an
    interrupted run wrote its section, and a copy made by hand shares the
    heading of its original. Such a text is added again rather than marked as
    archived without being in the digest.
    """
    wanted = _unix_eols(section).rstrip()
    return f"{wanted}\n" in f"{_unix_eols(digest_body).rstrip()}\n"


def _build_digest_content(
    month_bucket: str,
    bucket_notes: list[Note],
    now_iso: str,
    *,
    existing_meta: dict[str, Any],
    existing_body: str,
    locale: str,
) -> tuple[str, dict[str, Any], str]:
    """Return the digest id, its frontmatter and its body; the caller renders them."""
    digest_id = str(existing_meta.get("id") or ULID())
    prev_compacted = coerce_string_list(existing_meta.get("compacted_notes"), split_delimited=False)
    compacted_list: list[str] = list(prev_compacted)
    held_body = _unix_eols(existing_body)
    added: list[str] = []

    sorted_notes = sorted(
        bucket_notes,
        key=lambda n: (_extract_journal_date(n) or date.min, n.rel_path),
    )
    for note in sorted_notes:
        if note.rel_path not in compacted_list:
            compacted_list.append(note.rel_path)
        head, section = _note_section(note)
        if _holds_section(existing_body, section):
            continue
        if head in held_body:
            # An older text of this note stays above: say which one is current.
            revised = t("cli.compact_memory.digest_revised", locale=locale, date=now_iso[:10])
            section = f"{section.rstrip()}\n\n{revised}"
        added.append(section.rstrip())

    merged_tags = _with_tags(existing_meta.get("tags"), _DIGEST_TAGS)

    metadata: dict[str, Any] = {
        **existing_meta,
        "id": digest_id,
        # A title the person gave the digest is theirs.
        "title": existing_meta.get("title") or f"Journal Digest {month_bucket}",
        # An existing value is kept as parsed: turning a YAML date into its
        # string form would rewrite a key compaction has no reason to touch.
        "created": existing_meta.get("created") or now_iso,
        "updated": now_iso,
        "tags": merged_tags,
        "compacted_notes": compacted_list,
        _ARCHIVED_KEY: True,
    }
    return digest_id, metadata, _completed_body(existing_body, month_bucket, added)


def _completed_body(existing_body: str, month_bucket: str, added: list[str]) -> str:
    """Return the digest body with ``added`` after it, its own text untouched."""
    if not existing_body.strip():
        return "\n\n".join([f"# Journal Digest {month_bucket}", *added]) + "\n"
    if not added:
        return existing_body
    breaks = _unix_eols(existing_body[len(existing_body.rstrip("\r\n")) :]).count("\n")
    gap = "\n" * max(0, _SECTION_GAP - breaks)
    return existing_body + gap + "\n\n".join(added) + "\n"


def _with_tags(value: Any, required: tuple[str, ...]) -> list[Any]:
    """Return the tags of ``value`` with the ``required`` ones it lacks.

    A written list keeps its own items, so that the edit only adds lines to it.
    """
    tags: list[Any] = list(value) if isinstance(value, list) else list(coerce_string_list(value))
    held = {str(tag).strip().casefold() for tag in tags}
    tags.extend(tag for tag in required if tag.casefold() not in held)
    return tags


def _render_existing_digest(
    raw_existing: str, month_bucket: str, bucket_notes: list[Note], now_iso: str, locale: str
) -> str:
    """Return the existing digest with the sections of ``bucket_notes`` added."""
    existing_meta, existing_body, has_bom = parse_preserving_bom_and_body_eols(raw_existing)
    _, metadata, body_text = _build_digest_content(
        month_bucket,
        bucket_notes,
        now_iso,
        existing_meta=existing_meta,
        existing_body=existing_body,
        locale=locale,
    )
    # Only the keys compaction sets are rendered again; the rest of the
    # digest's frontmatter keeps its bytes, comments and key order.
    return serialize_preserving_frontmatter(raw_existing, metadata, body_text, has_bom=has_bom)


def _render_new_digest(
    month_bucket: str, bucket_notes: list[Note], now_iso: str, locale: str
) -> tuple[str, str]:
    """Return the id and the text of a digest that does not exist yet."""
    digest_id, metadata, body_text = _build_digest_content(
        month_bucket,
        bucket_notes,
        now_iso,
        existing_meta={},
        existing_body="",
        locale=locale,
    )
    return digest_id, serialize(metadata, body_text)


def _digest_refusal(
    vault_root: Path,
    settings: Settings,
    month_bucket: str,
    bucket_notes: list[Note],
    now_iso: str,
    locale: str,
) -> tuple[str | None, str | None]:
    """Return why the digest of this month cannot be written, writing nothing.

    The second value is the hash of the digest bytes judged here, ``None`` when
    there is no digest yet: the write is refused if they are no longer those.
    """
    target_path = resolve_vault_rel_target(
        vault_root, f"{_ARCHIVE_REL_DIR}/journal-{month_bucket}.md", settings=settings
    )
    read_hash: str | None = None
    # Said here so that the preview refuses what the write would.
    if target_path.parent.exists() and not target_path.parent.is_dir():
        return _reason("archive_not_folder", locale), read_hash
    try:
        before: str | None = None
        if target_path.is_file():
            raw = read_bytes_with_windows_retry(target_path)
            read_hash = sha256_bytes(raw)
            before = raw.decode("utf-8")
        if before is None:
            after = _render_new_digest(month_bucket, bucket_notes, now_iso, locale)[1]
        else:
            after = _render_existing_digest(before, month_bucket, bucket_notes, now_iso, locale)
    except (FrontmatterEditRefusedError, FrontmatterError, UnicodeDecodeError, OSError) as exc:
        return _cause(exc, locale), read_hash
    if not settings.block_secret_writes:
        return None, read_hash
    redactor = SecretRedactor.from_settings(settings)
    return secret_write_refusal(redactor, after, before), read_hash


def _skipped_month(
    month_bucket: str, bucket_notes: list[Note], reason: str, locale: str
) -> list[SkippedCompactionNote]:
    """Name a refused digest with its cause, then every note that waits for it.

    The notes carry the month, not the digest's error: nothing is wrong with them.
    """
    digest_rel_path = f"{_ARCHIVE_REL_DIR}/journal-{month_bucket}.md"
    waits = _reason("summary_waits", locale, month=month_bucket)
    return [
        SkippedCompactionNote(rel_path=digest_rel_path, reason=reason),
        *(SkippedCompactionNote(rel_path=note.rel_path, reason=waits) for note in bucket_notes),
    ]


def _preview_month(
    vault_root: Path,
    settings: Settings,
    month_bucket: str,
    bucket_notes: list[Note],
    now_iso: str,
    locale: str,
) -> tuple[list[Note], list[SkippedCompactionNote]]:
    """Split a month into what an apply would archive and what it would leave aside."""
    digest_rel_path = f"{_ARCHIVE_REL_DIR}/journal-{month_bucket}.md"
    markable, skipped = _partition_markable(bucket_notes, digest_rel_path, now_iso, locale)
    if markable:
        reason, _ = _digest_refusal(vault_root, settings, month_bucket, markable, now_iso, locale)
        if reason is not None:
            return [], skipped + _skipped_month(month_bucket, markable, reason, locale)
    return markable, skipped


def _month_summary(month_bucket: str, archived: list[Note]) -> MonthlyDigestSummary:
    return MonthlyDigestSummary(
        month_bucket=month_bucket,
        digest_rel_path=f"{_ARCHIVE_REL_DIR}/journal-{month_bucket}.md",
        source_note_count=len(archived),
        source_rel_paths=sorted(n.rel_path for n in archived),
    )


def _archived_candidates(
    candidates: list[CompactionCandidate], archived: list[Note]
) -> list[CompactionCandidate]:
    # By path, not by id: a note copied by hand carries the id of its original.
    paths = {note.rel_path.replace("\\", "/") for note in archived}
    return [candidate for candidate in candidates if candidate.rel_path in paths]


async def _write_monthly_digest(
    vault_root: Path,
    settings: Settings,
    writer: FilesystemVaultWriter,
    month_bucket: str,
    bucket_notes: list[Note],
    now_iso: str,
    read_hash: str | None,
    locale: str,
) -> str:
    digest_rel_path = f"{_ARCHIVE_REL_DIR}/journal-{month_bucket}.md"
    op_ctx = OperationContext(
        op="compact_memory_digest",
        tool="compact_vault_memory",
        actor="datacron:memory_compaction",
        parameters={"month_bucket": month_bucket},
    )
    # The hash of what was read stands for the journal's baseline: a digest edited
    # by hand before the run is completed, one that changed since is refused.
    if read_hash is not None:

        def _mutate_digest(raw_existing: str) -> str:
            return _render_existing_digest(
                raw_existing, month_bucket, bucket_notes, now_iso, locale
            )

        await writer.mutate_note_atomic(
            digest_rel_path,
            _mutate_digest,
            expected_hash=read_hash,
            operation=op_ctx,
        )
    else:
        digest_id, rendered = _render_new_digest(month_bucket, bucket_notes, now_iso, locale)
        await writer.write_note_atomic(
            digest_rel_path,
            rendered,
            overwrite=False,
            note_id=digest_id,
            operation=op_ctx,
        )
    return digest_rel_path


def _render_compacted_source(
    raw_text: str,
    note_id: str,
    digest_rel_path: str,
    now_iso: str,
) -> str:
    """Return ``raw_text`` marked as compacted into ``digest_rel_path``.

    Only the keys compaction sets are rendered again. A PyYAML round trip of the
    whole block turned 14:30 into 870, 1.10 into 1.1 and NO into false, and
    dropped every comment, in notes compaction only meant to tag. A block that
    cannot be edited that way raises :class:`FrontmatterEditRefusedError`.
    """
    meta, body, has_bom = parse_preserving_bom_and_body_eols(raw_text)
    tags = _with_tags(meta.get("tags"), (_COMPACTED_TAG, _MEMORY_ARCHIVE_TAG))
    meta["id"] = meta.get("id") or note_id
    meta["tags"] = tags
    meta["compacted_into"] = digest_rel_path
    meta["updated"] = now_iso
    meta[_ARCHIVED_KEY] = True
    return serialize_preserving_frontmatter(raw_text, meta, body, has_bom=has_bom)


def _partition_markable(
    bucket_notes: list[Note],
    digest_rel_path: str,
    now_iso: str,
    locale: str,
) -> tuple[list[Note], list[SkippedCompactionNote]]:
    """Split notes into those compaction can mark and those it must leave alone.

    The check runs before the digest is written, so a note that cannot be marked
    never gets a section or a ``compacted_notes`` entry it does not carry itself.
    """
    markable: list[Note] = []
    skipped: list[SkippedCompactionNote] = []
    for note in bucket_notes:
        try:
            _render_compacted_source(note.raw_content, note.id, digest_rel_path, now_iso)
        except (FrontmatterEditRefusedError, FrontmatterError) as exc:
            skipped.append(SkippedCompactionNote(note.rel_path, _cause(exc, locale)))
            continue
        markable.append(note)
    return markable, skipped


class CompactionIndexError(Exception):
    """The notes were archived, but the search index could not be brought up to date."""

    def __init__(self, report: MemoryCompactionReport, cause: sqlite3.Error) -> None:
        super().__init__(str(cause))
        self.report = report
        self.cause = cause


class _DigestLostTextError(Exception):
    """The digest on disk no longer holds the text of the note about to be marked."""


class _DigestUnreadableError(Exception):
    """The digest cannot be read back, so nothing proves what it holds."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self.cause = cause


def _digest_holds(vault_root: Path, settings: Settings, digest_rel_path: str, note: Note) -> bool:
    """Whether the digest, as it is on disk now, holds the section of ``note``.

    Raises :class:`_DigestUnreadableError` when it cannot be read: held by another
    program, or with a header or an encoding broken since, it may well still hold
    the text. A digest that is gone does not.
    """
    target_path = resolve_vault_rel_target(vault_root, digest_rel_path, settings=settings)
    try:
        raw_text = read_bytes_with_windows_retry(target_path).decode("utf-8")
        body = parse_preserving_bom_and_body_eols(raw_text)[1]
    except FileNotFoundError:
        return False
    except (FrontmatterError, UnicodeDecodeError, OSError) as exc:
        raise _DigestUnreadableError(exc) from exc
    return _holds_section(body, _note_section(note)[1])


async def _mark_source_note_compacted(
    vault_root: Path,
    settings: Settings,
    writer: FilesystemVaultWriter,
    note: Note,
    digest_rel_path: str,
    now_iso: str,
) -> bool:
    """Mark one source note; ``False`` when it is no longer there to be marked."""
    target_path = resolve_vault_rel_target(vault_root, note.rel_path, settings=settings)
    if not target_path.is_file():
        return False

    def _mutate_source(raw_text: str) -> str:
        # Under the writer's locks, so that no Datacron process changes the digest
        # between this look and the write of the mark.
        if not _digest_holds(vault_root, settings, digest_rel_path, note):
            raise _DigestLostTextError
        return _render_compacted_source(raw_text, note.id, digest_rel_path, now_iso)

    await writer.mutate_note_atomic(
        note.rel_path,
        _mutate_source,
        # The bytes whose text went into the digest. A note edited by hand before
        # the run matches them; one that changed since is never marked.
        expected_hash=note.content_hash,
        operation=OperationContext(
            op="compact_memory_source",
            tool="compact_vault_memory",
            actor="datacron:memory_compaction",
            parameters={"digest_rel_path": digest_rel_path},
        ),
    )
    return True


def _conflict_reason(
    vault_root: Path,
    settings: Settings,
    note: Note,
    month_bucket: str,
    digest_rel_path: str,
    now_iso: str,
    locale: str,
) -> str:
    """Say what became of a note that is no longer the one the run read."""
    target_path = resolve_vault_rel_target(vault_root, note.rel_path, settings=settings)
    if not target_path.is_file():
        return _reason("note_vanished", locale, month=month_bucket)
    try:
        raw_text = read_bytes_with_windows_retry(target_path).decode("utf-8")
        if parse_preserving_bom_and_body_eols(raw_text)[0].get("compacted_into") == digest_rel_path:
            return _reason("note_marked_elsewhere", locale)
        _render_compacted_source(raw_text, note.id, digest_rel_path, now_iso)
    except (FrontmatterEditRefusedError, FrontmatterError, UnicodeDecodeError, OSError) as exc:
        return _reason("note_changed", locale, cause=_cause(exc, locale), month=month_bucket)
    return _reason("note_edited", locale, month=month_bucket)


async def _apply_month(
    vault_root: Path,
    settings: Settings,
    writer: FilesystemVaultWriter,
    month_bucket: str,
    all_bucket_notes: list[Note],
    now_iso: str,
    locale: str,
) -> tuple[list[Note] | None, list[SkippedCompactionNote]]:
    """Write one month; return the notes marked (``None`` without a digest) and the rest."""
    digest_rel_path = f"{_ARCHIVE_REL_DIR}/journal-{month_bucket}.md"
    bucket_notes, skipped = _partition_markable(all_bucket_notes, digest_rel_path, now_iso, locale)
    if not bucket_notes:
        return None, skipped
    # The checks of the preview, so that a digest that cannot even be read leaves
    # its month aside instead of stopping the run.
    refusal, read_hash = _digest_refusal(
        vault_root, settings, month_bucket, bucket_notes, now_iso, locale
    )
    if refusal is not None:
        return None, skipped + _skipped_month(month_bucket, bucket_notes, refusal, locale)
    try:
        digest_rel = await _write_monthly_digest(
            vault_root, settings, writer, month_bucket, bucket_notes, now_iso, read_hash, locale
        )
    except (WriteConflictError, FileExistsError) as exc:
        # Edited, created or removed by someone else since the check. A folder
        # that cannot be made raises the same error as a file already there.
        digest_path = resolve_vault_rel_target(vault_root, digest_rel_path, settings=settings)
        if isinstance(exc, FileExistsError) and not digest_path.is_file():
            reason = str(exc)
        else:
            reason = _reason("summary_changed", locale, month=month_bucket)
        return None, skipped + _skipped_month(month_bucket, bucket_notes, reason, locale)
    except (
        FrontmatterEditRefusedError,
        FrontmatterError,
        SecretWriteBlockedError,
        UnicodeDecodeError,
    ) as exc:
        # The digest changed after the check above. It is left as it is, and so is
        # every note of its month: marking them would point them at a digest that
        # does not hold their sections. Later months go on.
        return None, skipped + _skipped_month(
            month_bucket, bucket_notes, _cause(exc, locale), locale
        )
    marked, unmarked = await _mark_month(
        vault_root, settings, writer, month_bucket, bucket_notes, digest_rel, now_iso, locale
    )
    return marked, skipped + unmarked


async def _mark_month(
    vault_root: Path,
    settings: Settings,
    writer: FilesystemVaultWriter,
    month_bucket: str,
    bucket_notes: list[Note],
    digest_rel: str,
    now_iso: str,
    locale: str,
) -> tuple[list[Note], list[SkippedCompactionNote]]:
    """Mark the notes of a written digest; return those marked and what to report."""
    skipped: list[SkippedCompactionNote] = []
    marked: list[Note] = []
    for note in bucket_notes:
        try:
            done = await _mark_source_note_compacted(
                vault_root, settings, writer, note, digest_rel, now_iso
            )
        except FileNotFoundError:
            done = False
        except _DigestLostTextError:
            reason = _reason("summary_lost_text", locale, month=month_bucket)
            skipped.append(SkippedCompactionNote(note.rel_path, reason))
            continue
        except _DigestUnreadableError as exc:
            cause = _cause(exc.cause, locale)
            reason = _reason("summary_unread", locale, month=month_bucket, cause=cause)
            skipped.append(SkippedCompactionNote(note.rel_path, reason))
            continue
        except WriteConflictError:
            reason = _conflict_reason(
                vault_root, settings, note, month_bucket, digest_rel, now_iso, locale
            )
            skipped.append(SkippedCompactionNote(note.rel_path, reason))
            continue
        except (
            FrontmatterEditRefusedError,
            FrontmatterError,
            SecretWriteBlockedError,
            UnicodeDecodeError,
        ) as exc:
            # The note changed on disk after the check above. The digest already
            # holds its section; the report says so, and a rerun after a fix
            # marks it.
            reason = _reason("note_changed", locale, cause=_cause(exc, locale), month=month_bucket)
            skipped.append(SkippedCompactionNote(note.rel_path, reason))
            continue
        if done:
            marked.append(note)
        else:
            reason = _reason("note_vanished", locale, month=month_bucket)
            skipped.append(SkippedCompactionNote(note.rel_path, reason))
    skipped.extend(_checked_after_marking(vault_root, settings, digest_rel, marked, locale))
    return marked, skipped


def _checked_after_marking(
    vault_root: Path, settings: Settings, digest_rel: str, marked: list[Note], locale: str
) -> list[SkippedCompactionNote]:
    """Name the digest when it no longer shows the text of the notes just marked."""
    lost: list[str] = []
    unread: list[str] = []
    cause = ""
    for note in marked:
        try:
            if not _digest_holds(vault_root, settings, digest_rel, note):
                lost.append(note.rel_path)
        except _DigestUnreadableError as exc:
            unread.append(note.rel_path)
            cause = _cause(exc.cause, locale)
    reasons: list[str] = []
    if lost:
        reasons.append(_reason("summary_lost_after", locale, notes=", ".join(lost)))
    if unread:
        names = ", ".join(unread)
        reasons.append(_reason("summary_unread_after", locale, notes=names, cause=cause))
    return [SkippedCompactionNote(digest_rel, reason) for reason in reasons]


async def _reconcile_if_indexed(
    vault_root: Path,
    settings: Settings,
    reader: Any,
    vault_cfg: VaultConfig,
) -> None:
    db_path = sidecar_index_db(vault_root, settings=settings)
    if not db_path.is_file():
        return
    archive_tags = (
        *vault_cfg.archive_tags,
        _COMPACTED_TAG,
        "archive/journal-digest",
        _MEMORY_ARCHIVE_TAG,
    )
    store = SQLiteFTS5Store(
        term_map=vault_cfg.query_expansion,
        archive_tags=archive_tags,
    )
    await store.open(db_path)
    try:
        chunker = MarkdownChunker(max_tokens=settings.chunk_max_tokens)
        await reconcile(store, reader, chunker, mtime_gate=False)
    finally:
        await store.close()


async def compact_vault_memory(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    older_than_days: int = DEFAULT_COMPACTION_DAYS,
    dry_run: bool = True,
    reference_date: date | None = None,
    locale: str = DEFAULT_LOCALE,
) -> MemoryCompactionReport:
    """Consolidate historical `_memory/journal/` notes into monthly archive digests.

    ``locale`` is the language of the reasons given in ``skipped_notes``.
    """
    if older_than_days < 0:
        raise ValueError("older_than_days must be non-negative")
    resolved_root = vault_root.expanduser().resolve()
    active_settings = enforce_system_policy(settings or get_settings())
    if not dry_run and active_settings.read_only:
        raise ReadOnlyVaultError("Memory compaction apply is not permitted in read-only mode.")

    memory_dir = _verify_memory_paths_without_links(resolved_root, active_settings)
    reader = build_configured_reader(
        resolved_root,
        read_only=dry_run,
        settings=active_settings,
    )
    with collect_unreadable_notes() as unreadable:
        notes = await reader.list_notes(folder=MEMORY_SUBFOLDER_NAME)
    today = reference_date or datetime.now(UTC).date()
    cutoff = today - timedelta(days=older_than_days)
    unread_journals = _unreadable_journals(unreadable, cutoff, locale)
    candidates, grouped_notes = _find_candidates(notes, cutoff)
    superseded_paths = _collect_superseded_paths(notes)

    now_iso = datetime.now(UTC).isoformat()
    if dry_run or not candidates:
        # A preview leaves aside what an apply would, from the same checks.
        preview_archived: list[Note] = []
        preview_digests: list[MonthlyDigestSummary] = []
        preview_skipped: list[SkippedCompactionNote] = list(unread_journals)
        for bucket, bucket_notes in sorted(grouped_notes.items()):
            markable, skipped = _preview_month(
                resolved_root, active_settings, bucket, bucket_notes, now_iso, locale
            )
            preview_skipped.extend(skipped)
            if markable:
                preview_archived.extend(markable)
                preview_digests.append(_month_summary(bucket, markable))
        return MemoryCompactionReport(
            dry_run=dry_run,
            older_than_days=older_than_days,
            cutoff_date=cutoff.isoformat(),
            compacted_count=0,
            digests_written=0,
            candidate_journals=_archived_candidates(candidates, preview_archived),
            digests_planned=preview_digests,
            superseded_notes=superseded_paths,
            skipped_notes=preview_skipped,
        )

    writer_settings = (
        active_settings
        if active_settings.write_paths
        else active_settings.model_copy(update={"write_paths": [memory_dir]})
    )
    vault_cfg = (
        load_vault_config(sidecar_vault_config(resolved_root, settings=active_settings))
        or VaultConfig()
    )
    writer = FilesystemVaultWriter(
        resolved_root,
        writer_settings,
        vault_config=vault_cfg,
    )

    digests_written = 0
    written_digests: list[MonthlyDigestSummary] = []
    archived: list[Note] = []
    skipped_notes: list[SkippedCompactionNote] = list(unread_journals)
    for bucket, bucket_notes in sorted(grouped_notes.items()):
        marked, skipped = await _apply_month(
            resolved_root, active_settings, writer, bucket, bucket_notes, now_iso, locale
        )
        skipped_notes.extend(skipped)
        # ``None``: no digest was written for this month.
        if marked is None:
            continue
        digests_written += 1
        archived.extend(marked)
        written_digests.append(_month_summary(bucket, marked))

    report = MemoryCompactionReport(
        dry_run=False,
        older_than_days=older_than_days,
        cutoff_date=cutoff.isoformat(),
        compacted_count=len(archived),
        digests_written=digests_written,
        candidate_journals=_archived_candidates(candidates, archived),
        digests_planned=written_digests,
        superseded_notes=superseded_paths,
        skipped_notes=skipped_notes,
    )
    try:
        await _reconcile_if_indexed(resolved_root, active_settings, reader, vault_cfg)
    except sqlite3.Error as exc:
        # The notes are already written: the caller must still say what was done.
        raise CompactionIndexError(report, exc) from exc
    return report
