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
"""Deterministic, read-only organization planner.

The planner compares a vault against the intent its sidecar declares and
reports the gap. It opens notes for reading only: it never moves, renames,
rewrites or creates anything, and it writes no cache, plan or checkpoint.

Determinism is a contract, not a happy accident. Two runs over an unchanged
vault produce byte-identical output, so the result is diffable and usable as a
CI signal.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any, Final, final

from datacron.core.archive_pattern import (
    YEAR_DIGITS,
    fold_folder_name,
    render_archive_subfolder,
)
from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    DEFAULT_STATE_NOTE_NAMESPACE,
    OrganizationConfig,
    OrganizationRule,
    Settings,
    VaultConfig,
    get_settings,
    has_archive_tag,
    is_lifecycle_archived,
)
from datacron.core.frontmatter import FrontmatterError, extract_tags, parse
from datacron.core.models import ChunkType
from datacron.core.paths import (
    PathConfinementError,
    assert_within_paths,
    effective_memory_root,
    is_memory_root_rel_path,
)
from datacron.core.scope import NoteAdmissionError, SingleTenantVaultScope
from datacron.core.vault import SKIPPED_FOLDERS, NoteAdmissionPolicy
from datacron.indexing.wikilinks import extract_wikilink_targets
from datacron.organization.freshness import (
    FreshnessStatus,
    assess_freshness,
    assess_verification_date,
    utc_today,
)
from datacron.organization.rules import matches_naming, resolve_rule
from datacron.organization.stem_keys import cluster_assignments, registered_subjects, series_key
from datacron.organization.subject_state import (
    LAST_VERIFIED_KEY,
    frontmatter_aliases,
    frontmatter_calendar_date,
    frontmatter_day,
    frontmatter_title,
    has_state_note_tag,
    is_history_stem,
)
from datacron.organization.tags import evaluate_tag_policy

__all__ = [
    "PLAN_SCHEMA_VERSION",
    "STATE_NOTE_NAMESPACE",
    "Deviation",
    "DeviationKind",
    "FreshnessEntry",
    "NameClusterEntry",
    "OrganizationConfigurationError",
    "OrganizationNoteSnapshot",
    "OrganizationPlan",
    "SeriesEntry",
    "SkippedNote",
    "TypeFreshnessEntry",
    "hash_organization_plan",
    "normalize_accumulation_folder",
    "organization_plan_mapping",
    "plan_organization",
    "plan_organization_snapshot",
    "snapshot_note",
]

_NOTE_SUFFIX: Final[str] = ".md"
_BYTES_PER_KB: Final[int] = 1024
PLAN_SCHEMA_VERSION: Final[str] = "organization-plan-v2"
# The namespace whose tags mark a folder's state note. A state note is
# recognised by any tag of this namespace, never by its stem; the name itself is
# declared once, in core.config, next to the other shared taxonomy defaults.
STATE_NOTE_NAMESPACE: Final[str] = DEFAULT_STATE_NOTE_NAMESPACE
_STATE_NOTE_PREFIX: Final[str] = STATE_NOTE_NAMESPACE + "/"
_STATE_NOTE_EXPECTED: Final[str] = f"one note carrying any {_STATE_NOTE_PREFIX}* tag"
_FENCE_MARKER: Final[str] = "```"
# CommonMark admits up to three spaces of indentation before a code fence.
_FENCE_MAX_INDENT: Final[int] = 3
_FENCE_EXPECTED: Final[str] = "even number of fence lines"
_CRLF: Final[str] = "\r\n"
_CR: Final[str] = "\r"
_LF: Final[str] = "\n"
_LIBRARY_GENERATED_KEY: Final[str] = "library_generated"
_CREATED_KEY: Final[str] = "created"
_NO_CREATED_DETAIL: Final[str] = " (archived, no created date)"
_FOLDER_SEPARATOR: Final[str] = "/"
_CURRENT_SEGMENT: Final[str] = "."
_PARENT_SEGMENT: Final[str] = ".."
_DRIVE_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z]:")
_WINDOWS_SEPARATOR: Final[str] = "\\"


def _filesystem_parts(path: PurePosixPath, *, fold_case: bool) -> tuple[str, ...]:
    """Normalize path case only when the vault's filesystem folds it."""
    if fold_case:
        return tuple(part.casefold() for part in path.parts)
    return path.parts


class OrganizationConfigurationError(ValueError):
    """Raised before scanning when the declared organization is unsafe."""


class DeviationKind(StrEnum):
    """The nine gaps the planner reports, each measured against a declared intent.

    The first three measure a governed note against its rule. The next three
    exist only when the vault declares ``organization.tags``; without that
    block, an unmatched note is out of scope, never a deviation. The last three
    measure the subject folders and the code fences: ``NO_STATE_NOTE`` and
    ``UNLINKED`` exist only when the vault declares ``state_note_min_notes``
    and ``linking_since`` respectively, ``UNBALANCED_FENCE`` whenever rules
    are declared. The planner never invents a placement, a link or a note.
    """

    WRONG_FOLDER = "WRONG_FOLDER"
    NAMING = "NAMING"
    OVER_SIZE = "OVER_SIZE"
    UNGOVERNED = "UNGOVERNED"
    UNKNOWN_TAG = "UNKNOWN_TAG"
    TAG_CARDINALITY = "TAG_CARDINALITY"
    NO_STATE_NOTE = "NO_STATE_NOTE"
    UNLINKED = "UNLINKED"
    UNBALANCED_FENCE = "UNBALANCED_FENCE"


@final
@dataclass(frozen=True, slots=True)
class Deviation:
    """One measured gap between a note's location and its governing rule."""

    rel_path: str
    kind: DeviationKind
    tag: str
    detail: str
    expected: str | None = None

    @property
    def sort_key(self) -> tuple[str, str]:
        """Order by path then kind, never by filesystem traversal order."""
        return (self.rel_path, str(self.kind))


@final
@dataclass(frozen=True, slots=True)
class SkippedNote:
    """A note the planner could not read. Never fatal to the scan."""

    rel_path: str
    reason: str


