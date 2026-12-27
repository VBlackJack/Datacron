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
"""Knowledge-graph topology and wikilink integrity diagnostics across vaults."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from datacron.core.config import SIDECAR_DIR_NAME, Settings, get_settings
from datacron.core.models import ChunkType
from datacron.core.paths import (
    effective_extra_read_vaults,
    effective_memory_root,
    is_memory_rel_path,
)
from datacron.core.scope import NoteAdmissionPolicy
from datacron.core.vault import (
    MIGRATED_ULID_SIDECAR_FILENAME,
    ULID_SIDECAR_FILENAME,
    IdentitySidecarError,
    build_configured_reader,
    collect_unreadable_notes,
)
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.wikilinks import (
    OpenFence,
    extract_wikilink_targets,
    open_fence_after,
)

if TYPE_CHECKING:
    from datacron.core.models import Note
    from datacron.core.protocols import VaultReader

__all__ = [
    "DEFAULT_HUB_LIMIT",
    "BrokenWikilink",
    "CrossVaultLink",
    "GraphHealthReport",
    "HubNote",
    "OrphanNote",
    "analyze_graph_health",
    "analyze_vault_graph",
    "describe_identity_failure",
    "identity_file_rel_path",
    "is_identity_file_failure",
]

DEFAULT_HUB_LIMIT: Final[int] = 10
_JOURNAL_PREFIX: Final[str] = "_memory/journal/"
_ARCHIVE_PREFIX: Final[str] = "_memory/archive/"
_INIT_REL_PATH: Final[str] = "_memory/INIT.md"


@dataclass(frozen=True, slots=True)
class BrokenWikilink:
    """An outgoing wikilink whose target does not resolve to any live note."""

    source_note_id: str
    source_rel_path: str
    source_vault: str
    target_alias: str
    section_title: str | None = None


@dataclass(frozen=True, slots=True)
class OrphanNote:
    """A non-journal note with zero incoming and zero outgoing wikilinks."""

    note_id: str
    rel_path: str
    title: str
    source_vault: str


@dataclass(frozen=True, slots=True)
class HubNote:
    """A high-centrality note ranked by incoming and outgoing wikilink degree."""

    note_id: str
    rel_path: str
    title: str
    source_vault: str
    incoming_count: int
    outgoing_count: int


@dataclass(frozen=True, slots=True)
class CrossVaultLink:
    """A wikilink connecting notes across distinct logical vault roots."""

    source_rel_path: str
    source_vault: str
    target_rel_path: str
    target_vault: str
    target_alias: str


@dataclass(frozen=True, slots=True)
class GraphHealthReport:
    """Complete link-integrity and topology snapshot for a Datacron vault."""

    total_notes: int
    total_links: int
    resolved_links: int
    broken_link_count: int
    orphan_note_count: int
    cross_vault_link_count: int
    broken_links: list[BrokenWikilink] = field(default_factory=list)
    orphan_notes: list[OrphanNote] = field(default_factory=list)
    hub_notes: list[HubNote] = field(default_factory=list)
    cross_vault_links: list[CrossVaultLink] = field(default_factory=list)
    unreadable_note_count: int = 0
    identity_error: str | None = None
    unverified_link_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the graph health report to a JSON-compatible dictionary."""
        return asdict(self)


def is_identity_file_failure(exc: BaseException) -> bool:
    """Say whether a note failed to load because of an identity file, not of itself."""
    if isinstance(exc, IdentitySidecarError):
        return True
    if not isinstance(exc, OSError) or exc.filename is None:
        return False
    return Path(exc.filename).name in (ULID_SIDECAR_FILENAME, MIGRATED_ULID_SIDECAR_FILENAME)


def identity_file_rel_path(exc: BaseException) -> str:
    """Name the identity file that failed, as a path inside the sidecar."""
    failed = str(exc.filename) if isinstance(exc, OSError) else str(exc)
    name = (
        MIGRATED_ULID_SIDECAR_FILENAME
        if MIGRATED_ULID_SIDECAR_FILENAME in failed
        else ULID_SIDECAR_FILENAME
    )
    return f"{SIDECAR_DIR_NAME}/{name}"


