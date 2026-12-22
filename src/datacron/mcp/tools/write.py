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
"""Approved vault write tool implementations."""

from __future__ import annotations

import os
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from ulid import ULID

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.durability import (
    DurabilityUnavailableError,
    ReadOnlyModeError,
    RecoveryRequiredError,
)
from datacron.core.frontmatter import (
    FrontmatterError,
    extract_tags,
    has_ambiguous_leading_delimiter_block,
    serialize,
)
from datacron.core.frontmatter_edit import same_frontmatter_value
from datacron.core.markdown_headings import (
    heading_before,
    heading_identity,
    markdown_headings,
    split_markdown_lines,
)
from datacron.core.markdown_sections import (
    HEADING_SUGGESTION_MAX_CHARS,
    HeadingNotFoundError,
    HeadingSuggestion,
    SectionHasSubsectionsError,
    append_entry_to_heading,
    find_section_span,
    patch_note_preamble,
    reject_section_with_subsections,
    rename_atx_heading_line,
    section_replacement_block,
    verify_spliced_headings,
)
from datacron.core.memory_protocol import SESSION_MAX_NOTES
from datacron.core.operation_log import (
    HistoryUnavailableError,
    OperationContext,
    OperationLogError,
)
from datacron.core.paths import PathConfinementError
from datacron.core.scope import NoteAdmissionError
from datacron.core.vault_writer import UlidCollisionError, VaultLockBusyError
from datacron.core.write_request import ReplayedWriteError
from datacron.indexing.reconcile import ReconcileStats
from datacron.mcp.tools.payloads import (
    _LOGGER,
    _audit,
    _error_response,
    _internal_error_response,
    _sanitize_retrieval_metadata,
)
from datacron.mcp.tools.read import _resolve_note
from datacron.mcp.tools.search import (
    _invalidate_alias_cache_if_index_changed,
    _reconcile_note_serialized,
)
from datacron.mcp.tools.subject_state import placement_guidance
from datacron.mcp.tools.write_requests import replayable_write
from datacron.mcp.tools.write_validation import (
    _RENAME_H1_REFUSAL_MESSAGE,
    _backlog_counter_key,
    _clean_string_list,
    _map_write_path_error,
    _parse_preserving_bom_and_body_eols,
    _patch_frontmatter_fields,
    _serialize_preserving_frontmatter,
    _validate_append_journal_request,
    _validate_backlog_last_id,
    _validate_delete_note_section_request,
    _validate_expected_hash,
    _validate_last_verified_date,
    _validate_memory_frontmatter,
    _validate_patch_note_preamble_request,
    _validate_patch_note_section_request,
    _validate_rejected_entries,
    _validate_rename_note_section_request,
    _validate_set_frontmatter_request,
)
from datacron.organization.tags import TagPolicyError, evaluate_tag_policy, path_within_scope

if TYPE_CHECKING:
    from datacron.mcp.server import DatacronApp

_ULID_CREATE_ATTEMPTS: Final[int] = 5
# The origin whose captures carry no last_verified unless the caller supplies one.
_UNVERIFIED_CAPTURE_ORIGIN: Final[str] = "ai"
_NO_FRONTMATTER_MESSAGE: Final[str] = "note has no frontmatter"
_AMBIGUOUS_LEADING_BLOCK_MESSAGE: Final[str] = (
    "note opens with a --- block that is not frontmatter; "
    "its content cannot be told from its metadata"
)


class CommittedIndexError(RuntimeError):
    """A known durable write whose post-commit index refresh failed."""

    def __init__(self, content_hash: str) -> None:
        super().__init__(
            "note was committed but index refresh failed; do not repeat the write; "
            "re-read the note and repair the index"
        )
        self.content_hash = content_hash


async def _reconcile_committed_write(
    app: DatacronApp, content_hash: str, rel_path: str, *, invalidated_by: str | None = None
) -> ReconcileStats:
    """Preserve the committed byte hash if reconciliation or cache refresh fails."""
    try:
        if invalidated_by is not None and await app.store.get_note_rel_path(invalidated_by) is None:
            _LOGGER.warning("invalidated_by target note is not indexed: %s", invalidated_by)
        stats = await _reconcile_note_serialized(app, rel_path, content_hash)
        await _invalidate_alias_cache_if_index_changed(app, stats)
        return stats
    except Exception as exc:
        raise CommittedIndexError(content_hash) from exc


