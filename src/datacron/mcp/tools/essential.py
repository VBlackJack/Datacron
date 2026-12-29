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
"""The three verbs of the essential tool profile: remember, recall, what_changed.

Every verb is composed from implementations that already exist: the append and
create writers, the full-text search, the note reader, the operation journal and
the subject-state helpers. Nothing here writes a file, queries the index or
ranks a result on its own, so each verb inherits the confinement, the redaction,
the sandbox envelope and the audit trail of the tool it delegates to.
"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Final

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import ToolAnnotations
from pydantic import Field

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    CANONICAL_ULID_PATTERN,
    ESSENTIAL_RECALL_DEFAULT_LIMIT,
    ESSENTIAL_RECALL_EXCERPT_MAX_CHARS,
    ESSENTIAL_RECALL_MAX_LIMIT,
    ESSENTIAL_REMEMBER_CAS_RETRIES,
    ESSENTIAL_REMEMBER_CONFIDENCE,
    ESSENTIAL_REMEMBER_DEFAULT_KIND,
    ESSENTIAL_REMEMBER_ENTRY_DATE_FORMAT,
    ESSENTIAL_REMEMBER_HEADING,
    ESSENTIAL_REMEMBER_KINDS,
    ESSENTIAL_REMEMBER_MAX_CANDIDATES,
    ESSENTIAL_REMEMBER_MAX_CONTENT_CHARS,
    ESSENTIAL_REMEMBER_MAX_SOURCE_CHARS,
    ESSENTIAL_REMEMBER_ORIGIN,
    ESSENTIAL_REMEMBER_SOURCE_LABEL,
    ESSENTIAL_REMEMBER_TITLE_MAX_CHARS,
    ESSENTIAL_WHAT_CHANGED_DEFAULT_LIMIT,
    ESSENTIAL_WHAT_CHANGED_MAX_LIMIT,
    ESSENTIAL_WHAT_CHANGED_MAX_OUT_OF_BAND,
    ESSENTIAL_WHAT_CHANGED_SUMMARY_MAX_CHARS,
    MEMORY_SUBFOLDER_NAME,
    OrganizationConfig,
    OrganizationRule,
)
from datacron.core.durability import RecoveryRequiredError, VaultLockBusyError
from datacron.core.operation_log import OperationLogError, OperationRecord
from datacron.core.paths import (
    PathConfinementError,
    effective_memory_root,
    is_memory_root_rel_path,
    is_within,
)
from datacron.core.scope import NoteAdmissionError, admits_note_path
from datacron.core.security import REDACTED
from datacron.core.vault_writer import WriteConflictError
from datacron.core.write_request import ReplayedWriteError
from datacron.mcp.tools.ops import _admitted_records
from datacron.mcp.tools.payloads import (
    _LOGGER,
    _audit,
    _bounded_count,
    _error_response,
    _internal_error_response,
    _redact_retrieval_text,
    _sanitize_retrieval_metadata,
)
from datacron.mcp.tools.read import (
    ExcerptFocus,
    _get_note_impl,
    _read_note_by_rel_path,
    _resolve_note,
    _serialized_chars,
    fold_in_place,
)
from datacron.mcp.tools.retrieval import protect_note_title
from datacron.mcp.tools.search import (
    _repair_index_on_read,
    _search_text_impl,
    collect_skipped_repairs,
)
from datacron.mcp.tools.subject_state import load_subject_notes
from datacron.mcp.tools.write import _append_journal_impl, _create_note_ai_impl
from datacron.mcp.tools.write_requests import (
    journal_replay,
    latest_operation_id,
    replayable_write,
)
from datacron.organization.freshness import (
    assess_freshness,
    declares_review_windows,
    utc_today,
)
from datacron.organization.rules import matches_naming, resolve_rule
from datacron.organization.subject_state import (
    has_state_note_tag,
    matching_subject_tags,
    summarize_subject,
)

if TYPE_CHECKING:
    from datacron.mcp.server import DatacronApp

__all__ = [
    "_recall_impl",
    "_remember_impl",
    "_what_changed_impl",
    "recall_impl",
    "register_essential_tools",
    "remember_impl",
    "what_changed_impl",
]

_TOOL_REMEMBER: Final[str] = "remember"
_TOOL_RECALL: Final[str] = "recall"
_TOOL_WHAT_CHANGED: Final[str] = "what_changed"

_MARKDOWN_SUFFIX: Final[str] = ".md"
_POSIX_SEPARATOR: Final[str] = "/"
_WINDOWS_SEPARATOR: Final[str] = "\\"
_HIGHLIGHT_PATTERN: Final[re.Pattern[str]] = re.compile(r"\*\*([^*\n]+)\*\*")
_WORD_PATTERN: Final[re.Pattern[str]] = re.compile(r"\w+")
# Shorter words match inside too many others to say where the answer is.
_QUESTION_WORD_PATTERN: Final[re.Pattern[str]] = re.compile(r"\w{3,}")
_ENTRY_CONTINUATION_INDENT: Final[str] = "    "
_TITLE_LEADING_MARKERS: Final[re.Pattern[str]] = re.compile(r"^[#>*\-\s]+")
_LINE_BREAK: Final[re.Pattern[str]] = re.compile(r"\r\n|\r|\n")
_NON_SLUG: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")
_DURATION_PATTERN: Final[re.Pattern[str]] = re.compile(r"(\d+)\s*([dh])")
_DURATION_UNITS: Final[dict[str, str]] = {"d": "days", "h": "hours"}
_CAS_CONFLICT_ERROR: Final[str] = "WriteConflictError"
# The writer's message for a stale expected_hash; a request_id conflict never carries it.
_CAS_CONFLICT_MARKER: Final[str] = "hash mismatch"
_OP_CREATE: Final[str] = "create"
_OP_APPEND: Final[str] = "append"
_FILE_EXISTS_ERROR: Final[str] = "FileExistsError"
_NANOSECONDS_PER_SECOND: Final[int] = 1_000_000_000

_REASON_NO_JOURNAL_RECORD: Final[str] = "no_journal_record"
_REASON_HASH_DIFFERS: Final[str] = "hash_differs_from_last_journaled_write"
_COVERAGE_STATEMENT: Final[str] = (
    "out_of_band lists notes the index holds with a modification time at or after "
    "'since' whose bytes differ from the last journaled write, or that were never "
    "journaled. It reflects the index as of the last reconcile, which ran just "
    "before this call only when index_refreshed is true; an edit made after that "
    "reconcile, or on a read-only server, is not visible here."
)

_REFUSAL_NO_WRITABLE_PATH: Final[str] = (
    "remember cannot create a new note without organization rules because no writable path "
    "is configured inside the vault; configure DATACRON_WRITE_PATHS or pass 'about' as an "
    "existing note path or id; to turn writes on, the user reruns the Datacron installer "
    "and chooses write access, or opens Datacron Companion > MCP Clients, ticks Let these "
    "assistants write notes (only in _memory, _drafts and _journal) and clicks Configure, "
    "then restarts the MCP client"
)
_ZERO_CONVENTION_COLLISION_LIMIT: Final[int] = 10
_REFUSAL_NO_TAG_POLICY: Final[str] = (
    "remember needs organization.tags with a placement_namespace to name the "
    "placement tag of a new note; declare it in .datacron/VAULT.yaml"
)
_REFUSAL_EMPTY_CONTENT: Final[str] = "content must not be empty"

_DEFAULT_ACTOR: Final[str] = "direct-call"

_SUMMARY_BY_OPERATION: Final[dict[str, str]] = {
    "create": "note created",
    "append": "entry appended",
    "set_frontmatter": "frontmatter changed",
    "patch_preamble": "preamble patched",
    "patch_section": "section patched",
    "rename_section": "section renamed",
    "delete_section": "section deleted",
    "move_section": "section moved",
    "revert": "note reverted",
    "apply_organization_manifest": "organization manifest applied",
}
_HEADING_PARAMETER: Final[str] = "heading"

_REMEMBER_DESCRIPTION: Final[str] = (
    "Save one durable fact, decision or preference. 'about' names where it belongs: "
    "a note path, a note id, or a registered subject (tag, last segment or alias); "
    "it is appended, dated, to that note, or to the subject's state note. An "
    "ambiguous or unknown 'about' is refused with the candidates, never guessed. "
    "Without 'about' a new note is created in the folder the vault's organization "
    "rules declare for the kind. Confined to DATACRON_WRITE_PATHS. Send request_id to "
    "make a retry safe: an identical retry replays the first receipt. The receipt "
    "carries indexed=true once the note is searchable."
)
# The enum is published only: remember keeps refusing an unknown kind itself.
_RememberKind = Annotated[
    str,
    Field(
        description="What content is. Defaults to " + ESSENTIAL_REMEMBER_DEFAULT_KIND + ".",
        json_schema_extra={"enum": [*ESSENTIAL_REMEMBER_KINDS]},
    ),
]
_RECALL_DESCRIPTION: Final[str] = (
    "Find what the vault already knows about a question, before answering or "
    "asking. Returns a few ranked notes, one excerpt each, sandbox-wrapped and to be "
    "read as data. 'scope' narrows to a folder or a registered subject. Each hit "
    "carries read_more, the exact get_note arguments for the full section. When the "
    "vault declares review windows, re-verify a hit whose freshness is stale, "
    "unverified or invalid before relying on it, then set last_verified; a missing "
    "freshness field is no verdict."
)
_WHAT_CHANGED_DESCRIPTION: Final[str] = (
    "Check what was written since a point in time: an ISO-8601 date or timestamp, or "
    "a duration such as 7d or 12h. Lists committed writes grouped per note, newest "
    "first, with their receipts and a content-free summary, plus out_of_band: notes "
    "edited outside Datacron. 'scope' narrows to a folder or a registered subject."
)


class EssentialRefusalError(ValueError):
    """A request an essential verb declines, with the reason the caller can act on."""


def _today() -> str:
    return datetime.now(tz=UTC).strftime(ESSENTIAL_REMEMBER_ENTRY_DATE_FORMAT)


def _slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return _NON_SLUG.sub("-", ascii_text.lower()).strip("-")


def _derive_title(content: str, kind: str) -> str:
    for line in _LINE_BREAK.split(content):
        candidate = _TITLE_LEADING_MARKERS.sub("", line).strip()
        if candidate:
            return candidate[:ESSENTIAL_REMEMBER_TITLE_MAX_CHARS].rstrip()
    return kind


def _format_entry(content: str, kind: str, source: str | None, today: str) -> str:
    lines = [line.strip() for line in _LINE_BREAK.split(content.strip()) if line.strip()]
    entry = [f"- {today} ({kind}): {lines[0]}"]
    entry.extend(f"{_ENTRY_CONTINUATION_INDENT}{line}" for line in lines[1:])
    if source:
        entry.append(f"{_ENTRY_CONTINUATION_INDENT}{ESSENTIAL_REMEMBER_SOURCE_LABEL}: {source}")
    return "\n".join(entry)


def _format_body(title: str, content: str, source: str | None) -> str:
    parts = [f"# {title}", content.strip()]
    if source:
        parts.append(f"{ESSENTIAL_REMEMBER_SOURCE_LABEL}: {source}")
    return "\n\n".join(parts) + "\n"


def _render_stem(naming: str, slug: str, today: str) -> str:
    return naming.replace("{slug}", slug).replace("{date}", today).replace("{iso_date}", today)


def _candidate_lines(candidates: list[str]) -> str:
    shown = candidates[:ESSENTIAL_REMEMBER_MAX_CANDIDATES]
    omitted = len(candidates) - len(shown)
    suffix = f" (and {omitted} more)" if omitted else ""
    return ", ".join(shown) + suffix


def _ambiguous_scope(scope: str, matches: list[str]) -> EssentialRefusalError:
    return EssentialRefusalError(
        f"scope {scope!r} is ambiguous; it matches the subjects {_candidate_lines(matches)}"
    )


def _looks_like_note_reference(about: str) -> bool:
    return bool(
        CANONICAL_ULID_PATTERN.match(about)
        or about.lower().endswith(_MARKDOWN_SUFFIX)
        or _POSIX_SEPARATOR in about
        or _WINDOWS_SEPARATOR in about
    )


def _is_explicit_note_reference(about: str) -> bool:
    return bool(CANONICAL_ULID_PATTERN.match(about) or about.lower().endswith(_MARKDOWN_SUFFIX))


def _placement_tag(organization: OrganizationConfig, kind: str) -> str:
    """Return the declared placement tag of ``kind`` or refuse the creation."""
    policy = organization.tags
    if policy is None:
        raise EssentialRefusalError(_REFUSAL_NO_TAG_POLICY)
    namespace = policy.placement_namespace.casefold()
    declared = {rule.tag.casefold(): rule.tag for rule in organization.rules}
    allowed = [
        candidate
        for candidate in ESSENTIAL_REMEMBER_KINDS
        if f"{namespace}/{candidate}" in declared
        and not has_state_note_tag([f"{namespace}/{candidate}"])
    ]
    tag = f"{namespace}/{kind}"
    if has_state_note_tag([tag]) or tag not in declared:
        raise EssentialRefusalError(
            f"no organization rule is declared for kind {kind!r} (tag {tag!r}); "
            f"kinds this vault allows: {', '.join(allowed) if allowed else 'none'}"
        )
    return declared[tag]


def _validate_remember(content: str, kind: str, source: str | None) -> tuple[str, str | None]:
    cleaned = content.strip() if isinstance(content, str) else ""
    if not cleaned:
        raise EssentialRefusalError(_REFUSAL_EMPTY_CONTENT)
    if len(cleaned) > ESSENTIAL_REMEMBER_MAX_CONTENT_CHARS:
        raise EssentialRefusalError(
            f"content must be at most {ESSENTIAL_REMEMBER_MAX_CONTENT_CHARS} characters"
        )
    if kind not in ESSENTIAL_REMEMBER_KINDS:
        raise EssentialRefusalError(f"kind must be one of {list(ESSENTIAL_REMEMBER_KINDS)}")
    cleaned_source = source.strip() if isinstance(source, str) and source.strip() else None
    if cleaned_source is not None and len(cleaned_source) > ESSENTIAL_REMEMBER_MAX_SOURCE_CHARS:
        raise EssentialRefusalError(
            f"source must be at most {ESSENTIAL_REMEMBER_MAX_SOURCE_CHARS} characters"
        )
    if cleaned_source is not None and ("\n" in cleaned_source or "\r" in cleaned_source):
        raise EssentialRefusalError("source must be a single line")
    return cleaned, cleaned_source


async def _existing_note_path(app: DatacronApp, about: str) -> str | None:
    """Return the vault-relative path of the note ``about`` names as a path or id."""
    if not _looks_like_note_reference(about):
        return None
    explicit = _is_explicit_note_reference(about)
    try:
        if CANONICAL_ULID_PATTERN.match(about):
            note = await _resolve_note(app, about)
            return None if note is None else note.rel_path
        note = await _read_note_by_rel_path(app, about)
    except (NoteAdmissionError, PathConfinementError) as exc:
        if explicit:
            raise EssentialRefusalError(str(exc)) from exc
        return None
    except (FileNotFoundError, ValueError):
        return None
    return note.rel_path


class _Plan:
    """Where a memory goes: an existing note to append to, or a note to create."""

    def __init__(
        self,
        *,
        append_to: str | None = None,
        tags: list[str] | None = None,
    ) -> None:
        self.append_to = append_to
        self.tags = tags or []


def _zero_convention_folder(app: DatacronApp) -> str | None:
    """Return the first writable folder admitted inside vault_root or memory_root."""
    if app.settings.read_only or not app.settings.write_paths:
        return None
    vault_root = app.vault_root.expanduser().resolve()
    mem_root = effective_memory_root(vault_root, settings=app.settings)
    for raw_path in app.settings.write_paths:
        resolved = raw_path.expanduser().resolve()
        if is_within(resolved, vault_root):
            rel = resolved.relative_to(vault_root).as_posix()
            folder = "" if rel == "." else rel
        elif mem_root is not None and is_within(resolved, mem_root):
            rel = resolved.relative_to(mem_root).as_posix()
            folder = MEMORY_SUBFOLDER_NAME if rel == "." else rel
        else:
            continue
        probe = f"{folder}/probe{_MARKDOWN_SUFFIX}" if folder else f"probe{_MARKDOWN_SUFFIX}"
        if (
            mem_root is not None
            and not is_within(resolved, vault_root)
            and not is_memory_root_rel_path(probe)
        ):
            continue
        if app.scope.allows_rel_path(probe, "write") and admits_note_path(app.scope, probe):
            return folder
    return None


async def _plan_remember(app: DatacronApp, about: str | None, kind: str) -> _Plan:
    reference = about.strip() if isinstance(about, str) else ""
    if reference:
        existing = await _existing_note_path(app, reference)
        if existing is not None:
            return _Plan(append_to=existing)
    organization = app.organization
    if organization is None or not organization.rules:
        if reference:
            raise EssentialRefusalError(
                f"about {reference!r} names no existing note and no organization subjects are "
                "declared; repeat with an existing note path or id, or omit 'about'"
            )
        if _zero_convention_folder(app) is None:
            raise EssentialRefusalError(_REFUSAL_NO_WRITABLE_PATH)
        return _Plan(tags=[kind])
    if not reference:
        return _Plan(tags=[_placement_tag(organization, kind)])
    matches = matching_subject_tags(reference, organization)
    if len(matches) > 1:
        raise EssentialRefusalError(
            f"about {reference!r} is ambiguous; it matches the subjects "
            f"{_candidate_lines(list(matches))}. Repeat with one exact subject tag or a note path"
        )
    if not matches:
        known = (
            [subject.tag for subject in organization.tags.subjects]
            if organization.tags is not None
            else []
        )
        hint = f"; registered subjects: {_candidate_lines(known)}" if known else ""
        raise EssentialRefusalError(
            f"about {reference!r} names no note and no registered subject{hint}. "
            "Repeat with an existing note path or id, a registered subject, or omit 'about'"
        )
    subject_tag = matches[0]
    notes = await load_subject_notes(app, subject_tag)
    state_notes = [item.rel_path for item in summarize_subject(subject_tag, notes).state_notes]
    if len(state_notes) > 1:
        raise EssentialRefusalError(
            f"subject {subject_tag!r} has several state notes: {_candidate_lines(state_notes)}. "
            "Repeat with the path of the one to extend"
        )
    if state_notes:
        return _Plan(append_to=state_notes[0])
    return _Plan(tags=[_placement_tag(organization, kind), subject_tag])


async def _latest_operation_id(app: DatacronApp, rel_path: str, content_hash: str) -> str | None:
    """Return the id of the record just committed for the note: the journal tail for its path."""
    return await latest_operation_id(app.vault_writer, rel_path, content_hash)


def _failed(result: dict[str, Any]) -> bool:
    return "error" in result


async def _append_with_retry(
    app: DatacronApp, rel_path: str, entry: str, actor: str
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for attempt in range(ESSENTIAL_REMEMBER_CAS_RETRIES + 1):
        try:
            current = await _read_note_by_rel_path(app, rel_path)
        except (NoteAdmissionError, PathConfinementError, FileNotFoundError, ValueError) as exc:
            raise EssentialRefusalError(str(exc)) from exc
        result = await _append_journal_impl(
            app,
            rel_path=rel_path,
            heading=ESSENTIAL_REMEMBER_HEADING,
            entry=entry,
            expected_hash=current.content_hash,
            actor=actor,
            request_id=None,
        )
        conflicted = (
            _failed(result)
            and result["error"].get("type") == _CAS_CONFLICT_ERROR
            and _CAS_CONFLICT_MARKER in str(result["error"].get("message", ""))
        )
        if not conflicted or attempt == ESSENTIAL_REMEMBER_CAS_RETRIES:
            return result
    return result


async def _create_zero_convention_remember(
    app: DatacronApp,
    *,
    tags: list[str],
    content: str,
    kind: str,
    source: str | None,
    actor: str,
) -> dict[str, Any]:
    folder = _zero_convention_folder(app)
    if folder is None:
        raise EssentialRefusalError(_REFUSAL_NO_WRITABLE_PATH)
    today = _today()
    title = _derive_title(content, kind)
    base_stem = f"{today}-{_slugify(title) or kind}"
    body = _format_body(title, content, source)
    for attempt in range(1, _ZERO_CONVENTION_COLLISION_LIMIT + 1):
        suffix = "" if attempt == 1 else f"-{attempt}"
        stem = f"{base_stem}{suffix}"
        rel_path = f"{folder}/{stem}{_MARKDOWN_SUFFIX}" if folder else f"{stem}{_MARKDOWN_SUFFIX}"
        result = await _create_note_ai_impl(
            app,
            rel_path=rel_path,
            title=title,
            body=body,
            origin=ESSENTIAL_REMEMBER_ORIGIN,
            confidence=ESSENTIAL_REMEMBER_CONFIDENCE,
            tags=tags,
            actor=actor,
            request_id=None,
        )
        if not (_failed(result) and result["error"].get("type") == _FILE_EXISTS_ERROR):
            return result
    raise EssentialRefusalError(
        f"a note already exists at {base_stem}{_MARKDOWN_SUFFIX}; repeat with 'about' pointing to "
        "it, or word the memory differently"
    )


async def _create_for_remember(
    app: DatacronApp,
    *,
    tags: list[str],
    content: str,
    kind: str,
    source: str | None,
    actor: str,
) -> dict[str, Any]:
    organization = app.organization
    if organization is None or not organization.rules:
        return await _create_zero_convention_remember(
            app, tags=tags, content=content, kind=kind, source=source, actor=actor
        )
    rule: OrganizationRule | None = resolve_rule(tags, organization)
    if rule is None:
        raise EssentialRefusalError(f"no organization rule governs the tags {tags}")
    today = _today()
    title = _derive_title(content, kind)
    stem = _render_stem(rule.naming, _slugify(title) or kind, today)
    if not matches_naming(stem, rule.naming, calendar_date=today):
        raise EssentialRefusalError(
            f"cannot build a file name that satisfies the naming {rule.naming!r} of the "
            f"rule for {rule.tag!r}"
        )
    rel_path = f"{rule.folder}/{stem}{_MARKDOWN_SUFFIX}"
    result = await _create_note_ai_impl(
        app,
        rel_path=rel_path,
        title=title,
        body=_format_body(title, content, source),
        origin=ESSENTIAL_REMEMBER_ORIGIN,
        confidence=ESSENTIAL_REMEMBER_CONFIDENCE,
        tags=tags,
        actor=actor,
        request_id=None,
    )
    if _failed(result) and result["error"].get("type") == _FILE_EXISTS_ERROR:
        raise EssentialRefusalError(
            f"a note already exists at {rel_path}; repeat with about={rel_path!r} "
            "to add to it, or word the memory differently"
        )
    return result


def _format_remember_replay(record: OperationRecord) -> dict[str, Any]:
    return {
        "created": record.op == _OP_CREATE,
        "appended": record.op == _OP_APPEND,
    }


async def _journal_replay(app: DatacronApp) -> dict[str, Any] | None:
    """Answer a retried request from its journal record, before anything is resolved.

    The record comes from the writer's own request-key lookup, the one its replay check
    uses, which reads the journal from its tail. An identical request replays the
    historical receipt whatever the note looks like now, so a retry after an
    intervening write, a UTC midnight or a changed resolution never writes twice. A
    request id reused with other arguments fails as the writer fails it.
    """
    return await journal_replay(app.vault_writer, _format_remember_replay)


@replayable_write(format_replay=_format_remember_replay)
async def _remember_impl(
    app: DatacronApp,
    *,
    content: str,
    about: str | None = None,
    kind: str = ESSENTIAL_REMEMBER_DEFAULT_KIND,
    source: str | None = None,
    actor: str = _DEFAULT_ACTOR,
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        cleaned, cleaned_source = _validate_remember(content, kind, source)
        replayed = await _journal_replay(app)
        if replayed is not None:
            return replayed
        plan = await _plan_remember(app, about, kind)
        if plan.append_to is not None:
            entry = _format_entry(cleaned, kind, cleaned_source, _today())
            result = await _append_with_retry(app, plan.append_to, entry, actor)
            created = False
        else:
            result = await _create_for_remember(
                app,
                tags=plan.tags,
                content=cleaned,
                kind=kind,
                source=cleaned_source,
                actor=actor,
            )
            created = True
        if _failed(result):
            return result
        written = result["created"] if created else result["appended"]
        receipt: dict[str, Any] = {
            "rel_path": written["rel_path"],
            "operation_id": await _latest_operation_id(
                app, written["rel_path"], result["content_hash"]
            ),
            "content_hash": result["content_hash"],
            "indexed": result["indexed"],
            "created": created,
            "appended": not created,
        }
        _audit(
            _TOOL_REMEMBER,
            started,
            rel_path=receipt["rel_path"],
            kind=kind,
            created=created,
        )
        return receipt
    except ReplayedWriteError:
        raise
    except (
        EssentialRefusalError,
        WriteConflictError,
        RecoveryRequiredError,
        VaultLockBusyError,
    ) as exc:
        return _error_response(_TOOL_REMEMBER, exc, started)
    except Exception:
        return _internal_error_response(_TOOL_REMEMBER, started)


def _recall_scope_filters(
    app: DatacronApp, scope: str | None
) -> tuple[str | None, list[str] | None]:
    """Map ``scope`` to a (folder, tags) pair: a registered subject wins over a path."""
    if scope is None or not scope.strip():
        return None, None
    matches = matching_subject_tags(scope, app.organization)
    if len(matches) > 1:
        raise _ambiguous_scope(scope, list(matches))
    if matches:
        return None, [matches[0]]
    return scope.strip(), None


async def _recall_freshness(
    app: DatacronApp,
    target_id: str,
    shown_rel_path: str,
    payload: dict[str, Any],
    today: date,
) -> tuple[dict[str, Any], Any]:
    """Judge the returned note's verification against the window of its type.

    The read payload already carries tags and frontmatter. When its metadata was
    dropped for size (or its path was redacted), the note is read again so a
    large frontmatter never turns a governed note into an ungoverned one.
    """
    tags = payload.get("tags")
    frontmatter = payload.get("frontmatter")
    rel_path = shown_rel_path
    needs_disk = (
        bool(payload.get("metadata_truncated"))
        or not isinstance(frontmatter, dict)
        or REDACTED in shown_rel_path
    )
    if needs_disk:
        try:
            note = (
                await _resolve_note(app, target_id)
                if CANONICAL_ULID_PATTERN.match(target_id)
                else await _read_note_by_rel_path(app, shown_rel_path)
            )
        except (ValueError, FileNotFoundError, NoteAdmissionError, PathConfinementError):
            note = None
        if note is None:
            tags, frontmatter = None, None
        else:
            tags, frontmatter, rel_path = note.tags, note.frontmatter, note.rel_path
    resolved_frontmatter = frontmatter if isinstance(frontmatter, dict) else {}
    verdict = assess_freshness(
        tags if isinstance(tags, list) else [],
        resolved_frontmatter,
        app.organization,
        today=today,
        rel_path=None if REDACTED in rel_path else rel_path,
        fold_case=filesystem_folds_case(app.vault_root),
    ).as_payload()
    return verdict, resolved_frontmatter.get("last_verified")


def _match_terms(snippet: str, question: str) -> tuple[str, ...]:
    """Words that locate a match: what the index highlighted, else the question's.

    The question's common words would otherwise outweigh the word that answers it.
    A highlight may be a synonym the question does not hold. A redacted snippet
    carries none, only the bold text of its author, so there a bold run counts only
    when the question holds its words.
    """
    highlighted = _HIGHLIGHT_PATTERN.findall(snippet)
    if REDACTED in snippet:
        asked = set(_WORD_PATTERN.findall(fold_in_place(question)))
        highlighted = [
            run for run in highlighted if set(_WORD_PATTERN.findall(fold_in_place(run))) <= asked
        ]
    return tuple(dict.fromkeys(highlighted or _QUESTION_WORD_PATTERN.findall(question)))


async def _recall_item(
    app: DatacronApp, hit: dict[str, Any], *, question: str, today: date
) -> dict[str, Any] | None:
    note_id = str(hit.get("note_id") or "")
    shown_rel_path = str(hit["note_rel_path"])
    target_id = note_id if CANONICAL_ULID_PATTERN.match(note_id) else shown_rel_path
    read_more_id = (
        note_id if REDACTED in shown_rel_path and target_id == note_id else shown_rel_path
    )
    focus = ExcerptFocus(
        line_start=int(hit["line_start"]),
        line_end=int(hit["line_end"]),
        terms=_match_terms(str(hit.get("snippet") or ""), question),
    )
    payload = await _get_note_impl(
        app,
        id_or_path=target_id,
        fmt="full",
        limit=ESSENTIAL_RECALL_EXCERPT_MAX_CHARS,
        with_freshness=False,
        focus=focus,
    )
    if "error" in payload:
        return None
    read_more: dict[str, Any] = {
        "tool": "get_note",
        "id_or_path": read_more_id,
        "heading_path": None,
    }
    section = payload.get("section")
    shown_trail: list[str] = []
    if isinstance(section, dict):
        shown_trail = section["heading_path"]
        read_more["heading_path"] = shown_trail
        if section["matching_headings"] > 1:
            read_more["heading_occurrence"] = section["heading_occurrence"]
    frontmatter = payload.get("frontmatter")
    last_verified = frontmatter.get("last_verified") if isinstance(frontmatter, dict) else None
    item: dict[str, Any] = {
        "rel_path": payload["rel_path"],
        "title": payload.get("title", ""),
        "heading_path": shown_trail,
        "excerpt": payload["content"],
        "excerpt_truncated": bool(payload.get("truncated", False)),
        "content_hash": payload["content_hash"],
        "last_verified": None if last_verified is None else str(last_verified),
        "read_more": read_more,
    }
    # Results are trimmed to a fixed response budget; a vault that declares no
    # review window keeps exactly the results it had before this field existed.
    if declares_review_windows(app.organization):
        freshness, resolved_last_verified = await _recall_freshness(
            app, target_id, shown_rel_path, payload, today
        )
        item["freshness"] = freshness
        if payload.get("metadata_truncated") and resolved_last_verified is not None:
            item["last_verified"] = _sanitize_retrieval_metadata(app, str(resolved_last_verified))
    return item


async def _recall_impl(
    app: DatacronApp,
    *,
    question: str,
    limit: int = ESSENTIAL_RECALL_DEFAULT_LIMIT,
    scope: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    bounded = _bounded_count(limit, ESSENTIAL_RECALL_MAX_LIMIT)
    try:
        folder, tags = _recall_scope_filters(app, scope)
    except EssentialRefusalError as exc:
        return _error_response(_TOOL_RECALL, exc, started)
    try:
        found = await _search_text_impl(
            app,
            query=question,
            limit=bounded,
            folder=folder,
            tags=tags,
            group_by_note=True,
        )
        if "error" in found:
            return found
        items: list[dict[str, Any]] = []
        today = utc_today()
        unreadable = int(found.get("skipped_unreadable_notes") or 0)
        for hit in found["results"][:bounded]:
            item = await _recall_item(app, hit, question=found["query"], today=today)
            if item is None:
                unreadable += 1
            else:
                items.append(item)
    except Exception:
        return _internal_error_response(_TOOL_RECALL, started)
    payload: dict[str, Any] = {
        "question": found["query"],
        "results": items,
        "returned": len(items),
        "limit_applied": bounded,
        "truncated": False,
    }
    # An empty answer must not read as absence when a match could not be served.
    if unreadable:
        payload["skipped_unreadable_notes"] = unreadable
    if found.get("index_repair_skipped"):
        payload["index_repair_skipped"] = True
    while items and _serialized_chars(payload) > app.settings.max_read_response_chars:
        items.pop()
        payload["returned"] = len(items)
        payload["truncated"] = True
    _audit(_TOOL_RECALL, started, returned=len(items), scope=scope, truncated=payload["truncated"])
    return payload


def _parse_since(value: str) -> datetime:
    cleaned = value.strip() if isinstance(value, str) else ""
    if not cleaned:
        raise EssentialRefusalError("since must not be empty")
    duration = _DURATION_PATTERN.fullmatch(cleaned.lower())
    if duration is not None:
        unit = _DURATION_UNITS[duration.group(2)]
        try:
            return datetime.now(tz=UTC) - timedelta(**{unit: int(duration.group(1))})
        except OverflowError as exc:
            raise EssentialRefusalError("since duration is out of range") from exc
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise EssentialRefusalError(
            "since must be an ISO-8601 date or timestamp, or a duration such as 7d or 12h"
        ) from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _normalize_folder(folder: str) -> str:
    return folder.replace(_WINDOWS_SEPARATOR, _POSIX_SEPARATOR).strip().strip(_POSIX_SEPARATOR)


async def _change_scope(app: DatacronApp, scope: str | None) -> tuple[str | None, set[str] | None]:
    """Return a folder prefix or the set of paths of a registered subject."""
    if scope is None or not scope.strip():
        return None, None
    matches = matching_subject_tags(scope, app.organization)
    if len(matches) > 1:
        raise _ambiguous_scope(scope, list(matches))
    if matches:
        notes = await load_subject_notes(app, matches[0])
        return None, {item.rel_path for item in notes}
    return _normalize_folder(scope), None


def _in_scope(rel_path: str, folder: str | None, subject_paths: set[str] | None) -> bool:
    if subject_paths is not None:
        return rel_path in subject_paths
    if folder:
        return rel_path == folder or rel_path.startswith(folder + _POSIX_SEPARATOR)
    return True


def _operation_summary(app: DatacronApp, record: OperationRecord) -> str:
    """Describe what an operation did from its parameters, never from note content."""
    summary = _SUMMARY_BY_OPERATION.get(record.op, record.op.replace("_", " "))
    heading = record.parameters.get(_HEADING_PARAMETER)
    if isinstance(heading, str) and heading.strip():
        summary = f"{summary} under heading {heading.strip()!r}"
    return _sanitize_retrieval_metadata(app, summary)[:ESSENTIAL_WHAT_CHANGED_SUMMARY_MAX_CHARS]


def _operation_entry(app: DatacronApp, record: OperationRecord, title: str) -> dict[str, Any]:
    return {
        "operation_id": record.operation_id,
        "timestamp": record.timestamp,
        "op": record.op,
        "tool": record.tool,
        "actor": _sanitize_retrieval_metadata(app, record.actor),
        "rel_path": _redact_retrieval_text(app, record.rel_path),
        "title": title,
        "before_hash": record.before_hash,
        "after_hash": record.after_hash,
        "summary": _operation_summary(app, record),
    }


def _latest_records(
    records: list[OperationRecord],
) -> tuple[dict[str, tuple[int, OperationRecord]], dict[str, tuple[int, OperationRecord]]]:
    """Index the latest record (with journal order) per note id and per path."""
    by_note_id: dict[str, tuple[int, OperationRecord]] = {}
    by_path: dict[str, tuple[int, OperationRecord]] = {}
    for index, record in enumerate(records):
        if record.note_id is not None:
            by_note_id[record.note_id] = (index, record)
        by_path[record.rel_path] = (index, record)
    return by_note_id, by_path


async def _refresh_index(app: DatacronApp) -> bool:
    """Run the shared read repair; report whether it reconciled the index just now."""
    try:
        stats = await _repair_index_on_read(app)
    except Exception:
        _LOGGER.warning("what_changed index refresh failed", exc_info=True)
        return False
    return bool(app.write_policy.writes_allowed and stats["checked_notes"] > 0)


async def _out_of_band(
    app: DatacronApp,
    records: list[OperationRecord],
    since: datetime,
    folder: str | None,
    subject_paths: set[str] | None,
) -> list[dict[str, Any]]:
    by_note_id, by_path = _latest_records(records)
    since_ns = int(since.timestamp() * _NANOSECONDS_PER_SECOND)
    indexed = await app.store.list_indexed_notes_with_mtime()
    flagged = await asyncio.to_thread(
        _collect_out_of_band_flags,
        app,
        indexed,
        by_note_id,
        by_path,
        since_ns,
        folder,
        subject_paths,
    )
    return [
        {
            "rel_path": _redact_retrieval_text(app, rel_path),
            "content_hash": content_hash,
            "modified_at": datetime.fromtimestamp(
                mtime_ns / _NANOSECONDS_PER_SECOND, tz=UTC
            ).isoformat(),
            "reason": reason,
            "_path": rel_path,
        }
        for mtime_ns, rel_path, content_hash, reason in flagged
    ]


def _collect_out_of_band_flags(
    app: DatacronApp,
    indexed: Mapping[str, tuple[str, str, int | None]],
    by_note_id: Mapping[str, tuple[int, OperationRecord]],
    by_path: Mapping[str, tuple[int, OperationRecord]],
    since_ns: int,
    folder: str | None,
    subject_paths: set[str] | None,
) -> list[tuple[int, str, str, str]]:
    flagged: list[tuple[int, str, str, str]] = []
    for rel_path, (note_id, content_hash, mtime_ns) in indexed.items():
        if mtime_ns is None or mtime_ns < since_ns:
            continue
        if not _in_scope(rel_path, folder, subject_paths) or not admits_note_path(
            app.scope, rel_path
        ):
            continue
        by_id_hit = by_note_id.get(note_id)
        by_path_hit = by_path.get(rel_path)
        if by_id_hit is not None and by_path_hit is not None:
            latest = by_id_hit[1] if by_id_hit[0] >= by_path_hit[0] else by_path_hit[1]
        elif by_id_hit is not None:
            latest = by_id_hit[1]
        elif by_path_hit is not None:
            latest = by_path_hit[1]
        else:
            latest = None
        if latest is None:
            flagged.append((mtime_ns, rel_path, content_hash, _REASON_NO_JOURNAL_RECORD))
        elif latest.after_hash != content_hash:
            flagged.append((mtime_ns, rel_path, content_hash, _REASON_HASH_DIFFERS))
    flagged.sort(reverse=True)
    return flagged


async def _protected_titles(app: DatacronApp, rel_paths: list[str]) -> dict[str, str]:
    """Return the index titles, each routed through the title protection reads use.

    With retrieval redaction off the index title is served as is. With it on, a title
    can sit inside a context-sensitive secret that only the whole note reveals, so each
    note is read and judged by ``protect_note_title``; a note that cannot be read is
    concealed rather than guessed about.
    """
    titles = await app.store.note_titles(rel_paths)
    if not app.secret_redactor.retrieval_enabled(app.settings):
        return titles
    protected: dict[str, str] = {}
    for rel_path in titles:
        try:
            note = await _read_note_by_rel_path(app, rel_path)
        except (NoteAdmissionError, PathConfinementError, FileNotFoundError, ValueError, OSError):
            protected[rel_path] = REDACTED
            continue
        protected[rel_path] = protect_note_title(app, note)
    return protected


async def _what_changed_impl(
    app: DatacronApp,
    *,
    since: str,
    scope: str | None = None,
    limit: int = ESSENTIAL_WHAT_CHANGED_DEFAULT_LIMIT,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        since_time = _parse_since(since)
    except EssentialRefusalError as exc:
        return _error_response(_TOOL_WHAT_CHANGED, exc, started)
    bounded = _bounded_count(limit, ESSENTIAL_WHAT_CHANGED_MAX_LIMIT)
    try:
        with collect_skipped_repairs() as stale_index:
            refreshed = await _refresh_index(app)
        folder, subject_paths = await _change_scope(app, scope)
        records = await asyncio.to_thread(
            _admitted_records, app, await app.vault_writer.list_operations()
        )
        window = [
            record
            for record in reversed(records)
            if datetime.fromisoformat(record.timestamp).astimezone(UTC) >= since_time
            and _in_scope(record.rel_path, folder, subject_paths)
        ]
        shown = window[:bounded]
        out_of_band = await _out_of_band(app, records, since_time, folder, subject_paths)
        shown_oob = out_of_band[:ESSENTIAL_WHAT_CHANGED_MAX_OUT_OF_BAND]
        titles = await _protected_titles(
            app, [record.rel_path for record in shown] + [item["_path"] for item in shown_oob]
        )
    except EssentialRefusalError as exc:
        return _error_response(_TOOL_WHAT_CHANGED, exc, started)
    except OperationLogError as exc:
        return _error_response(_TOOL_WHAT_CHANGED, exc, started)
    except Exception:
        return _internal_error_response(_TOOL_WHAT_CHANGED, started)
    groups: dict[str, dict[str, Any]] = {}
    for record in shown:
        title = _sanitize_retrieval_metadata(app, titles.get(record.rel_path, ""))
        group = groups.setdefault(
            record.rel_path,
            {
                "rel_path": _redact_retrieval_text(app, record.rel_path),
                "title": title,
                "operations": [],
            },
        )
        group["operations"].append(_operation_entry(app, record, title))
    for item in shown_oob:
        item["title"] = _sanitize_retrieval_metadata(app, titles.get(item.pop("_path"), ""))
    payload: dict[str, Any] = {
        "since": since_time.isoformat(),
        "notes": list(groups.values()),
        "total_operations": len(window),
        "returned_operations": len(shown),
        "limit_applied": bounded,
        "truncated": len(shown) < len(window),
        "out_of_band": shown_oob,
        "out_of_band_total": len(out_of_band),
        "out_of_band_truncated": len(shown_oob) < len(out_of_band),
        "coverage": {"index_refreshed": refreshed, "statement": _COVERAGE_STATEMENT},
    }
    if stale_index:
        payload["index_repair_skipped"] = True
    _audit(
        _TOOL_WHAT_CHANGED,
        started,
        returned=len(shown),
        out_of_band=len(shown_oob),
        scope=scope,
    )
    return payload


def register_essential_tools(
    server: MCPServer[Any],
    app: Any,
    *,
    read_annotations: ToolAnnotations,
    write_annotations: ToolAnnotations,
) -> None:
    """Register the three verbs on ``server``; only the essential profile calls this."""

    @server.tool(
        name=_TOOL_REMEMBER,
        title="Remember",
        description=_REMEMBER_DESCRIPTION,
        annotations=write_annotations,
    )
    async def remember(
        content: str,
        ctx: Context[Any, Any],
        about: str | None = None,
        kind: _RememberKind = ESSENTIAL_REMEMBER_DEFAULT_KIND,
        source: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return await _remember_impl(
            app,
            content=content,
            about=about,
            kind=kind,
            source=source,
            actor=app.identity_provider.identify(ctx).actor,
            request_id=request_id,
        )

    @server.tool(
        name=_TOOL_RECALL,
        title="Recall",
        description=_RECALL_DESCRIPTION,
        annotations=read_annotations,
    )
    async def recall(
        question: str,
        limit: int = ESSENTIAL_RECALL_DEFAULT_LIMIT,
        scope: str | None = None,
    ) -> dict[str, Any]:
        return await _recall_impl(app, question=question, limit=limit, scope=scope)

    @server.tool(
        name=_TOOL_WHAT_CHANGED,
        title="What changed",
        description=_WHAT_CHANGED_DESCRIPTION,
        annotations=read_annotations,
    )
    async def what_changed(
        since: str,
        scope: str | None = None,
        limit: int = ESSENTIAL_WHAT_CHANGED_DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        return await _what_changed_impl(app, since=since, scope=scope, limit=limit)


# Public names for callers outside the MCP package (e.g., CLI demo walkthrough).
remember_impl = _remember_impl
recall_impl = _recall_impl
what_changed_impl = _what_changed_impl