def describe_identity_failure(exc: BaseException, sidecar: Path) -> str:
    """Say which identity file failed and why, without the absolute path of the vault.

    The text goes into reports that are published or attached to a ticket, and the
    absolute path holds the account name of the person.
    """
    rel_path = identity_file_rel_path(exc)
    if isinstance(exc, OSError):
        reason = exc.strerror or type(exc).__name__
    else:
        reason = str(exc.__cause__ or exc)
    failed = sidecar.with_name(rel_path.rsplit("/", 1)[-1])
    return f"{rel_path}: {reason.replace(str(failed), rel_path)}"


async def _identity_failure(reader: VaultReader) -> str | None:
    """Return why the identity file failed, asking the identity store once."""
    store = getattr(reader, "id_store", None)
    if store is None:
        return None
    try:
        await store.snapshot()
    except (OSError, ValueError) as exc:
        if is_identity_file_failure(exc):
            return describe_identity_failure(exc, store.path)
    return None


def _link_key(text: str) -> str:
    """Fold a link target or a note path to the form in which the two are compared."""
    return text.strip().replace("\\", "/").lstrip("/").casefold().removesuffix(".md")


def _unreadable_link_keys(unreadable: Sequence[str]) -> frozenset[str]:
    """Return the paths and stems by which a link can name a note that was not read.

    A link by alias or title cannot be recognised, since both are inside the note:
    it stays reported as broken.
    """
    paths = [_link_key(rel_path) for rel_path in unreadable]
    return frozenset([*paths, *(path.rsplit("/", 1)[-1] for path in paths)])


async def _load_notes(
    reader: VaultReader, notes: Sequence[Note] | None
) -> tuple[list[Note], list[str]]:
    """Return the notes to analyze and the paths of those found but not readable."""
    if notes is None:
        with collect_unreadable_notes() as unreadable:
            listed = await reader.list_notes()
        return listed, unreadable
    # The caller read the notes itself; what it did not hand over was not readable.
    read = {note.rel_path for note in notes}
    return list(notes), [path for path in await reader.note_paths() if path not in read]


def _is_exempt_from_orphan_check(rel_path: str) -> bool:
    normalized = rel_path.replace("\\", "/")
    if normalized.casefold() == _INIT_REL_PATH.casefold():
        return True
    lower = normalized.casefold()
    return lower.startswith((_JOURNAL_PREFIX, _ARCHIVE_PREFIX))


def _vault_for_note(
    note: Note,
    *,
    has_dedicated_memory: bool,
    extra_prefixes: tuple[str, ...],
) -> str:
    rel = note.rel_path.strip().replace("\\", "/").lstrip("/")
    if is_memory_rel_path(rel):
        return "memory" if has_dedicated_memory else "docs"
    rel_folded = rel.casefold()
    for prefix in extra_prefixes:
        if rel_folded == prefix.casefold() or rel_folded.startswith(f"{prefix.casefold()}/"):
            return f"extra:{prefix}"
    return "docs"


def _resolve_topology_flags(
    reader: VaultReader,
    *,
    vault_root: Path | None = None,
    settings: Settings | None = None,
) -> tuple[bool, tuple[str, ...]]:
    reader_vault_root = getattr(reader, "vault_root", None) or getattr(reader, "_vault_root", None)
    resolved_root = (
        vault_root.expanduser().resolve()
        if vault_root is not None
        else (
            reader_vault_root.expanduser().resolve()
            if isinstance(reader_vault_root, Path)
            else None
        )
    )
    reader_mem = getattr(reader, "memory_root", None) or getattr(reader, "_memory_root", None)
    has_dedicated_memory = isinstance(reader_mem, Path) and (
        resolved_root is None or reader_mem.expanduser().resolve() != resolved_root
    )
    if not has_dedicated_memory and resolved_root is not None and settings is not None:
        has_dedicated_memory = effective_memory_root(resolved_root, settings=settings) is not None

    prefixes: dict[str, str] = {}
    reader_extras = getattr(reader, "_extra_read_vaults", None)
    if isinstance(reader_extras, dict):
        for prefix in reader_extras:
            cleaned = str(prefix).strip().strip("/")
            if cleaned:
                prefixes[cleaned.casefold()] = cleaned
    if resolved_root is not None and settings is not None:
        for prefix in effective_extra_read_vaults(resolved_root, settings=settings):
            cleaned = prefix.strip().strip("/")
            if cleaned and cleaned.casefold() not in prefixes:
                prefixes[cleaned.casefold()] = cleaned
    return has_dedicated_memory, tuple(prefixes.values())


