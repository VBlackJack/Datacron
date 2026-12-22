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
"""Bounded, read-only session orientation with live source verification."""

from __future__ import annotations

import asyncio
import json
import time
from typing import TYPE_CHECKING, Any, Final, Literal

from datacron.backup import printable
from datacron.backup_health import configure_command, read_backup_health
from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import TOKEN_ESTIMATE_CHARS_PER_TOKEN
from datacron.core.memory_protocol import (
    CONTRACT_HASH,
    CONTRACT_ID,
    CONTRACT_TEXT,
    CONTRACT_VERSION,
    SESSION_DOMAIN_TAGS,
    SESSION_MAX_NOTES,
    SESSION_MIN_TOKENS,
    SESSION_SUBJECT_CHARS,
)
from datacron.core.models import Note
from datacron.core.scope import NoteAdmissionError
from datacron.core.temporal import rerank_temporal
from datacron.i18n import t
from datacron.indexing.ripgrep import effective_ripgrep_path, ripgrep_available
from datacron.mcp.tools.payloads import (
    _LOGGER,
    _audit,
    _error_response,
    _internal_error_response,
    _sanitize_retrieval_metadata,
)
from datacron.mcp.tools.read import _build_full_payload, _build_section_payload
from datacron.mcp.tools.runbook import locate_runbook, runbook_capture_offered
from datacron.mcp.tools.subject_state import load_subject_notes, subject_state_payload
from datacron.organization.freshness import freshness_payload, utc_today
from datacron.organization.subject_state import resolve_subject_tag, summarize_subject

if TYPE_CHECKING:
    from datacron.mcp.server import DatacronApp

SessionDomain = Literal["all", "project", "people", "meeting", "objective", "review"]

CONTEXT_BUDGET_TOO_SMALL: Final[str] = "context_budget_too_small"


class ContextBudgetError(ValueError):
    """The requested token budget cannot hold the memory contract.

    Carrying the refusal as a business exception routes it through the shared
    ``_error_response`` shape, so the MCP boundary emits a tool error instead of
    a result that the declared ``SessionContextOutput`` schema cannot describe.
    """

    code: Final[str] = CONTEXT_BUDGET_TOO_SMALL

    def __init__(self, required_tokens: int) -> None:
        super().__init__(f"session context requires at least {required_tokens} tokens")
        self.required_tokens = required_tokens