@final
@dataclass(frozen=True, slots=True)
class OrganizationNoteSnapshot:
    """Content-free planner inputs for one already-admitted note.

    Every field is derived once at snapshot time and carries no prose: the
    link targets are normalized stems, the fence count is an integer, and the
    dates are rendered calendar days. Both snapshot builders (the filesystem
    scan and the manifest projection) go through :func:`snapshot_note`, so the
    projected report of a validated bundle equals the report measured after
    the bundle is applied.
    """

    rel_path: str
    size_bytes: int
    tags: tuple[str, ...]
    calendar_date: str | None
    skipped_reason: str | None = None
    title: str | None = None
    aliases: tuple[str, ...] = ()
    wikilink_targets: tuple[str, ...] = ()
    fence_lines: int = 0
    last_verified: str | None = None
    # The value as parsed, kept so a by-type review can tell an unreadable date
    # from a missing one; ``last_verified`` above folds both into ``None``. It
    # stays the YAML object: rendering it as text first would turn an unquoted
    # integer such as 20200101 into a date retrieval refuses.
    last_verified_raw: object = None
    # Set by the offline library for the notes it writes itself; the accumulation
    # blocks leave them out. Never part of the plan mapping.
    library_generated: bool = False
    # Content-free archive inputs: the archived flag or a historical status, and the
    # year of the ``created`` date (never ``updated``). Outside the plan mapping.
    lifecycle_archived: bool = False
    created_year: int | None = None

    @property
    def fence_balanced(self) -> bool:
        """True when every opening fence line has a closing one."""
        return self.fence_lines % 2 == 0

    @property
    def is_state_note(self) -> bool:
        """True when the note carries a tag of the state-note namespace."""
        return has_state_note_tag(self.tags)

    @property
    def stem(self) -> str:
        """The filename without its suffix."""
        return PurePosixPath(self.rel_path).stem


@final
@dataclass(frozen=True, slots=True)
class FreshnessEntry:
    """One state note whose verification is missing or older than the threshold."""

    rel_path: str
    tag: str
    last_verified: str | None
    age_days: int | None


@final
@dataclass(frozen=True, slots=True)
class TypeFreshnessEntry:
    """One governed note that is stale, unverified or invalid for its type's window."""

    rel_path: str
    tag: str
    status: str
    review_after_days: int
    last_verified: str | None
    age_days: int | None


@final
@dataclass(frozen=True, slots=True)
class SeriesEntry:
    """One run of notes in a folder that differ only by a version or a counter."""

    folder: str
    key: str
    count: int


@final
@dataclass(frozen=True, slots=True)
class NameClusterEntry:
    """One run of notes in a folder that share a leading name."""

    folder: str
    key: str
    count: int
    subject: str | None


@final
@dataclass(frozen=True, slots=True)
class OrganizationPlan:
    """The full read-only result of one planning pass.

    ``freshness`` is informative and optional: it is computed only when a
    threshold is requested, never turns a clean plan into a non-empty one, and
    is not part of the manifest projection, which has no run date.
    """

    vault_root: str
    scope: str | None
    scanned: int
    governed: int
    unmatched: int
    deviations: tuple[Deviation, ...]
    skipped: tuple[SkippedNote, ...]
    freshness_days: int | None = None
    freshness: tuple[FreshnessEntry, ...] | None = None
    # Same contract as ``freshness``: present only when requested, outside the
    # manifest projection, and never a deviation.
    type_freshness: tuple[TypeFreshnessEntry, ...] | None = None
    # Same contract again: informative accumulation blocks, present only when a
    # minimum was requested, outside the manifest projection, never a deviation.
    series_min: int | None = None
    series: tuple[SeriesEntry, ...] | None = None
    cluster_min: int | None = None
    name_clusters: tuple[NameClusterEntry, ...] | None = None

    @property
    def has_deviations(self) -> bool:
        """True when at least one gap was measured."""
        return bool(self.deviations)

    def counts_by_kind(self) -> dict[str, int]:
        """Deviation totals per kind, in declared enum order for stable output."""
        return {
            kind.value: sum(1 for item in self.deviations if item.kind is kind)
            for kind in DeviationKind
        }


def organization_plan_mapping(plan: OrganizationPlan) -> dict[str, object]:
    """Return the stable public mapping used to bind organization mutations.

    The ``freshness`` field is present only when the plan carries one, so a
    plan computed without a threshold hashes exactly like a manifest projection.
    """
    mapping: dict[str, object] = {
        "schema": PLAN_SCHEMA_VERSION,
        "vault_root": plan.vault_root,
        "scope": plan.scope,
        "scanned": plan.scanned,
        "governed": plan.governed,
        "unmatched": plan.unmatched,
        "counts": plan.counts_by_kind(),
        "deviations": [
            {
                "rel_path": item.rel_path,
                "kind": str(item.kind),
                "tag": item.tag,
                "detail": item.detail,
                "expected": item.expected,
            }
            for item in plan.deviations
        ],
        "skipped": [{"rel_path": item.rel_path, "reason": item.reason} for item in plan.skipped],
    }
    if plan.freshness is not None:
        mapping["freshness"] = [
            {
                "rel_path": item.rel_path,
                "tag": item.tag,
                "last_verified": item.last_verified,
                "age_days": item.age_days,
            }
            for item in plan.freshness
        ]
    if plan.type_freshness is not None:
        mapping["type_freshness"] = [
            {
                "rel_path": item.rel_path,
                "tag": item.tag,
                "status": item.status,
                "review_after_days": item.review_after_days,
                "last_verified": item.last_verified,
                "age_days": item.age_days,
            }
            for item in plan.type_freshness
        ]
    if plan.series is not None:
        mapping["series"] = [
            {"folder": item.folder, "key": item.key, "count": item.count} for item in plan.series
        ]
    if plan.name_clusters is not None:
        mapping["name_clusters"] = [
            {
                "folder": item.folder,
                "key": item.key,
                "count": item.count,
                "subject": item.subject,
            }
            for item in plan.name_clusters
        ]
    return mapping