def _extract_note_links(
    note: Note,
    chunker: MarkdownChunker,
) -> list[tuple[str, str | None]]:
    chunks = chunker.chunk(note)
    pairs: list[tuple[str, str | None]] = []
    open_fence: OpenFence | None = None
    for chunk in chunks:
        if chunk.chunk_type is ChunkType.CODE:
            continue
        targets = extract_wikilink_targets(
            chunk.content,
            chunk.chunk_type,
            open_fence=open_fence,
        )
        open_fence = open_fence_after(
            chunk.content,
            open_fence=open_fence,
        )
        for target in targets:
            cleaned = target.strip()
            if cleaned:
                pairs.append((cleaned, chunk.section_title))
    return pairs


async def _resolve_target(
    reader: VaultReader,
    notes_by_id: dict[str, Note],
    notes_by_folded_id: dict[str, str],
    alias_cache: dict[str, str | None],
    target: str,
) -> str | None:
    key = target.casefold()
    if key in alias_cache:
        return alias_cache[key]
    canonical_id = notes_by_folded_id.get(key)
    if canonical_id is not None:
        alias_cache[key] = canonical_id
        return canonical_id
    resolved = await reader.resolve_alias(target)
    if resolved is not None and resolved not in notes_by_id:
        resolved = None
    alias_cache[key] = resolved
    return resolved


def _rank_hubs(
    notes_by_id: dict[str, Note],
    incoming_counts: Counter[str],
    outgoing_counts: Counter[str],
    hub_limit: int,
    *,
    has_dedicated_memory: bool,
    extra_prefixes: tuple[str, ...],
) -> list[HubNote]:
    scored = [
        HubNote(
            note_id=note_id,
            rel_path=note.rel_path,
            title=note.title,
            source_vault=_vault_for_note(
                note,
                has_dedicated_memory=has_dedicated_memory,
                extra_prefixes=extra_prefixes,
            ),
            incoming_count=incoming_counts.get(note_id, 0),
            outgoing_count=outgoing_counts.get(note_id, 0),
        )
        for note_id, note in notes_by_id.items()
        if incoming_counts.get(note_id, 0) > 0 or outgoing_counts.get(note_id, 0) > 0
    ]
    scored.sort(key=lambda item: (-item.incoming_count, -item.outgoing_count, item.rel_path))
    return scored[: max(0, hub_limit)]