def _budget_refusal(started: float, rendered_chars: int) -> dict[str, Any]:
    """Return the typed refusal, preserving the measured requirement on every path."""
    required_tokens = -(-rendered_chars // TOKEN_ESTIMATE_CHARS_PER_TOKEN)
    payload = _error_response(
        "session_context",
        ContextBudgetError(required_tokens),
        started,
        required_tokens=required_tokens,
    )
    payload["error"]["required_tokens"] = required_tokens
    return payload


async def session_context(
    app: DatacronApp,
    *,
    subject: str | None = None,
    domain: SessionDomain = "all",
    note_paths: list[str] | None = None,
    max_tokens: int | None = None,
    known_contract_hash: str | None = None,
) -> dict[str, Any]:
    """Return a complete protocol or explicit budget refusal, never mutate the index."""
    started = time.perf_counter()
    budget = min(max_tokens or app.settings.max_result_tokens, app.settings.max_result_tokens)
    if (
        (max_tokens is not None and max_tokens < SESSION_MIN_TOKENS)
        or (subject is not None and len(subject) > SESSION_SUBJECT_CHARS)
        or len(note_paths or []) > SESSION_MAX_NOTES
    ):
        return _error_response(
            "session_context", ValueError("session input exceeds bounds"), started
        )
    result: dict[str, Any] = {
        "contract": {
            "id": CONTRACT_ID,
            "version": CONTRACT_VERSION,
            "hash": CONTRACT_HASH,
            "instructions": CONTRACT_TEXT,
        },
        "capabilities": {
            "writes_enabled": app.write_policy.effective_writes_enabled,
            "reminders_scheduled": False,
            "regex_search_ripgrep": ripgrep_available(effective_ripgrep_path(app.settings).path),
        },
        "evidence": "context_returned_not_behavior_verified",
        "sources": [],
        "unavailable": 0,
        "omitted": 0,
        "coverage": "selected_live_sources_only",
        "index_repaired": False,
        "identity": "not_resolved",
        "truncated": False,
    }
    maximum = budget * TOKEN_ESTIMATE_CHARS_PER_TOKEN
    if known_contract_hash == CONTRACT_HASH:
        result["contract"].pop("instructions")
        result["contract"]["delivery"] = "unchanged"
    kernel_size = rendered_size(result)
    if kernel_size > maximum:
        return _budget_refusal(started, kernel_size)
    try:
        await _attach_backup_warning(app, result, maximum)
        paths = list(dict.fromkeys([*(note_paths or []), *app.settings.session_context_paths]))
        pinned_paths = list(note_paths or [])
        if subject and subject.strip():
            pinned_paths.extend(await _attach_subject_state(app, subject, result, maximum))
            # The store tokenizes plain text and implements its own AND/OR fallback.
            # Scoping by the domain tag keeps the bounded candidate list from being
            # consumed by notes that the domain filter would discard afterwards.
            domain_tag = SESSION_DOMAIN_TAGS.get(domain)
            hits = await app.store.search(
                subject,
                limit=app.settings.max_result_count,
                tags=[domain_tag] if domain_tag else None,
            )
            hits = rerank_temporal(
                hits, await app.store.list_temporal_metadata(), include_superseded=False
            )
            ranked_paths = []
            for hit in hits:
                if hit.chunk.note_rel_path not in paths and app.scope.allows_note_rel_path(
                    hit.chunk.note_rel_path
                ):
                    ranked_paths.append(hit.chunk.note_rel_path)
            paths = list(dict.fromkeys([*pinned_paths, *ranked_paths, *paths]))
            result["coverage"] = "ranked_candidates_not_exhaustive"
        matched_people, loaded_notes = await _load_sources(app, paths, pinned_paths, domain, result)
        result["identity"] = "clarification_required" if matched_people > 1 else "not_resolved"
        _fit_sources(app, result, maximum, loaded_notes)
        if subject and subject.strip():
            await _attach_runbook(app, subject, result, maximum)
        result["truncated"] = bool(
            result["omitted"] or any(x["truncated"] for x in result["sources"])
        )
        # Account for digit growth in counters before accepting the final serialization.
        final_size = rendered_size(result)
        if final_size > maximum and result.pop("warnings", None) is not None:
            # The backup line must never turn an answer into a refusal.
            final_size = rendered_size(result)
        if final_size > maximum:
            return _budget_refusal(started, final_size)
        _audit(
            "session_context",
            started,
            returned=len(result["sources"]),
            truncated=result["truncated"],
            contract_version=CONTRACT_VERSION,
        )
        return result
    except Exception:
        return _internal_error_response("session_context", started)


async def _attach_backup_warning(app: DatacronApp, result: dict[str, Any], maximum: int) -> None:
    """Tell the client, in one line, that the backup of the memory needs attention.

    Nothing is added otherwise. The line is paid for before the sources are fitted,
    so that a full budget cannot silence it, and dropped when the contract leaves
    no room, so that it can never cause a refusal.
    """
    health = await asyncio.to_thread(
        read_backup_health, app.settings.memory_root or app.vault_root, app.vault_root
    )
    status = health.status
    if status is None or not health.needs_attention:
        return
    never = t("backup.health.never")
    if health.state == "moved":
        command = configure_command(app.vault_root, app.settings.memory_root)
        line = t(
            "backup.health.session_moved",
            old=printable(status.vault),
            command=command or t("backup.notice.invisible_name"),
        )
    elif status.last_error is not None:
        line = t(
            "backup.health.session_failed",
            date=status.last_error_at or never,
            error=status.last_error,
        )
    else:
        line = t("backup.health.session_late", date=status.last_complete or never)
    result["warnings"] = [line]
    if rendered_size(result) > maximum:
        result.pop("warnings")


async def _attach_subject_state(
    app: DatacronApp, subject: str, result: dict[str, Any], maximum: int
) -> list[str]:
    """Attach the state of a registered subject and return its state-note paths.

    A registered subject is answered from its state note first: a text search
    ranks by term weight, and a long journal or a stale excerpt can outrank the
    one note meant to hold the current state. The returned paths are pinned
    ahead of the search candidates.

    ``subject_state`` is fitted before any source is loaded, listing fewer state
    notes (counted in ``state_notes_omitted``) and finally none, so the extra
    field can never turn a budget that held the contract into a refusal. It is
    advisory: a failure to measure it is logged and the session continues on the
    plain search.
    """
    try:
        subject_tag = resolve_subject_tag(subject, app.organization)
        if subject_tag is None:
            return []
        state = summarize_subject(subject_tag, await load_subject_notes(app, subject_tag))
    except Exception:
        _LOGGER.warning("Subject state unavailable for session_context", exc_info=True)
        return []
    listed = min(len(state.state_notes), SESSION_MAX_NOTES)
    for allowance in range(listed, -1, -1):
        result["subject_state"] = subject_state_payload(app, state, allowance)
        if rendered_size(result) <= maximum:
            break
    else:
        result.pop("subject_state")
    return [item.rel_path for item in state.state_notes[:listed]]


async def _attach_runbook(
    app: DatacronApp, subject: str, result: dict[str, Any], maximum: int
) -> None:
    """Point at the subject's existing runbook, only with room left after the sources.

    It is attached after the sources are fitted and dropped when it does not fit,
    so it can never evict a source: a field paid for out of a fixed budget evicted
    one in a tight session before (test_dual_vault). It is offered only where
    runbook_capture is, and a subject that names no single existing runbook adds
    nothing.
    """
    if not runbook_capture_offered(app):
        return
    try:
        location = await asyncio.to_thread(locate_runbook, app, subject)
    except Exception:
        _LOGGER.debug("No runbook pointer for session_context", exc_info=True)
        return
    if not location.exists:
        return
    result["runbook"] = {"path": location.directory, "language": location.template.language}
    if rendered_size(result) > maximum:
        result.pop("runbook")


def _fit_sources(
    app: DatacronApp, result: dict[str, Any], maximum: int, loaded_notes: list[Note]
) -> None:
    """Fit sources with valid continuation pointers, preserving the complete contract."""
    while rendered_size(result) > maximum and result["sources"]:
        # Preserve at least a bounded source and its exact continuation when
        # the contract leaves too little room for the configured excerpt.
        if len(result["sources"]) == 1:
            note = loaded_notes[0]
            low, high = 1, app.settings.session_note_chars
            fitted = None
            while low <= high:
                allowance = (low + high) // 2
                candidate = _full_source(app, note, allowance)
                result["sources"] = [candidate]
                result["truncated"] = True
                if rendered_size(result) <= maximum:
                    fitted = candidate
                    low = allowance + 1
                else:
                    high = allowance - 1
            if fitted is not None:
                fitted["selection_mode"] = "budget_full_excerpt"
                result["sources"] = [fitted]
                # Selection metadata also counts towards the budget.
                if rendered_size(result) <= maximum:
                    break
                fitted.pop("selection_mode")
                break
            tight = _full_source(app, note, 1)
            tight.pop("source_vault", None)
            tight.pop("source_mount", None)
            tight.pop("writable", None)
            result["sources"] = [tight]
            result["truncated"] = True
            if rendered_size(result) <= maximum:
                break
        result["sources"].pop()
        result["omitted"] += 1


def rendered_size(payload: object) -> int:
    """Use conservative ASCII JSON accounting including all outer fields."""
    return len(json.dumps(payload, ensure_ascii=True, indent=2))


async def _load_sources(
    app: DatacronApp,
    paths: list[str],
    note_paths: list[str] | None,
    domain: SessionDomain,
    result: dict[str, Any],
) -> tuple[int, list[Note]]:
    matched_people = 0
    loaded_notes: list[Note] = []
    for path in paths:
        if len(result["sources"]) >= SESSION_MAX_NOTES:
            result["omitted"] += 1
            continue
        try:
            note = await app.vault_reader.read_note(app.scope.authorize_note_rel_path(path))
        except (ValueError, OSError, NoteAdmissionError):
            # OSError also covers a locked file and a confinement refusal.
            result["unavailable"] += 1
            continue
        if path not in app.settings.session_context_paths and path not in (note_paths or []):
            tag = SESSION_DOMAIN_TAGS.get(domain)
            if tag and tag not in note.tags:
                continue
        if SESSION_DOMAIN_TAGS["people"] in note.tags:
            matched_people += 1
        item = _orientation_source(app, note)
        result["sources"].append(item)
        loaded_notes.append(note)
    return matched_people, loaded_notes


def _full_source(app: DatacronApp, note: Note, limit: int | None = None) -> dict[str, Any]:
    full = _build_full_payload(app, note, offset=0, limit=limit or app.settings.session_note_chars)
    item = {
        key: full[key]
        for key in (
            "id",
            "rel_path",
            "title",
            "content_hash",
            "content",
            "next_offset",
            "truncated",
            "source_vault",
            "source_mount",
            "writable",
        )
        # ``source_mount`` is present only for a note from an extra read mount.
        if key in full
    }
    item["next_read"] = {
        "tool": "get_note",
        "id_or_path": note.id if full["rel_path"] != note.rel_path else full["rel_path"],
        "offset": full["next_offset"] or 0,
        "format": "full",
    }
    return _with_freshness(app, note, item)


def _with_freshness(app: DatacronApp, note: Note, item: dict[str, Any]) -> dict[str, Any]:
    """Every source shape carries the verdict, so budget refitting never drops it."""
    verdict = freshness_payload(
        note.tags,
        note.frontmatter,
        app.organization,
        today=utc_today(),
        rel_path=note.rel_path,
        fold_case=filesystem_folds_case(app.vault_root),
    )
    if verdict is not None:
        item["freshness"] = verdict
    return item


def _orientation_source(app: DatacronApp, note: Note) -> dict[str, Any]:
    preferences = app.settings.session_context_sections.get(note.rel_path, [])
    if not preferences:
        # Nothing configured for this note: say so instead of leaving the mode implicit.
        item = _full_source(app, note)
        item["section_selection"] = {
            "mode": "full",
            "reason": "no_sections_configured",
            "unavailable_sections": [],
            "omitted_sections": [],
        }
        return item
    note_allowance = min(
        app.settings.session_note_chars,
        app.settings.get_note_max_tokens * TOKEN_ESTIMATE_CHARS_PER_TOKEN,
    )
    allowance, remainder = divmod(note_allowance, len(preferences))
    excerpts: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    unavailable: list[dict[str, Any]] = []
    fallback_selections: list[dict[str, Any]] = []
    for index, heading_path in enumerate(preferences):
        quota = allowance + (index < remainder)
        try:
            # Validate every requested section, even when its quota is zero.
            selected = _build_section_payload(
                app, note, heading_path, None, offset=0, limit=max(1, quota)
            )
        except ValueError as exc:
            # No unique source span exists, so do not reflect the configured selector.
            # Each list gets its own entry: a later mutation of one report must never
            # leak into the other through a shared dict.
            safe_reason = _sanitize_retrieval_metadata(app, str(exc))
            unavailable.append({"preference_index": index + 1, "reason": safe_reason})
            fallback_selections.append({"preference_index": index + 1, "reason": safe_reason})
            continue
        fallback_selections.append({"preference_index": index + 1, "section": selected["section"]})
        next_offset = selected["next_offset"] if quota else 0
        safe_selector = selected["section"]["heading_path"] == heading_path
        pointer = (
            {
                "tool": "get_note",
                "id_or_path": note.id,
                "format": "full",
                "heading_path": selected["section"]["heading_path"],
                "heading_occurrence": selected["section"]["heading_occurrence"],
                "offset": next_offset,
            }
            if next_offset is not None and safe_selector
            else None
        )
        if not quota:
            omitted.append(
                {
                    "section": selected["section"],
                    "reason": "note_character_allowance",
                    "next_read": pointer,
                }
            )
            continue
        excerpt = {
            key: selected[key]
            for key in (
                "section",
                "content",
                "content_hash",
                "offset",
                "next_offset",
                "returned_chars",
                "total_chars",
                "truncated",
            )
        }
        excerpt["next_read"] = pointer
        if not safe_selector:
            excerpt["continuation_unavailable"] = "heading_selector_redacted"
        excerpts.append(excerpt)
    if unavailable:
        item = _full_source(app, note)
        item["section_selection"] = {
            "mode": "full_fallback",
            "reason": "requested_section_unavailable",
            "unavailable_sections": unavailable,
            "omitted_sections": fallback_selections,
        }
        return item
    summary = _build_full_payload(app, note, offset=0, limit=1)
    sectioned = {
        **{
            key: summary[key]
            for key in (
                "id",
                "rel_path",
                "title",
                "content_hash",
                "source_vault",
                "source_mount",
                "writable",
            )
            if key in summary
        },
        "excerpts": excerpts,
        "section_selection": {
            "mode": "sections",
            "unavailable_sections": [],
            "omitted_sections": omitted,
        },
        "truncated": bool(omitted or any(excerpt["truncated"] for excerpt in excerpts)),
    }
    return _with_freshness(app, note, sectioned)