async def _execute_write_tool(
    tool: str,
    started: float,
    action: Callable[[], Awaitable[dict[str, Any]]],
    *,
    app: DatacronApp,
    audit_fields: dict[str, Any],
    expected: tuple[type[BaseException], ...],
    remap: Callable[[BaseException], BaseException] | None = None,
    expected_audit_fields: Callable[[BaseException], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one write action and map its failures to stable tool payloads."""
    try:
        return await action()
    except ReplayedWriteError:
        raise
    except CommittedIndexError as exc:
        payload = _internal_error_response(tool, started, **audit_fields)
        payload["error"].update(
            type=type(exc).__name__,
            message=str(exc),
            code="committed_index_incomplete",
            committed=True,
            indexed=False,
            content_hash=exc.content_hash,
        )
        return payload
    except PathConfinementError as exc:
        mapped = _map_write_path_error(
            exc,
            writes_configured=bool(app.settings.write_paths),
        )
        return _error_response(tool, mapped, started, **audit_fields)
    except (NoteAdmissionError, RecoveryRequiredError, VaultLockBusyError) as exc:
        # A lock held by another writer is mapped to a retryable vault_lock_busy.
        # A note admission refusal comes from the scoped writer before the note is
        # opened, so it carries no heading suggestion and says nothing about whether
        # the note exists.
        return _error_response(tool, exc, started, **audit_fields)
    except expected as exc:
        final = remap(exc) if remap is not None else exc
        fields = expected_audit_fields(exc) if expected_audit_fields is not None else audit_fields
        payload = _error_response(tool, final, started, **fields)
        if isinstance(exc, HeadingNotFoundError):
            _add_heading_suggestions(app, payload, exc)
        if isinstance(exc, SectionHasSubsectionsError):
            payload["error"]["subsections"] = _redacted_heading_candidates(
                app, exc.subsections, exc.subsection_spans, exc.source_context
            )
        return payload
    except Exception:
        return _internal_error_response(tool, started, **audit_fields)


def _redacted_heading_candidates(
    app: DatacronApp,
    candidates: list[HeadingSuggestion],
    spans: list[tuple[int, int]],
    source_context: str,
) -> list[dict[str, Any]]:
    """Render heading selectors for an error payload, redacted like retrieval output."""
    rendered: list[dict[str, Any]] = []
    redactor = (
        app.secret_redactor.fragment_redactor(source_context)
        if app.secret_redactor.retrieval_enabled(app.settings)
        else None
    )
    for index, candidate in enumerate(candidates):
        text = candidate["heading"]
        if redactor is not None:
            start, end = spans[index]
            text = redactor.redact(text, start, end)
        safe_heading = _sanitize_retrieval_metadata(app, text)
        bounded_heading = safe_heading[:HEADING_SUGGESTION_MAX_CHARS]
        rendered.append(
            {
                "heading": bounded_heading,
                "heading_level": candidate["heading_level"],
                "heading_occurrence": candidate["heading_occurrence"],
                "selection_ready": bounded_heading == candidate["heading"],
            }
        )
    return rendered


def _add_heading_suggestions(
    app: DatacronApp, payload: dict[str, Any], exc: HeadingNotFoundError
) -> None:
    """Enrich a response after its generic error has already been audited."""
    payload["error"]["suggestions"] = _redacted_heading_candidates(
        app, exc.suggestions, exc.suggestion_spans, exc.source_context
    )
    payload["error"]["suggestion_hint"] = (
        "No section was selected. Suggestions use rendered AST text, not Markdown markup. "
        "Only selection_ready=true titles can be passed unchanged with their level and "
        "occurrence; sanitized or truncated titles are display-only. Use get_note "
        "format=map to inspect headings. No suggestion is applied automatically."
    )


def _enforce_tag_policy(app: DatacronApp, rel_path: str, tags: list[str], body: str) -> None:
    """Refuse a creation whose effective tags break the vault's declared policy.

    The policy lives in ``.datacron/VAULT.yaml`` (``organization.tags``) and is the
    one ``build_app`` read at startup, like the rest of the vault configuration; a
    vault without it is unaffected. Effective tags include inline ``#tag``
    occurrences in the body, exactly as the planner aggregates them, so a compliant
    frontmatter cannot be undone by prose.
    """
    organization = app.organization
    if organization is None:
        return
    if organization.tags is None or organization.scope is None:
        return
    # Judge the destination the writer will actually use: "_memory/x/../y.md" and an
    # absolute path inside the vault both land inside the scope once normalized. A
    # path that leaves the vault is not exempted here; the writer's own
    # confinement refuses it afterwards.
    root = os.path.normcase(os.path.normpath(str(app.vault_root)))
    candidate = rel_path if os.path.isabs(rel_path) else os.path.join(root, rel_path)
    try:
        relative = os.path.relpath(os.path.normcase(os.path.normpath(candidate)), root)
    except ValueError:
        return
    if relative.startswith("..") or not path_within_scope(
        relative, organization.scope, fold_case=filesystem_folds_case(app.vault_root)
    ):
        return
    violations = evaluate_tag_policy(extract_tags({"tags": tags}, body), organization)
    if violations:
        raise TagPolicyError(rel_path, violations)


async def _organization_guidance_after_commit(
    app: DatacronApp, rel_path: str, tags: list[str], body: str
) -> dict[str, Any] | None:
    """Return placement and state-note guidance, without failing a committed write.

    The note is durable and indexed when this runs. Guidance is advice: an error
    while computing it is logged and the response simply carries none, because
    reporting a committed creation as failed would invite a duplicate retry.
    """
    try:
        return await placement_guidance(
            app,
            rel_path=rel_path,
            tags=extract_tags({"tags": tags}, body),
            body=body,
            max_state_notes=SESSION_MAX_NOTES,
        )
    except Exception:
        _LOGGER.warning(
            "Organization guidance failed after a committed create of %s", rel_path, exc_info=True
        )
        return None


@replayable_write
async def _create_note_ai_impl(
    app: DatacronApp,
    *,
    rel_path: str,
    title: str,
    body: str,
    origin: str,
    confidence: str,
    tags: list[str],
    supersedes: list[str] | None = None,
    rejected: list[str] | None = None,
    last_verified: str | None = None,
    actor: str = "direct-call",
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    audit_fields = {"rel_path": rel_path, "title": title}

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        cleaned = _validate_memory_frontmatter(
            rel_path=rel_path,
            title=title,
            body=body,
            origin=origin,
            confidence=confidence,
            tags=tags,
        )
        cleaned_rejected = _validate_rejected_entries(rejected) if rejected is not None else None
        # set_frontmatter refused a malformed last_verified while create_note_ai wrote
        # it as given, so a note could be created with a value no later edit accepts.
        cleaned_last_verified = (
            _validate_last_verified_date(last_verified)
            if last_verified and last_verified.strip()
            else None
        )
        _enforce_tag_policy(app, cleaned["rel_path"], cleaned["tags"], body)
        now = datetime.now(tz=UTC)
        for attempt in range(_ULID_CREATE_ATTEMPTS):
            note_id = str(ULID())
            frontmatter: dict[str, Any] = {
                "id": note_id,
                "title": cleaned["title"],
                "created": now.isoformat(),
                "updated": now.isoformat(),
                "origin": cleaned["origin"],
                "confidence": cleaned["confidence"],
                "supersedes": _clean_string_list(supersedes or []),
                "tags": cleaned["tags"],
            }
            # Writing a note is not verifying it: an AI capture gets no date unless the
            # caller vouches for one, so a review window reads it as unverified.
            if cleaned_last_verified is not None:
                frontmatter["last_verified"] = cleaned_last_verified
            elif cleaned["origin"] != _UNVERIFIED_CAPTURE_ORIGIN:
                frontmatter["last_verified"] = now.date().isoformat()
            if cleaned_rejected:
                frontmatter["rejected"] = cleaned_rejected
            content = serialize(frontmatter, body)
            try:
                content_hash = await app.vault_writer.write_note_atomic(
                    cleaned["rel_path"],
                    content,
                    overwrite=False,
                    expected_hash=None,
                    note_id=note_id,
                    operation=OperationContext(
                        op="create",
                        tool="create_note_ai",
                        actor=actor,
                        parameters={
                            "title_chars": len(cleaned["title"]),
                            "body_chars": len(body),
                            "origin": cleaned["origin"],
                            "confidence": cleaned["confidence"],
                            "tag_count": len(cleaned["tags"]),
                            "supersedes_count": len(supersedes or []),
                            "rejected_count": len(cleaned_rejected or []),
                        },
                    ),
                )
                break
            except UlidCollisionError:
                if attempt == _ULID_CREATE_ATTEMPTS - 1:
                    raise
        index_stats = await _reconcile_committed_write(app, content_hash, cleaned["rel_path"])
        payload: dict[str, Any] = {
            "created": {
                "id": note_id,
                "rel_path": cleaned["rel_path"],
                "title": cleaned["title"],
            },
            "content_hash": content_hash,
            "indexed": True,
        }
        guidance = await _organization_guidance_after_commit(
            app, cleaned["rel_path"], cleaned["tags"], body
        )
        if guidance is not None:
            payload["organization"] = guidance
        _audit(
            "create_note_ai",
            started,
            note_id=note_id,
            rel_path=cleaned["rel_path"],
            title=cleaned["title"],
            reindexed_notes=index_stats["reindexed_notes"],
            deleted_notes=index_stats["deleted_notes"],
        )
        return payload

    def remap(exc: BaseException) -> BaseException:
        if isinstance(exc, FileExistsError):
            return FileExistsError(
                f"note already exists at {rel_path}; use patch_note_section or "
                "append_journal to modify it"
            )
        return exc

    return await _execute_write_tool(
        "create_note_ai",
        started,
        action,
        app=app,
        audit_fields=audit_fields,
        expected=(
            DurabilityUnavailableError,
            ReadOnlyModeError,
            FileExistsError,
            ValueError,
        ),
        remap=remap,
    )


@replayable_write
async def _append_journal_impl(
    app: DatacronApp,
    *,
    rel_path: str,
    heading: str,
    entry: str,
    expected_hash: str | None = None,
    actor: str = "direct-call",
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    audit_fields = {"rel_path": rel_path, "heading": heading}

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        cleaned_rel_path, cleaned_heading, cleaned_entry = _validate_append_journal_request(
            rel_path=rel_path,
            heading=heading,
            entry=entry,
        )
        cleaned_expected_hash = _validate_expected_hash(expected_hash)

        def mutation(raw: str) -> str:
            metadata, current_body, has_bom = _parse_preserving_bom_and_body_eols(raw)
            if has_ambiguous_leading_delimiter_block(raw):
                raise ValueError(_AMBIGUOUS_LEADING_BLOCK_MESSAGE)
            new_body = append_entry_to_heading(
                current_body,
                cleaned_heading,
                cleaned_entry,
            )
            metadata["updated"] = datetime.now(tz=UTC).isoformat()
            return _serialize_preserving_frontmatter(raw, metadata, new_body, has_bom=has_bom)

        content_hash = await app.vault_writer.mutate_note_atomic(
            cleaned_rel_path,
            mutation,
            expected_hash=cleaned_expected_hash,
            operation=OperationContext(
                op="append",
                tool="append_journal",
                actor=actor,
                parameters={
                    "heading": cleaned_heading,
                    "entry_chars": len(cleaned_entry),
                },
            ),
        )
        index_stats = await _reconcile_committed_write(app, content_hash, cleaned_rel_path)
        payload: dict[str, Any] = {
            "appended": {"rel_path": cleaned_rel_path, "heading": cleaned_heading},
            "content_hash": content_hash,
            "indexed": True,
        }
        _audit(
            "append_journal",
            started,
            rel_path=cleaned_rel_path,
            heading=cleaned_heading,
            reindexed_notes=index_stats["reindexed_notes"],
            deleted_notes=index_stats["deleted_notes"],
        )
        return payload

    def expected_audit_fields(exc: BaseException) -> dict[str, Any]:
        if isinstance(exc, (DurabilityUnavailableError, ReadOnlyModeError)):
            return {"rel_path": rel_path}
        return audit_fields

    return await _execute_write_tool(
        "append_journal",
        started,
        action,
        app=app,
        audit_fields=audit_fields,
        expected=(
            DurabilityUnavailableError,
            ReadOnlyModeError,
            FileNotFoundError,
            FrontmatterError,
            ValueError,
        ),
        expected_audit_fields=expected_audit_fields,
    )


@replayable_write
async def _set_frontmatter_impl(
    app: DatacronApp,
    *,
    rel_path: str,
    confidence: str | None = None,
    last_verified: str | None = None,
    supersedes: list[str] | None = None,
    rejected: list[str] | None = None,
    origin: str | None = None,
    valid_from: str | None = None,
    invalid_at: str | None = None,
    invalidated_by: str | None = None,
    last_id: str | None = None,
    archived: bool | None = None,
    expected_hash: str | None = None,
    actor: str = "direct-call",
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    audit_fields = {"rel_path": rel_path}

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        (
            cleaned_rel_path,
            cleaned_confidence,
            cleaned_last_verified,
            cleaned_supersedes,
            cleaned_rejected,
            cleaned_origin,
            cleaned_valid_from,
            cleaned_invalid_at,
            cleaned_invalidated_by,
        ) = _validate_set_frontmatter_request(
            rel_path=rel_path,
            confidence=confidence,
            last_verified=last_verified,
            supersedes=supersedes,
            rejected=rejected,
            origin=origin,
            valid_from=valid_from,
            invalid_at=invalid_at,
            invalidated_by=invalidated_by,
            last_id=last_id,
            archived=archived,
        )
        cleaned_expected_hash = _validate_expected_hash(expected_hash)
        cleaned_last_id = _validate_backlog_last_id(last_id) if last_id is not None else None
        if cleaned_last_id is not None and cleaned_expected_hash is None:
            raise ValueError("expected_hash is required when setting last_id")
        if archived is not None and (type(archived) is not bool or cleaned_expected_hash is None):
            raise ValueError("archived requires a boolean and expected_hash")
        changed_fields: list[str] = []
        operation_parameters: dict[str, Any] = {"fields": ""}

        def mutation(raw: str) -> str:
            metadata, body, has_bom = _parse_preserving_bom_and_body_eols(raw)
            if not metadata:
                raise ValueError(_NO_FRONTMATTER_MESSAGE)
            _set_backlog_last_id(metadata, changed_fields, cleaned_last_id)
            _set_archived_flag(metadata, changed_fields, archived)
            if cleaned_confidence is not None:
                _set_changed_frontmatter_field(
                    metadata,
                    changed_fields,
                    "confidence",
                    cleaned_confidence,
                )
            if cleaned_last_verified is not None:
                _set_changed_frontmatter_field(
                    metadata,
                    changed_fields,
                    "last_verified",
                    cleaned_last_verified,
                )
            if cleaned_supersedes is not None:
                _set_changed_frontmatter_field(
                    metadata,
                    changed_fields,
                    "supersedes",
                    cleaned_supersedes,
                )
            if cleaned_rejected is not None:
                if cleaned_rejected:
                    _set_changed_frontmatter_field(
                        metadata,
                        changed_fields,
                        "rejected",
                        cleaned_rejected,
                    )
                elif "rejected" in metadata:
                    changed_fields.append("rejected")
                    del metadata["rejected"]
            if cleaned_origin is not None:
                _set_changed_frontmatter_field(
                    metadata,
                    changed_fields,
                    "origin",
                    cleaned_origin,
                )
            if cleaned_valid_from is not None:
                _set_changed_frontmatter_field(
                    metadata,
                    changed_fields,
                    "valid_from",
                    cleaned_valid_from,
                )
            if cleaned_invalid_at is not None:
                _set_changed_frontmatter_field(
                    metadata,
                    changed_fields,
                    "invalid_at",
                    cleaned_invalid_at,
                )
            if cleaned_invalidated_by is not None:
                _set_changed_frontmatter_field(
                    metadata,
                    changed_fields,
                    "invalidated_by",
                    cleaned_invalidated_by,
                )
            operation_parameters["fields"] = ",".join(changed_fields)
            metadata["updated"] = datetime.now(tz=UTC).isoformat()
            if cleaned_last_id is not None:
                return _patch_frontmatter_fields(raw, metadata, changed_fields)
            return _serialize_preserving_frontmatter(raw, metadata, body, has_bom=has_bom)

        content_hash = await app.vault_writer.mutate_note_atomic(
            cleaned_rel_path,
            mutation,
            expected_hash=cleaned_expected_hash,
            operation=OperationContext(
                op="set_frontmatter",
                tool="set_frontmatter",
                actor=actor,
                parameters=operation_parameters,
            ),
        )
        index_stats = await _reconcile_committed_write(
            app, content_hash, cleaned_rel_path, invalidated_by=cleaned_invalidated_by
        )
        payload: dict[str, Any] = {
            "updated": {"rel_path": cleaned_rel_path, "fields": changed_fields},
            "content_hash": content_hash,
            "indexed": True,
        }
        _audit(
            "set_frontmatter",
            started,
            rel_path=cleaned_rel_path,
            fields=changed_fields,
            reindexed_notes=index_stats["reindexed_notes"],
            deleted_notes=index_stats["deleted_notes"],
        )
        return payload

    return await _execute_write_tool(
        "set_frontmatter",
        started,
        action,
        app=app,
        audit_fields=audit_fields,
        expected=(
            DurabilityUnavailableError,
            ReadOnlyModeError,
            FileNotFoundError,
            FrontmatterError,
            ValueError,
        ),
    )


def _set_archived_flag(metadata: dict[str, Any], fields: list[str], archived: bool | None) -> None:
    if archived is not None:
        _set_changed_frontmatter_field(metadata, fields, "archived", archived)


def _set_backlog_last_id(
    metadata: dict[str, Any], changed_fields: list[str], last_id: str | None
) -> None:
    if last_id is None:
        return
    if "last_id" in metadata:
        previous = _validate_backlog_last_id(metadata["last_id"])
        if _backlog_counter_key(last_id) < _backlog_counter_key(previous):
            raise ValueError("last_id must not decrease")
    _set_changed_frontmatter_field(metadata, changed_fields, "last_id", last_id)


def _set_changed_frontmatter_field(
    metadata: dict[str, Any],
    changed_fields: list[str],
    field: str,
    value: Any,
) -> None:
    if not same_frontmatter_value(metadata.get(field), value):
        changed_fields.append(field)
    metadata[field] = value


@replayable_write
async def _patch_note_preamble_impl(
    app: DatacronApp,
    *,
    rel_path: str,
    new_content: str,
    expected_hash: str | None = None,
    actor: str = "direct-call",
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    audit_fields = {"rel_path": rel_path}

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        cleaned_rel_path, cleaned_new_content, cleaned_expected_hash = (
            _validate_patch_note_preamble_request(
                rel_path=rel_path,
                new_content=new_content,
                expected_hash=expected_hash,
            )
        )

        def mutation(raw: str) -> str:
            metadata, body, has_bom = _parse_preserving_bom_and_body_eols(raw)
            if has_ambiguous_leading_delimiter_block(raw):
                raise ValueError(_AMBIGUOUS_LEADING_BLOCK_MESSAGE)
            new_body = patch_note_preamble(body, cleaned_new_content)
            metadata["updated"] = datetime.now(tz=UTC).isoformat()
            return _serialize_preserving_frontmatter(raw, metadata, new_body, has_bom=has_bom)

        content_hash = await app.vault_writer.mutate_note_atomic(
            cleaned_rel_path,
            mutation,
            expected_hash=cleaned_expected_hash,
            operation=OperationContext(
                op="patch_preamble",
                tool="patch_note_preamble",
                actor=actor,
                parameters={"new_content_chars": len(cleaned_new_content)},
            ),
        )
        index_stats = await _reconcile_committed_write(app, content_hash, cleaned_rel_path)
        payload: dict[str, Any] = {
            "patched": {"rel_path": cleaned_rel_path},
            "content_hash": content_hash,
            "indexed": True,
        }
        _audit(
            "patch_note_preamble",
            started,
            rel_path=cleaned_rel_path,
            preamble_chars=len(cleaned_new_content),
            reindexed_notes=index_stats["reindexed_notes"],
            deleted_notes=index_stats["deleted_notes"],
        )
        return payload

    return await _execute_write_tool(
        "patch_note_preamble",
        started,
        action,
        app=app,
        audit_fields=audit_fields,
        expected=(
            DurabilityUnavailableError,
            ReadOnlyModeError,
            FileNotFoundError,
            FrontmatterError,
            ValueError,
        ),
    )


@replayable_write
async def _patch_note_section_impl(
    app: DatacronApp,
    *,
    rel_path: str,
    heading: str,
    new_content: str,
    expected_hash: str | None = None,
    heading_level: int | None = None,
    heading_occurrence: int | None = None,
    actor: str = "direct-call",
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    audit_fields = {"rel_path": rel_path, "heading": heading}

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        (
            cleaned_rel_path,
            cleaned_heading,
            cleaned_new_content,
            cleaned_expected_hash,
            cleaned_heading_level,
            cleaned_heading_occurrence,
        ) = _validate_patch_note_section_request(
            rel_path=rel_path,
            heading=heading,
            new_content=new_content,
            expected_hash=expected_hash,
            heading_level=heading_level,
            heading_occurrence=heading_occurrence,
        )
        matched_level = 0
        matched_text = ""

        def mutation(raw: str) -> str:
            nonlocal matched_level, matched_text
            metadata, body, has_bom = _parse_preserving_bom_and_body_eols(raw)
            if has_ambiguous_leading_delimiter_block(raw):
                raise ValueError(_AMBIGUOUS_LEADING_BLOCK_MESSAGE)
            lines = split_markdown_lines(body)
            content_start, content_end = find_section_span(
                lines,
                cleaned_heading,
                cleaned_heading_level,
                heading_occurrence=cleaned_heading_occurrence,
                source_context=raw,
            )
            selected = heading_before(lines, content_start)
            matched_level, matched_text = selected.level, selected.text
            reject_section_with_subsections(lines, content_start, content_end, source_context=raw)
            prefix = "".join(lines[:content_start])
            suffix = "".join(lines[content_end:])
            block = section_replacement_block(cleaned_new_content, prefix=prefix, suffix=suffix)
            new_body = f"{prefix}{block}{suffix}"
            verify_spliced_headings(lines, content_start, content_end, block, new_body)
            metadata["updated"] = datetime.now(tz=UTC).isoformat()
            return _serialize_preserving_frontmatter(raw, metadata, new_body, has_bom=has_bom)

        operation_parameters: dict[str, Any] = {
            "heading": cleaned_heading,
            "heading_level": cleaned_heading_level,
            "new_content_chars": len(cleaned_new_content),
        }
        if cleaned_heading_occurrence is not None:
            operation_parameters["heading_occurrence"] = cleaned_heading_occurrence
        content_hash = await app.vault_writer.mutate_note_atomic(
            cleaned_rel_path,
            mutation,
            expected_hash=cleaned_expected_hash,
            operation=OperationContext(
                op="patch_section",
                tool="patch_note_section",
                actor=actor,
                parameters=operation_parameters,
            ),
        )
        index_stats = await _reconcile_committed_write(app, content_hash, cleaned_rel_path)
        payload: dict[str, Any] = {
            "patched": {
                "rel_path": cleaned_rel_path,
                "heading": matched_text,
                "level": matched_level,
            },
            "content_hash": content_hash,
            "indexed": True,
        }
        if cleaned_heading_occurrence is not None:
            payload["patched"]["heading_occurrence"] = cleaned_heading_occurrence
        audit_success_fields: dict[str, Any] = {
            "rel_path": cleaned_rel_path,
            "heading": cleaned_heading,
            "heading_level": matched_level,
            "reindexed_notes": index_stats["reindexed_notes"],
            "deleted_notes": index_stats["deleted_notes"],
        }
        if cleaned_heading_occurrence is not None:
            audit_success_fields["heading_occurrence"] = cleaned_heading_occurrence
        _audit("patch_note_section", started, **audit_success_fields)
        return payload

    def expected_audit_fields(exc: BaseException) -> dict[str, Any]:
        if isinstance(exc, (DurabilityUnavailableError, ReadOnlyModeError)):
            return {"rel_path": rel_path}
        return audit_fields

    return await _execute_write_tool(
        "patch_note_section",
        started,
        action,
        app=app,
        audit_fields=audit_fields,
        expected=(
            DurabilityUnavailableError,
            ReadOnlyModeError,
            FileNotFoundError,
            FrontmatterError,
            ValueError,
        ),
        expected_audit_fields=expected_audit_fields,
    )


def _assert_renamed_heading_survives(
    lines: list[str],
    *,
    heading_index: int,
    level: int,
    new_heading: str,
) -> None:
    """Refuse a rename whose result is no longer the heading it claims to be.

    The rename spliced text into the note and reported success without asking the
    parser what it had produced, which `move_note_section` has never done: it
    verifies its result and refuses any edit that changes heading interpretation.
    Two ways the missing check lost a section outright.

    A Setext title is written as a bare line above its surviving underline, so a
    title that opens a block turns the heading into something else entirely:
    ``2026. Bilan`` over ``------`` is an ordered list and a thematic break, and
    the section stops existing. Its body merges into the section above, and no
    selector can address it again.

    An ATX title ending in ``#`` is a closing sequence the parser strips, so
    renaming ``Bar`` to ``Foo #`` beside an existing ``Foo`` produced two headings
    whose identity is ``Foo``. The guard whose stated purpose is refusing to create
    an ambiguous heading had compared the raw string and passed it.

    Both are caught by the same question: after the splice, is the heading at this
    index still a heading, still at this level, and does the parser read its text
    as the title that was asked for?
    """
    headings = markdown_headings(lines)
    renamed = next((item for item in headings if item.start == heading_index), None)
    # The parser drops inline markup, so ``Use `rg` flags`` reads back as
    # ``Use rg flags``. Comparing with the raw string refused every such title;
    # comparing with its parsed identity keeps both refusals above working.
    if renamed is None or renamed.level != level or renamed.text != heading_identity(new_heading):
        raise ValueError(
            "new_heading does not survive as a level-"
            f"{level} heading; refusing an edit that would drop the section"
        )
    if any(
        item.start != heading_index and item.text == renamed.text and item.level == level
        for item in headings
    ):
        raise ValueError(
            "new_heading already exists in the note; refusing to create an ambiguous heading"
        )


@replayable_write
async def _rename_note_section_impl(
    app: DatacronApp,
    *,
    rel_path: str,
    heading: str,
    new_heading: str,
    expected_hash: str | None = None,
    heading_level: int | None = None,
    heading_occurrence: int | None = None,
    actor: str = "direct-call",
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    audit_fields = {"rel_path": rel_path}

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        (
            cleaned_rel_path,
            cleaned_heading,
            cleaned_new_heading,
            cleaned_expected_hash,
            cleaned_heading_level,
            cleaned_heading_occurrence,
        ) = _validate_rename_note_section_request(
            rel_path=rel_path,
            heading=heading,
            new_heading=new_heading,
            expected_hash=expected_hash,
            heading_level=heading_level,
            heading_occurrence=heading_occurrence,
        )
        matched_level = 0
        matched_text = ""
        operation_parameters: dict[str, Any] = {
            "old_heading": cleaned_heading,
            "new_heading": cleaned_new_heading,
            "heading_level": cleaned_heading_level,
        }
        if cleaned_heading_occurrence is not None:
            operation_parameters["heading_occurrence"] = cleaned_heading_occurrence

        def mutation(raw: str) -> str:
            nonlocal matched_level, matched_text
            metadata, body, has_bom = _parse_preserving_bom_and_body_eols(raw)
            if has_ambiguous_leading_delimiter_block(raw):
                raise ValueError(_AMBIGUOUS_LEADING_BLOCK_MESSAGE)
            lines = split_markdown_lines(body)
            try:
                content_start, _content_end = find_section_span(
                    lines,
                    cleaned_heading,
                    cleaned_heading_level,
                    heading_occurrence=cleaned_heading_occurrence,
                    source_context=raw,
                )
            except HeadingNotFoundError as exc:
                raise HeadingNotFoundError(
                    "heading not found; nothing to rename",
                    suggestions=exc.suggestions,
                    source_context=exc.source_context,
                    suggestion_spans=exc.suggestion_spans,
                ) from exc
            selected = heading_before(lines, content_start)
            heading_index = selected.start
            matched_level, matched_text = selected.level, selected.text
            if matched_level == 1:
                raise ValueError(_RENAME_H1_REFUSAL_MESSAGE)
            if cleaned_new_heading == matched_text:
                raise ValueError("new_heading must differ from the current heading")
            if any(
                item.start != heading_index and item.text == cleaned_new_heading
                for item in markdown_headings(lines)
            ):
                raise ValueError(
                    "new_heading already exists in the note; "
                    "refusing to create an ambiguous heading"
                )
            if selected.end == selected.start + 1:
                lines[heading_index] = rename_atx_heading_line(
                    lines[heading_index],
                    cleaned_new_heading,
                )
            else:
                first_line = lines[heading_index]
                eol = "\r\n" if first_line.endswith("\r\n") else "\n"
                lines[heading_index : selected.end - 1] = [cleaned_new_heading + eol]
            _assert_renamed_heading_survives(
                lines,
                heading_index=heading_index,
                level=matched_level,
                new_heading=cleaned_new_heading,
            )
            operation_parameters.update(
                old_heading=matched_text,
                heading_level=matched_level,
            )
            metadata["updated"] = datetime.now(tz=UTC).isoformat()
            return _serialize_preserving_frontmatter(raw, metadata, "".join(lines), has_bom=has_bom)

        content_hash = await app.vault_writer.mutate_note_atomic(
            cleaned_rel_path,
            mutation,
            expected_hash=cleaned_expected_hash,
            operation=OperationContext(
                op="rename_section",
                tool="rename_note_section",
                actor=actor,
                parameters=operation_parameters,
            ),
        )
        index_stats = await _reconcile_committed_write(app, content_hash, cleaned_rel_path)
        payload: dict[str, Any] = {
            "renamed": {
                "rel_path": cleaned_rel_path,
                "old_heading": matched_text,
                "new_heading": cleaned_new_heading,
                "level": matched_level,
            },
            "content_hash": content_hash,
            "indexed": True,
        }
        if cleaned_heading_occurrence is not None:
            payload["renamed"]["heading_occurrence"] = cleaned_heading_occurrence
        audit_success_fields: dict[str, Any] = {
            "rel_path": cleaned_rel_path,
            "heading_level": matched_level,
            "old_heading_chars": len(matched_text),
            "new_heading_chars": len(cleaned_new_heading),
            "reindexed_notes": index_stats["reindexed_notes"],
            "deleted_notes": index_stats["deleted_notes"],
        }
        if cleaned_heading_occurrence is not None:
            audit_success_fields["heading_occurrence"] = cleaned_heading_occurrence
        _audit("rename_note_section", started, **audit_success_fields)
        return payload

    return await _execute_write_tool(
        "rename_note_section",
        started,
        action,
        app=app,
        audit_fields=audit_fields,
        expected=(
            DurabilityUnavailableError,
            ReadOnlyModeError,
            FileNotFoundError,
            FrontmatterError,
            ValueError,
        ),
    )


@replayable_write
async def _delete_note_section_impl(
    app: DatacronApp,
    *,
    rel_path: str,
    heading: str,
    expected_hash: str | None = None,
    heading_level: int | None = None,
    heading_occurrence: int | None = None,
    actor: str = "direct-call",
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    audit_fields = {"rel_path": rel_path, "heading": heading}

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        (
            cleaned_rel_path,
            cleaned_heading,
            cleaned_expected_hash,
            cleaned_heading_level,
            cleaned_heading_occurrence,
        ) = _validate_delete_note_section_request(
            rel_path=rel_path,
            heading=heading,
            expected_hash=expected_hash,
            heading_level=heading_level,
            heading_occurrence=heading_occurrence,
        )
        matched_level = 0
        matched_text = ""

        def mutation(raw: str) -> str:
            nonlocal matched_level, matched_text
            metadata, body, has_bom = _parse_preserving_bom_and_body_eols(raw)
            if has_ambiguous_leading_delimiter_block(raw):
                raise ValueError(_AMBIGUOUS_LEADING_BLOCK_MESSAGE)
            lines = split_markdown_lines(body)
            content_start, content_end = find_section_span(
                lines,
                cleaned_heading,
                cleaned_heading_level,
                heading_occurrence=cleaned_heading_occurrence,
                source_context=raw,
            )
            selected = heading_before(lines, content_start)
            heading_index = selected.start
            matched_level, matched_text = selected.level, selected.text
            if matched_level == 1:
                raise ValueError(
                    "delete_note_section only supports heading levels 2 through 6; "
                    "level 1 is refused"
                )
            prefix = "".join(lines[:heading_index])
            suffix = "".join(lines[content_end:])
            new_body = f"{prefix}{suffix}"
            metadata["updated"] = datetime.now(tz=UTC).isoformat()
            return _serialize_preserving_frontmatter(raw, metadata, new_body, has_bom=has_bom)

        operation_parameters: dict[str, Any] = {
            "heading": cleaned_heading,
            "heading_level": cleaned_heading_level,
        }
        if cleaned_heading_occurrence is not None:
            operation_parameters["heading_occurrence"] = cleaned_heading_occurrence
        content_hash = await app.vault_writer.mutate_note_atomic(
            cleaned_rel_path,
            mutation,
            expected_hash=cleaned_expected_hash,
            operation=OperationContext(
                op="delete_section",
                tool="delete_note_section",
                actor=actor,
                parameters=operation_parameters,
            ),
        )
        index_stats = await _reconcile_committed_write(app, content_hash, cleaned_rel_path)
        payload: dict[str, Any] = {
            "deleted": {
                "rel_path": cleaned_rel_path,
                "heading": matched_text,
                "level": matched_level,
            },
            "content_hash": content_hash,
            "indexed": True,
        }
        if cleaned_heading_occurrence is not None:
            payload["deleted"]["heading_occurrence"] = cleaned_heading_occurrence
        audit_success_fields: dict[str, Any] = {
            "rel_path": cleaned_rel_path,
            "heading": cleaned_heading,
            "heading_level": matched_level,
            "reindexed_notes": index_stats["reindexed_notes"],
            "deleted_notes": index_stats["deleted_notes"],
        }
        if cleaned_heading_occurrence is not None:
            audit_success_fields["heading_occurrence"] = cleaned_heading_occurrence
        _audit("delete_note_section", started, **audit_success_fields)
        return payload

    def expected_audit_fields(exc: BaseException) -> dict[str, Any]:
        if isinstance(exc, (DurabilityUnavailableError, ReadOnlyModeError)):
            return {"rel_path": rel_path}
        return audit_fields

    return await _execute_write_tool(
        "delete_note_section",
        started,
        action,
        app=app,
        audit_fields=audit_fields,
        expected=(
            DurabilityUnavailableError,
            ReadOnlyModeError,
            FileNotFoundError,
            FrontmatterError,
            ValueError,
        ),
        expected_audit_fields=expected_audit_fields,
    )


@replayable_write
async def _revert_note_impl(
    app: DatacronApp,
    *,
    note: str,
    to_hash: str,
    expected_hash: str | None = None,
    actor: str = "direct-call",
    request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    audit_fields = {"note": note, "to_hash": to_hash}

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        cleaned_to_hash = _validate_expected_hash(to_hash)
        if cleaned_to_hash is None:
            raise ValueError("to_hash is required")
        cleaned_expected_hash = _validate_expected_hash(expected_hash)
        resolved = await _resolve_note(app, note)
        if resolved is None:
            raise FileNotFoundError(f"No note found for {note!r}")
        content_hash = await app.vault_writer.revert_note_atomic(
            resolved.rel_path,
            cleaned_to_hash,
            expected_hash=cleaned_expected_hash,
            operation=OperationContext(
                op="revert",
                tool="revert_note",
                actor=actor,
                parameters={"to_hash": cleaned_to_hash},
            ),
        )
        index_stats = await _reconcile_committed_write(app, content_hash, resolved.rel_path)
        payload: dict[str, Any] = {
            "reverted": {
                "id": resolved.id,
                "rel_path": resolved.rel_path,
                "to_hash": cleaned_to_hash,
            },
            "content_hash": content_hash,
            "indexed": True,
        }
        _audit(
            "revert_note",
            started,
            note_id=resolved.id,
            rel_path=resolved.rel_path,
            to_hash=cleaned_to_hash,
            reindexed_notes=index_stats["reindexed_notes"],
            deleted_notes=index_stats["deleted_notes"],
        )
        return payload

    return await _execute_write_tool(
        "revert_note",
        started,
        action,
        app=app,
        audit_fields=audit_fields,
        expected=(
            FileNotFoundError,
            HistoryUnavailableError,
            OperationLogError,
            DurabilityUnavailableError,
            ReadOnlyModeError,
            ValueError,
        ),
    )


# Public names for callers outside the MCP package.
append_journal_impl = _append_journal_impl
create_note_ai_impl = _create_note_ai_impl
revert_note_impl = _revert_note_impl