def hash_organization_plan(plan: OrganizationPlan) -> str:
    """Hash the canonical UTF-8 JSON form of an organization plan."""
    payload = json.dumps(
        organization_plan_mapping(plan),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@final
@dataclass(frozen=True, slots=True)
class _OrganizationContext:
    """Validated canonical paths and admission policy for one planning pass."""

    vault_root: Path
    effective_root: Path
    scope_root: Path
    scope_rel_path: str
    guard: SingleTenantVaultScope
    target_folders: Mapping[str, str]


def _prepare_context(
    vault_root: Path,
    config: VaultConfig,
    settings: Settings,
) -> _OrganizationContext:
    """Validate every configured path and build one canonical admission guard."""
    organization = config.organization
    if organization is None or not organization.rules or organization.scope is None:
        raise OrganizationConfigurationError("active organization rules require a scope")

    resolved_root = vault_root.expanduser().resolve()
    if not resolved_root.is_dir():
        raise OrganizationConfigurationError(f"vault root is not a directory: {resolved_root}")

    policy = NoteAdmissionPolicy(
        excluded_folders=SKIPPED_FOLDERS | frozenset(config.excluded_folders),
        excluded_files=frozenset(config.excluded_files),
    )
    guard = SingleTenantVaultScope(resolved_root, settings, policy)
    try:
        scope_root = guard.authorize_rel_path(organization.scope, "read")
    except (PathConfinementError, RuntimeError) as exc:
        raise OrganizationConfigurationError(
            f"organization scope escapes the vault: {organization.scope!r}"
        ) from exc
    if not scope_root.exists():
        raise OrganizationConfigurationError(
            f"organization scope does not exist: {organization.scope!r}"
        )
    if not scope_root.is_dir():
        raise OrganizationConfigurationError(
            f"organization scope is not a directory: {organization.scope!r}"
        )

    mem_root = effective_memory_root(resolved_root, settings=settings)
    effective_root = (
        mem_root
        if mem_root is not None and is_memory_root_rel_path(organization.scope)
        else resolved_root
    )

    targets: dict[str, str] = {}
    for rule in organization.rules:
        try:
            resolved_folder = guard.authorize_rel_path(rule.folder, "read")
        except PathConfinementError as exc:
            raise OrganizationConfigurationError(
                f"organization rule folder resolves outside the vault: {rule.folder!r}"
            ) from exc
        except RuntimeError as exc:
            raise OrganizationConfigurationError(
                f"organization rule folder cannot be resolved safely: {rule.folder!r}"
            ) from exc
        try:
            resolved_folder = assert_within_paths(resolved_folder, [scope_root], kind="read")
        except PathConfinementError as exc:
            raise OrganizationConfigurationError(
                "organization rule folder resolves outside organization scope "
                f"{organization.scope!r}: {rule.folder!r}"
            ) from exc
        except RuntimeError as exc:
            raise OrganizationConfigurationError(
                f"organization rule folder cannot be resolved safely: {rule.folder!r}"
            ) from exc
        if resolved_folder.exists() and not resolved_folder.is_dir():
            raise OrganizationConfigurationError(
                f"organization rule folder is not a directory: {rule.folder!r}"
            )
        targets[rule.tag] = resolved_folder.relative_to(effective_root).as_posix()

    return _OrganizationContext(
        vault_root=resolved_root,
        effective_root=effective_root,
        scope_root=scope_root,
        scope_rel_path=scope_root.relative_to(effective_root).as_posix(),
        guard=guard,
        target_folders=targets,
    )


def _directory_is_excluded(
    directory: Path,
    vault_root: Path,
    policy: NoteAdmissionPolicy,
) -> bool:
    """Apply the canonical admission policy before descending into a directory."""
    relative = directory.relative_to(vault_root)
    return any(part.startswith(".") or policy.excludes_folder(part) for part in relative.parts)


def _discover_note_paths(
    context: _OrganizationContext,
    unreadable: list[OrganizationNoteSnapshot] | None = None,
) -> list[Path]:
    """Discover Markdown candidates without traversing an unauthorized target.

    A folder that cannot be listed is added to ``unreadable`` as a skipped entry,
    so a report never passes over its notes in silence.
    """
    discovered: list[Path] = []
    pending = [context.scope_root]
    visited: set[Path] = set()
    policy = context.guard.admission_policy

    while pending:
        directory = pending.pop()
        try:
            canonical_directory = context.guard.authorize_path(directory, "read")
            canonical_directory = assert_within_paths(
                canonical_directory,
                [context.scope_root],
                kind="read",
            )
        except (OSError, PathConfinementError, RuntimeError):
            continue
        if canonical_directory in visited or _directory_is_excluded(
            canonical_directory,
            context.effective_root,
            policy,
        ):
            continue
        visited.add(canonical_directory)

        try:
            directory_entries = list(canonical_directory.iterdir())
        except OSError as exc:
            if unreadable is not None:
                relative = canonical_directory.relative_to(context.effective_root)
                unreadable.append(
                    OrganizationNoteSnapshot(
                        rel_path=f"{relative.as_posix()}/",
                        size_bytes=0,
                        tags=(),
                        calendar_date=None,
                        skipped_reason=type(exc).__name__,
                    )
                )
            continue

        for candidate in directory_entries:
            try:
                canonical_candidate = context.guard.authorize_path(candidate, "read")
                canonical_candidate = assert_within_paths(
                    canonical_candidate,
                    [context.scope_root],
                    kind="read",
                )
            except (PathConfinementError, RuntimeError):
                continue
            except OSError:
                if candidate.name.casefold().endswith(_NOTE_SUFFIX):
                    discovered.append(candidate)
                continue
            if canonical_candidate.is_dir():
                if (
                    candidate.name.startswith(".")
                    or policy.excludes_folder(candidate.name)
                    or _directory_is_excluded(
                        canonical_candidate,
                        context.effective_root,
                        policy,
                    )
                ):
                    continue
                pending.append(canonical_candidate)
                continue
            if candidate.name.casefold().endswith(_NOTE_SUFFIX):
                discovered.append(candidate)
    return discovered


def _authorize_note_paths_with_skips(
    candidates: Iterable[Path],
    context: _OrganizationContext,
) -> tuple[list[Path], list[OrganizationNoteSnapshot]]:
    """Authorize, confine and de-duplicate notes while recording unreadable files."""
    admitted: list[Path] = []
    skipped: list[OrganizationNoteSnapshot] = []
    seen: set[Path] = set()
    seen_skipped: set[str] = set()
    for candidate in candidates:
        try:
            lexical_rel_path = candidate.relative_to(context.effective_root).as_posix()
        except ValueError:
            continue
        try:
            authorized = context.guard.authorize_note_rel_path(lexical_rel_path)
            authorized = assert_within_paths(authorized, [context.scope_root], kind="read")
        except (NoteAdmissionError, PathConfinementError, RuntimeError, ValueError):
            continue
        except OSError as exc:
            if lexical_rel_path not in seen_skipped:
                seen_skipped.add(lexical_rel_path)
                skipped.append(
                    OrganizationNoteSnapshot(
                        rel_path=lexical_rel_path,
                        size_bytes=0,
                        tags=(),
                        calendar_date=None,
                        skipped_reason=type(exc).__name__,
                    )
                )
            continue
        if authorized in seen:
            continue
        seen.add(authorized)
        admitted.append(authorized)
    return (
        sorted(
            admitted,
            key=lambda item: item.relative_to(context.effective_root).as_posix(),
        ),
        sorted(skipped, key=lambda item: item.rel_path),
    )


def _authorize_note_paths(
    candidates: Iterable[Path],
    context: _OrganizationContext,
) -> list[Path]:
    """Authorize, confine and de-duplicate notes before any content access."""
    admitted, _skipped = _authorize_note_paths_with_skips(candidates, context)
    return admitted


def _iter_note_paths(
    vault_root: Path,
    config: VaultConfig,
    *,
    settings: Settings | None = None,
) -> list[Path]:
    """Collect admitted notes in stable order from the declared scope only."""
    organization = config.organization
    if organization is None or not organization.rules:
        return []
    context = _prepare_context(vault_root, config, settings or get_settings())
    return _authorize_note_paths(_discover_note_paths(context), context)


def _normalize_line_endings(body: str) -> str:
    """Fold CRLF and lone CR to LF so both snapshot builders scan the same lines.

    The filesystem scan reads notes with universal newlines while the manifest
    projection decodes raw payload bytes; without this fold a CRLF note would
    yield different fence counts or link targets on the two paths.
    """
    return body.replace(_CRLF, _LF).replace(_CR, _LF)


def _count_backtick_fence_boundaries(lines: list[str]) -> int:
    """Count CommonMark backtick fence boundary lines while ignoring nested/tilde fences."""
    fence_lines = 0
    open_char: str | None = None
    open_len = 0
    for line in lines:
        indent = len(line) - len(line.lstrip(" "))
        if indent > _FENCE_MAX_INDENT:
            continue
        stripped = line[indent:]
        if not stripped or stripped[0] not in {"`", "~"}:
            continue
        marker = stripped[0]
        run_len = len(stripped) - len(stripped.lstrip(marker))
        if run_len < len(_FENCE_MARKER):
            continue
        rest = stripped[run_len:]
        if open_char is None:
            if marker == "`" and "`" in rest:
                continue
            open_char = marker
            open_len = run_len
            if marker == "`":
                fence_lines += 1
        elif marker == open_char and run_len >= open_len and rest.strip(" \t") == "":
            if marker == "`":
                fence_lines += 1
            open_char = None
            open_len = 0
    return fence_lines


def _scan_body(body: str) -> tuple[int, tuple[str, ...]]:
    """Count backtick fence lines and collect the wikilink targets of the body.

    The fence count serves the ``UNBALANCED_FENCE`` rule and only counts backtick
    fences, as that rule states. The targets come from the one canonical wikilink
    parser, which skips fenced blocks of either kind, inline code and escaped
    brackets; each target is casefolded and deduplicated in first-seen order.
    """
    fence_lines = _count_backtick_fence_boundaries(body.splitlines())
    targets = dict.fromkeys(
        target.casefold()
        for target in extract_wikilink_targets(body, ChunkType.NARRATIVE)
        if target.casefold()
    )
    return fence_lines, tuple(targets)


def snapshot_note(
    rel_path: str,
    size_bytes: int,
    metadata: Mapping[str, Any],
    body: str,
) -> OrganizationNoteSnapshot:
    """Derive the content-free planner inputs of one parsed note.

    This is the single derivation both the filesystem scan and the manifest
    projection use; nothing here keeps a reference to ``body``.
    """
    normalized = _normalize_line_endings(body)
    fence_lines, wikilink_targets = _scan_body(normalized)
    raw_verified = metadata.get(LAST_VERIFIED_KEY)
    return OrganizationNoteSnapshot(
        rel_path=rel_path,
        size_bytes=size_bytes,
        tags=tuple(extract_tags(dict(metadata), normalized)),
        calendar_date=frontmatter_calendar_date(metadata),
        title=frontmatter_title(metadata),
        aliases=frontmatter_aliases(metadata),
        wikilink_targets=wikilink_targets,
        fence_lines=fence_lines,
        last_verified=frontmatter_day(metadata.get(LAST_VERIFIED_KEY)),
        last_verified_raw=raw_verified,
        library_generated=bool(metadata.get(_LIBRARY_GENERATED_KEY)),
        lifecycle_archived=is_lifecycle_archived(metadata),
        created_year=_created_year(metadata),
    )


def _created_year(metadata: Mapping[str, Any]) -> int | None:
    """Year of the ``created`` date as written; ``updated`` is never a fallback."""
    day = frontmatter_day(metadata.get(_CREATED_KEY))
    return None if day is None else int(day[:YEAR_DIGITS])


@final
@dataclass(frozen=True, slots=True)
class _ArchivePolicy:
    """The archive placement inputs of one planning pass, set only when the key is."""

    pattern: str
    tags: frozenset[str]
    fold_case: bool

    def is_archived(self, note: OrganizationNoteSnapshot) -> bool:
        """Same predicate as the index: flag, historical status or an archive tag."""
        return note.lifecycle_archived or has_archive_tag(note.tags, self.tags)

    def folder_for(self, note: OrganizationNoteSnapshot, rule_folder: str) -> str | None:
        """The archive folder of an archived note, or None when its year is unknown."""
        rendered = render_archive_subfolder(self.pattern, note.created_year)
        if rendered is None:
            return None
        return f"{rule_folder}{_FOLDER_SEPARATOR}{rendered}" if rule_folder else rendered

    def same_folder(self, left: str, right: str) -> bool:
        """Folder equality, NFC then casefold when the filesystem folds case."""
        if self.fold_case:
            return fold_folder_name(left) == fold_folder_name(right)
        return left == right


def _in_place(
    note: OrganizationNoteSnapshot,
    folder: str,
    expected_folder: str,
    archive: _ArchivePolicy | None,
) -> bool:
    """True when the note sits where its rule wants it, flat or in its archive folder."""
    if folder == expected_folder:
        return True
    if archive is None or not archive.is_archived(note):
        return False
    target = archive.folder_for(note, expected_folder)
    return target is not None and archive.same_folder(folder, target)


def _evaluate(
    rel_path: str,
    stem: str,
    folder: str,
    size_bytes: int,
    rule: OrganizationRule,
    expected_folder: str,
    calendar_date: str | None,
    fence_lines: int,
    *,
    note: OrganizationNoteSnapshot,
    archive: _ArchivePolicy | None,
) -> list[Deviation]:
    """Measure one governed note against its rule."""
    found: list[Deviation] = []
    if not _in_place(note, folder, expected_folder, archive):
        expected = expected_folder
        detail = f"in {folder or '(vault root)'}"
        if archive is not None and archive.is_archived(note):
            target = archive.folder_for(note, expected_folder)
            if target is not None:
                expected = target
            else:
                detail += _NO_CREATED_DETAIL
        found.append(
            Deviation(
                rel_path=rel_path,
                kind=DeviationKind.WRONG_FOLDER,
                tag=rule.tag,
                detail=detail,
                expected=expected,
            )
        )
    if not matches_naming(stem, rule.naming, calendar_date=calendar_date):
        found.append(
            Deviation(
                rel_path=rel_path,
                kind=DeviationKind.NAMING,
                tag=rule.tag,
                detail=f"stem {stem!r}",
                expected=rule.naming,
            )
        )
    if rule.max_kb is not None and size_bytes > rule.max_kb * _BYTES_PER_KB:
        found.append(
            Deviation(
                rel_path=rel_path,
                kind=DeviationKind.OVER_SIZE,
                tag=rule.tag,
                detail=f"{size_bytes // _BYTES_PER_KB} KB",
                expected=f"{rule.max_kb} KB",
            )
        )
    if fence_lines % 2 != 0:
        found.append(
            Deviation(
                rel_path=rel_path,
                kind=DeviationKind.UNBALANCED_FENCE,
                tag=rule.tag,
                detail=f"{fence_lines} fence lines",
                expected=_FENCE_EXPECTED,
            )
        )
    return found


def _subject_rule_tags(organization: OrganizationConfig) -> frozenset[str]:
    """Return the rule tags that name a registered subject.

    A subject rule is one keyed by a tag of the declared subject namespace; a
    vault without a tag policy, or without a subject namespace, has none.
    """
    policy = organization.tags
    if policy is None or policy.subject_namespace is None:
        return frozenset()
    prefix = policy.subject_namespace.casefold() + "/"
    return frozenset(
        rule.tag for rule in organization.rules if rule.tag.casefold().startswith(prefix)
    )


def _state_note_names(note: OrganizationNoteSnapshot) -> set[str]:
    """Every casefolded name a wikilink may use to reach a state note."""
    names = {note.stem.casefold()}
    if note.title is not None:
        names.add(note.title.casefold())
    names.update(alias.casefold() for alias in note.aliases)
    return names


def _is_linking_candidate(note: OrganizationNoteSnapshot, since: str) -> bool:
    """A recent, non-state, non-history note owes a link to its state note."""
    return (
        not note.is_state_note
        and note.calendar_date is not None
        and note.calendar_date >= since
        and not is_history_stem(note.stem)
    )


def _primary_state_note(
    state_notes: list[OrganizationNoteSnapshot],
    archive: _ArchivePolicy | None,
) -> OrganizationNoteSnapshot:
    """The state note a link points to: the first live one when archiving is on.

    State notes arrive in rel_path order. Without the archive key the first one
    wins, exactly as before; with it, an archived state note is named only when no
    other state note exists, so archiving one never changes what an UNLINKED
    deviation asks for while a live state note remains.
    """
    if archive is not None:
        for candidate in state_notes:
            if not archive.is_archived(candidate):
                return candidate
    return state_notes[0]


def _evaluate_subject_folder(
    rule: OrganizationRule,
    folder: str,
    notes: list[OrganizationNoteSnapshot],
    organization: OrganizationConfig,
    archive: _ArchivePolicy | None = None,
) -> list[Deviation]:
    """Measure one subject folder: its state note and the links to it."""
    found: list[Deviation] = []
    state_notes = [note for note in notes if note.is_state_note]
    threshold = organization.state_note_min_notes
    if threshold is not None and len(notes) >= threshold and not state_notes:
        found.append(
            Deviation(
                rel_path=folder,
                kind=DeviationKind.NO_STATE_NOTE,
                tag=rule.tag,
                detail=f"{len(notes)} notes, no {_STATE_NOTE_PREFIX} tag",
                expected=_STATE_NOTE_EXPECTED,
            )
        )
    linking_since = organization.linking_since
    if linking_since is None or not state_notes:
        return found
    since = linking_since.isoformat()
    accepted: set[str] = set()
    for state_note in state_notes:
        accepted.update(_state_note_names(state_note))
    primary_stem = _primary_state_note(state_notes, archive).stem
    for note in notes:
        if not _is_linking_candidate(note, since):
            continue
        if any(target in accepted for target in note.wikilink_targets):
            continue
        found.append(
            Deviation(
                rel_path=note.rel_path,
                kind=DeviationKind.UNLINKED,
                tag=rule.tag,
                detail=f"no wikilink to {primary_stem}",
                expected=f"[[{primary_stem}]]",
            )
        )
    return found


def _freshness(
    state_notes: Iterable[tuple[OrganizationNoteSnapshot, str]],
    *,
    freshness_days: int,
    today: date,
) -> tuple[FreshnessEntry, ...]:
    """List state notes whose ``last_verified`` is missing, invalid, or older than the threshold."""
    entries: list[FreshnessEntry] = []
    for note, tag in state_notes:
        raw_value = (
            note.last_verified_raw if note.last_verified_raw is not None else note.last_verified
        )
        status, day, age_days = assess_verification_date(
            raw_value,
            window=freshness_days,
            today=today,
        )
        if status is FreshnessStatus.FRESH:
            continue
        entries.append(
            FreshnessEntry(
                rel_path=note.rel_path,
                tag=tag,
                last_verified=day,
                age_days=age_days,
            )
        )
    return tuple(sorted(entries, key=lambda item: item.rel_path))


def _type_freshness(
    notes: Iterable[OrganizationNoteSnapshot],
    organization: OrganizationConfig,
    *,
    today: date,
) -> tuple[TypeFreshnessEntry, ...]:
    """List governed notes that need re-verification under their type's window.

    The verdict comes from the same function retrieval uses, so ``recall`` and
    this report never disagree on a note. Fresh and ungoverned notes are left out.
    """
    entries: list[TypeFreshnessEntry] = []
    for note in notes:
        verdict = assess_freshness(
            note.tags,
            {LAST_VERIFIED_KEY: note.last_verified_raw},
            organization,
            today=today,
        )
        if (
            verdict.status in {FreshnessStatus.FRESH, FreshnessStatus.NOT_GOVERNED}
            or verdict.rule_tag is None
            or verdict.review_after_days is None
        ):
            continue
        entries.append(
            TypeFreshnessEntry(
                rel_path=note.rel_path,
                tag=verdict.rule_tag,
                status=verdict.status.value,
                review_after_days=verdict.review_after_days,
                last_verified=verdict.last_verified,
                age_days=verdict.age_days,
            )
        )
    return tuple(sorted(entries, key=lambda item: item.rel_path))


def normalize_accumulation_folder(folder: str) -> str:
    """Spell a requested folder the way a snapshot spells its parent folder.

    "." names the vault root; a blank value names nothing and is refused. Separators
    collapse and "." segments
    vanish. An absolute path, a drive letter or a ".." segment is refused: it names no
    folder inside the vault, and silently matching nothing would hide the typo.
    """
    spelled = folder.strip().replace(_WINDOWS_SEPARATOR, _FOLDER_SEPARATOR)
    if not spelled:
        raise OrganizationConfigurationError("accumulation folder is blank")
    segments = spelled.split(_FOLDER_SEPARATOR)
    if (
        spelled.startswith(_FOLDER_SEPARATOR)
        or _DRIVE_PATTERN.match(spelled) is not None
        or _PARENT_SEGMENT in segments
    ):
        raise OrganizationConfigurationError(
            f"accumulation folder is not vault-relative: {folder!r}"
        )
    return _FOLDER_SEPARATOR.join(item for item in segments if item not in {"", _CURRENT_SEGMENT})


def _fold_folder(folder: str, fold_case: bool) -> str:
    return folder.casefold() if fold_case else folder


def _parent_folder(note: OrganizationNoteSnapshot) -> str:
    parent = PurePosixPath(note.rel_path).parent.as_posix()
    return "" if parent == "." else parent


def _carries_subject_tag(note: OrganizationNoteSnapshot, organization: OrganizationConfig) -> bool:
    """True when the note already carries a tag of the declared subject namespace."""
    policy = organization.tags
    if policy is None or policy.subject_namespace is None:
        return False
    prefix = policy.subject_namespace.casefold() + _FOLDER_SEPARATOR
    return any(tag.casefold().startswith(prefix) for tag in note.tags)


def _accumulation(
    notes: Iterable[OrganizationNoteSnapshot],
    organization: OrganizationConfig,
    *,
    series_min: int | None,
    cluster_min: int | None,
    folders: Iterable[str] | None,
    fold_case: bool = False,
) -> tuple[tuple[SeriesEntry, ...] | None, tuple[NameClusterEntry, ...] | None]:
    """Measure the per-event notes piling up in one folder, informatively.

    State notes, history notes and notes the library generated are not events.
    Only the cluster block also leaves out a note that already carries a subject
    tag: that note is filed under its subject, so its name proves nothing new.
    """
    if series_min is None and cluster_min is None:
        return None, None
    wanted = (
        None
        if folders is None
        else {_fold_folder(normalize_accumulation_folder(item), fold_case) for item in folders}
    )
    by_folder: dict[str, list[OrganizationNoteSnapshot]] = {}
    for note in notes:
        if (
            note.skipped_reason is not None
            or note.is_state_note
            or is_history_stem(note.stem)
            or note.library_generated
        ):
            continue
        folder = _parent_folder(note)
        if wanted is not None and _fold_folder(folder, fold_case) not in wanted:
            continue
        by_folder.setdefault(folder, []).append(note)

    series_entries: list[SeriesEntry] = []
    cluster_entries: list[NameClusterEntry] = []
    subjects = registered_subjects(organization)
    for folder, folder_notes in by_folder.items():
        if series_min is not None:
            series_counts = Counter(
                key for key in (series_key(note.stem) for note in folder_notes) if key is not None
            )
            series_entries.extend(
                SeriesEntry(folder=folder, key=key, count=count)
                for key, count in series_counts.items()
                if count >= series_min
            )
        if cluster_min is not None:
            candidates = [
                note for note in folder_notes if not _carries_subject_tag(note, organization)
            ]
            assignments = cluster_assignments([note.stem for note in candidates], subjects)
            cluster_counts = Counter(
                (item.key, item.subject) for item in assignments if item is not None
            )
            cluster_entries.extend(
                NameClusterEntry(folder=folder, key=key, count=count, subject=subject)
                for (key, subject), count in cluster_counts.items()
                if count >= cluster_min
            )
    series = (
        tuple(sorted(series_entries, key=lambda item: (item.folder, item.key)))
        if series_min is not None
        else None
    )
    clusters = (
        tuple(sorted(cluster_entries, key=lambda item: (item.folder, item.key, item.subject or "")))
        if cluster_min is not None
        else None
    )
    return series, clusters


def _plan_snapshots(
    *,
    vault_root: Path,
    scope: str,
    organization: OrganizationConfig,
    target_folders: Mapping[str, str],
    notes: Iterable[OrganizationNoteSnapshot],
    freshness_days: int | None = None,
    freshness_by_type: bool = False,
    series_min: int | None = None,
    cluster_min: int | None = None,
    accumulation_folders: Iterable[str] | None = None,
    accumulation_fold_case: bool = False,
    today: date | None = None,
    archive: _ArchivePolicy | None = None,
) -> OrganizationPlan:
    """Evaluate normalized note metadata without materializing note prose."""
    notes = tuple(notes)
    deviations: list[Deviation] = []
    skipped: list[SkippedNote] = []
    subject_rule_tags = _subject_rule_tags(organization)
    subject_folders: dict[str, list[OrganizationNoteSnapshot]] = {}
    state_notes: list[tuple[OrganizationNoteSnapshot, str]] = []
    governed_notes: list[OrganizationNoteSnapshot] = []
    scanned = 0
    governed = 0
    unmatched = 0
    for note in sorted(notes, key=lambda item: item.rel_path):
        relative = PurePosixPath(note.rel_path)
        scanned += 1
        if note.skipped_reason is not None:
            skipped.append(SkippedNote(rel_path=note.rel_path, reason=note.skipped_reason))
            continue
        rule = resolve_rule(note.tags, organization)
        if organization.tags is not None:
            for violation in evaluate_tag_policy(note.tags, organization):
                deviations.append(
                    Deviation(
                        rel_path=note.rel_path,
                        kind=DeviationKind(violation.kind.value),
                        tag=violation.tag or (rule.tag if rule is not None else ""),
                        detail=violation.detail,
                        expected=violation.expected,
                    )
                )
        if rule is None:
            unmatched += 1
            continue
        governed += 1
        parent = relative.parent.as_posix()
        folder = "" if parent == "." else parent
        expected_folder = target_folders[rule.tag]
        deviations.extend(
            _evaluate(
                rel_path=note.rel_path,
                stem=relative.stem,
                folder=folder,
                size_bytes=note.size_bytes,
                rule=rule,
                expected_folder=expected_folder,
                calendar_date=note.calendar_date,
                fence_lines=note.fence_lines,
                note=note,
                archive=archive,
            )
        )
        if note.is_state_note:
            state_notes.append((note, rule.tag))
        governed_notes.append(note)
        if rule.tag in subject_rule_tags and _in_place(note, folder, expected_folder, archive):
            subject_folders.setdefault(rule.tag, []).append(note)
    for rule in organization.rules:
        folder_notes = subject_folders.get(rule.tag)
        if folder_notes:
            deviations.extend(
                _evaluate_subject_folder(
                    rule,
                    target_folders[rule.tag],
                    folder_notes,
                    organization,
                    archive,
                )
            )
    run_date = today if today is not None else utc_today()
    freshness: tuple[FreshnessEntry, ...] | None = None
    if freshness_days is not None:
        freshness = _freshness(
            state_notes,
            freshness_days=freshness_days,
            today=run_date,
        )
    type_freshness = (
        _type_freshness(governed_notes, organization, today=run_date) if freshness_by_type else None
    )
    series, name_clusters = _accumulation(
        notes,
        organization,
        series_min=series_min,
        cluster_min=cluster_min,
        folders=accumulation_folders,
        fold_case=accumulation_fold_case,
    )
    return OrganizationPlan(
        vault_root=str(vault_root.expanduser().resolve()),
        scope=scope,
        scanned=scanned,
        governed=governed,
        unmatched=unmatched,
        deviations=tuple(sorted(deviations, key=lambda item: item.sort_key)),
        skipped=tuple(sorted(skipped, key=lambda item: item.rel_path)),
        freshness_days=freshness_days,
        freshness=freshness,
        type_freshness=type_freshness,
        series_min=series_min,
        series=series,
        cluster_min=cluster_min,
        name_clusters=name_clusters,
    )


def _archive_policy(
    config: VaultConfig,
    organization: OrganizationConfig,
    effective_root: Path,
) -> _ArchivePolicy | None:
    """Build the archive inputs, probing the filesystem only when the key is set."""
    if organization.archive_subfolder is None:
        return None
    return _ArchivePolicy(
        pattern=organization.archive_subfolder,
        tags=config.archive_tags,
        fold_case=filesystem_folds_case(effective_root),
    )


def _on_disk_spelling(resolved_root: Path, rel_path: PurePosixPath) -> str:
    """Return the spelling the filesystem uses for a folder that exists.

    The live report derives its folders from ``Path.resolve()``, which on Windows
    returns the true on-disk case, while the projection took them verbatim from
    VAULT.yaml. A vault declaring ``_Memory`` over a directory named ``_memory``
    passes every scope check, because those casefold, and then the two reports
    disagree on every governed note: the projection reports WRONG_FOLDER for a
    note that is exactly where it belongs, the hashes can never match, and every
    apply on that vault ends in committed_report_mismatch after committing.

    A folder the batch has yet to create is canonicalized too: resolving corrects
    the case of every component that does exist and leaves the rest alone, which
    is the same answer the live report reaches for the same path.
    """
    try:
        candidate = (resolved_root / Path(*rel_path.parts)).resolve()
        return candidate.relative_to(resolved_root).as_posix()
    except (OSError, ValueError):
        return rel_path.as_posix()


def _snapshot_target_folders(
    vault_root: Path,
    config: VaultConfig,
    *,
    settings: Settings | None = None,
) -> tuple[str, OrganizationConfig, dict[str, str]]:
    """Validate rule folders lexically for an in-memory planner projection."""
    organization = config.organization
    if organization is None or not organization.rules or organization.scope is None:
        raise OrganizationConfigurationError("active organization rules require a scope")
    resolved_root = vault_root.expanduser().resolve()
    mem_root = (
        effective_memory_root(resolved_root, settings=settings) if settings is not None else None
    )
    effective_root = (
        mem_root
        if mem_root is not None and is_memory_root_rel_path(organization.scope)
        else resolved_root
    )
    fold_case = filesystem_folds_case(effective_root)
    scope = PurePosixPath(_on_disk_spelling(effective_root, PurePosixPath(organization.scope)))
    scope_key = _filesystem_parts(scope, fold_case=fold_case)
    targets: dict[str, str] = {}
    for rule in organization.rules:
        folder = PurePosixPath(_on_disk_spelling(effective_root, PurePosixPath(rule.folder)))
        folder_key = _filesystem_parts(folder, fold_case=fold_case)
        if folder_key[: len(scope_key)] != scope_key:
            raise OrganizationConfigurationError(
                "organization rule folder resolves outside organization scope "
                f"{organization.scope!r}: {rule.folder!r}"
            )
        targets[rule.tag] = folder.as_posix()
    return scope.as_posix(), organization, targets


def plan_organization_snapshot(
    vault_root: Path,
    config: VaultConfig,
    notes: Iterable[OrganizationNoteSnapshot],
    *,
    settings: Settings | None = None,
) -> OrganizationPlan:
    """Plan from content-free admitted-note metadata without filesystem copies."""
    organization = config.organization
    if organization is None or not organization.rules:
        return OrganizationPlan(
            vault_root=str(vault_root.expanduser().resolve()),
            scope=None,
            scanned=0,
            governed=0,
            unmatched=0,
            deviations=(),
            skipped=(),
        )
    scope, active, targets = _snapshot_target_folders(
        vault_root,
        config,
        settings=settings,
    )
    resolved_root = vault_root.expanduser().resolve()
    mem_root = (
        effective_memory_root(resolved_root, settings=settings) if settings is not None else None
    )
    effective_root = (
        mem_root if mem_root is not None and is_memory_root_rel_path(scope) else resolved_root
    )
    fold_case = filesystem_folds_case(effective_root)
    scope_key = _filesystem_parts(PurePosixPath(scope), fold_case=fold_case)
    materialized = tuple(notes)
    for note in materialized:
        relative = PurePosixPath(note.rel_path)
        relative_key = _filesystem_parts(relative, fold_case=fold_case)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or relative.suffix.casefold() != _NOTE_SUFFIX
            or relative_key[: len(scope_key)] != scope_key
            or len(relative_key) <= len(scope_key)
        ):
            raise OrganizationConfigurationError(
                f"snapshot note is outside organization scope: {note.rel_path!r}"
            )
        if note.size_bytes < 0:
            raise OrganizationConfigurationError(
                f"snapshot note has negative size: {note.rel_path!r}"
            )
    return _plan_snapshots(
        vault_root=vault_root,
        scope=scope,
        organization=active,
        target_folders=targets,
        notes=materialized,
        archive=_archive_policy(config, active, effective_root),
    )