async def analyze_graph_health(
    reader_or_root: VaultReader | Path,
    *,
    chunker: MarkdownChunker | None = None,
    hub_limit: int = DEFAULT_HUB_LIMIT,
    settings: Settings | None = None,
    reader: VaultReader | None = None,
    admission_policy: NoteAdmissionPolicy | None = None,
    notes: Sequence[Note] | None = None,
) -> GraphHealthReport:
    """Compute broken links, orphan notes, hub notes, and cross-vault links."""
    resolved_root: Path | None = None
    active_settings = settings
    if isinstance(reader_or_root, Path):
        resolved_root = reader_or_root.expanduser().resolve()
        active_settings = settings or get_settings()
        active_reader: VaultReader = reader or build_configured_reader(
            resolved_root,
            read_only=True,
            settings=active_settings,
            admission_policy=admission_policy,
        )
        active_chunker = chunker or MarkdownChunker(max_tokens=active_settings.chunk_max_tokens)
    else:
        active_reader = reader or reader_or_root
        active_chunker = chunker or MarkdownChunker()

    has_dedicated_memory, extra_prefixes = _resolve_topology_flags(
        active_reader,
        vault_root=resolved_root,
        settings=active_settings,
    )

    note_list, unreadable = await _load_notes(active_reader, notes)
    identity_error = await _identity_failure(active_reader) if unreadable else None
    unreadable_keys = _unreadable_link_keys(unreadable)
    notes_by_id = {note.id: note for note in note_list}
    notes_by_folded_id = {note.id.casefold(): note.id for note in note_list}
    alias_cache: dict[str, str | None] = {}

    incoming_counts: Counter[str] = Counter()
    outgoing_counts: Counter[str] = Counter()
    total_outgoing_counts: Counter[str] = Counter()
    broken_links: list[BrokenWikilink] = []
    cross_vault_links: list[CrossVaultLink] = []
    total_links = 0
    resolved_links = 0
    unverified_links = 0

    for note in note_list:
        src_vault = _vault_for_note(
            note,
            has_dedicated_memory=has_dedicated_memory,
            extra_prefixes=extra_prefixes,
        )
        link_pairs = _extract_note_links(note, active_chunker)
        for target_alias, section_title in link_pairs:
            total_links += 1
            target_id = await _resolve_target(
                active_reader, notes_by_id, notes_by_folded_id, alias_cache, target_alias
            )
            if target_id is None:
                total_outgoing_counts[note.id] += 1
                if _link_key(target_alias) in unreadable_keys:
                    unverified_links += 1
                    continue
                broken_links.append(
                    BrokenWikilink(
                        source_note_id=note.id,
                        source_rel_path=note.rel_path,
                        source_vault=src_vault,
                        target_alias=target_alias,
                        section_title=section_title,
                    )
                )
                continue
            resolved_links += 1
            if target_id != note.id:
                total_outgoing_counts[note.id] += 1
                outgoing_counts[note.id] += 1
                incoming_counts[target_id] += 1
            target_note = notes_by_id[target_id]
            dst_vault = _vault_for_note(
                target_note,
                has_dedicated_memory=has_dedicated_memory,
                extra_prefixes=extra_prefixes,
            )
            if src_vault != dst_vault:
                cross_vault_links.append(
                    CrossVaultLink(
                        source_rel_path=note.rel_path,
                        source_vault=src_vault,
                        target_rel_path=target_note.rel_path,
                        target_vault=dst_vault,
                        target_alias=target_alias,
                    )
                )

    orphan_notes = [
        OrphanNote(
            note_id=note.id,
            rel_path=note.rel_path,
            title=note.title,
            source_vault=_vault_for_note(
                note,
                has_dedicated_memory=has_dedicated_memory,
                extra_prefixes=extra_prefixes,
            ),
        )
        for note in note_list
        if incoming_counts.get(note.id, 0) == 0
        and total_outgoing_counts.get(note.id, 0) == 0
        and not _is_exempt_from_orphan_check(note.rel_path)
    ]
    hub_notes = _rank_hubs(
        notes_by_id,
        incoming_counts,
        outgoing_counts,
        hub_limit,
        has_dedicated_memory=has_dedicated_memory,
        extra_prefixes=extra_prefixes,
    )

    return GraphHealthReport(
        total_notes=len(note_list),
        total_links=total_links,
        resolved_links=resolved_links,
        broken_link_count=len(broken_links),
        orphan_note_count=len(orphan_notes),
        cross_vault_link_count=len(cross_vault_links),
        broken_links=broken_links,
        orphan_notes=orphan_notes,
        hub_notes=hub_notes,
        cross_vault_links=cross_vault_links,
        unreadable_note_count=len(set(unreadable)),
        identity_error=identity_error,
        unverified_link_count=unverified_links,
    )


async def analyze_vault_graph(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    hub_limit: int = DEFAULT_HUB_LIMIT,
    admission_policy: NoteAdmissionPolicy | None = None,
    notes: Sequence[Note] | None = None,
) -> GraphHealthReport:
    """High-level helper that builds a configured reader and analyzes its graph."""
    return await analyze_graph_health(
        vault_root,
        settings=settings,
        hub_limit=hub_limit,
        admission_policy=admission_policy,
        notes=notes,
    )