def plan_organization(
    vault_root: Path,
    config: VaultConfig,
    *,
    settings: Settings | None = None,
    freshness_days: int | None = None,
    freshness_by_type: bool = False,
    series_min: int | None = None,
    cluster_min: int | None = None,
    accumulation_folders: Iterable[str] | None = None,
    today: date | None = None,
) -> OrganizationPlan:
    """Measure the gap between a vault and the organization intent it declares.

    A vault whose sidecar carries no ``organization`` block yields an empty plan
    without reading a single note, so the feature stays inert for every vault
    published before it existed.

    ``freshness_days`` adds the informative freshness list, measured against
    ``today`` (the UTC calendar date when omitted). A vault without rules still
    answers the option, with an empty list, so the JSON field is present
    whenever the caller asked for it. ``freshness_by_type`` does the same for
    every governed note, against the ``review_after_days`` of its own rule.

    ``series_min`` and ``cluster_min`` add the informative accumulation blocks:
    the runs of at least that many notes in one folder that differ only by a
    version or counter, or that share a leading name. ``accumulation_folders``
    restricts both to notes whose parent folder is exactly one of those.
    """
    organization = config.organization
    if organization is None or not organization.rules:
        return OrganizationPlan(
            vault_root=str(vault_root.expanduser().resolve()),
            scope=None,
            scanned=0,
            governed=0,
            unmatched=0,
            deviations=(),
            skipped=(),
            freshness_days=freshness_days,
            freshness=None if freshness_days is None else (),
            type_freshness=() if freshness_by_type else None,
            series_min=series_min,
            series=None if series_min is None else (),
            cluster_min=cluster_min,
            name_clusters=None if cluster_min is None else (),
        )

    context = _prepare_context(vault_root, config, settings or get_settings())
    unreadable: list[OrganizationNoteSnapshot] = []
    candidates = _discover_note_paths(context, unreadable)
    admitted_paths, skipped_snapshots = _authorize_note_paths_with_skips(candidates, context)
    snapshots: list[OrganizationNoteSnapshot] = [*unreadable, *skipped_snapshots]
    for path in admitted_paths:
        relative = path.relative_to(context.effective_root)
        rel_path = relative.as_posix()
        try:
            raw = path.read_text(encoding="utf-8")
            size_bytes = path.stat().st_size
        except (OSError, UnicodeDecodeError) as exc:
            snapshots.append(
                OrganizationNoteSnapshot(
                    rel_path=rel_path,
                    size_bytes=0,
                    tags=(),
                    calendar_date=None,
                    skipped_reason=type(exc).__name__,
                )
            )
            continue
        try:
            metadata, body = parse(raw)
        except (FrontmatterError, ValueError) as exc:
            snapshots.append(
                OrganizationNoteSnapshot(
                    rel_path=rel_path,
                    size_bytes=size_bytes,
                    tags=(),
                    calendar_date=None,
                    skipped_reason=str(exc),
                )
            )
            continue
        snapshots.append(snapshot_note(rel_path, size_bytes, metadata, body))
    requested_folders = None if accumulation_folders is None else tuple(accumulation_folders)
    # The filesystem probe is only needed to compare requested folders.
    fold_case = bool(requested_folders) and filesystem_folds_case(context.effective_root)
    return _plan_snapshots(
        vault_root=context.vault_root,
        scope=context.scope_rel_path,
        organization=organization,
        target_folders=context.target_folders,
        notes=snapshots,
        freshness_days=freshness_days,
        freshness_by_type=freshness_by_type,
        series_min=series_min,
        cluster_min=cluster_min,
        accumulation_folders=requested_folders,
        accumulation_fold_case=fold_case,
        today=today,
        archive=_archive_policy(config, organization, context.effective_root),
    )
