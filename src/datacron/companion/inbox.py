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
"""Companion memory inbox: review what was written to the vault, and undo it.

The inbox lists the journaled operations the vault's scope admits, newest first,
shows the exact change as a unified diff, keeps a per-operation "reviewed" mark in a
sidecar (see :mod:`datacron.companion.review_state`), and restores the bytes that
preceded a change through the same revert path the MCP ``revert_note`` tool uses.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import yaml

from datacron.companion.api import (
    _build_runtime_settings,
    _parse_bounded_int,
    _require_folders_present,
    _require_valid_profile,
    companion_locale,
)
from datacron.companion.review_state import (
    ReviewState,
    ReviewStateConflictError,
    read_review_state,
    update_review_state,
)
from datacron.companion.wording import actor_word, folded_text
from datacron.config_contract import read_companion_profile
from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    COMPANION_REVERT_ACTOR,
    DEFAULT_HISTORY_MODE,
    DEFAULT_HISTORY_RETENTION_DAYS,
    INBOX_DEFAULT_LIMIT,
    INBOX_DEFAULT_SINCE,
    INBOX_DIFF_CONTEXT_LINES,
    INBOX_DIFF_FROM_LABEL,
    INBOX_DIFF_MAX_CHARS,
    INBOX_DIFF_MAX_SOURCE_BYTES,
    INBOX_DIFF_TO_LABEL,
    INBOX_FILTER_MAX_CHARS,
    INBOX_MAX_LIMIT,
    INBOX_MAX_OFFSET,
    INBOX_OPERATION_ID_MAX_CHARS,
    INBOX_REVERT_REQUEST_PREFIX,
    INBOX_SINCE_ALL,
    INBOX_SINCE_WINDOWS_SECONDS,
    Settings,
)
from datacron.core.durability import DurabilityUnavailableError, ReadOnlyModeError
from datacron.core.hashing import sha256_bytes
from datacron.core.markdown_headings import markdown_headings, split_markdown_lines
from datacron.core.operation_log import (
    HistoryUnavailableError,
    OperationJournal,
    OperationLogError,
    OperationRecord,
)
from datacron.core.paths import (
    PathConfinementError,
    effective_memory_root,
    normalize_rel_path_key,
    sidecar_index_db,
)
from datacron.core.scope import (
    NoteAdmissionError,
    ScopedVaultWriter,
    admits_note_path,
    history_candidates,
)
from datacron.core.security import SecretRedactor
from datacron.core.vault_writer import (
    SecretWriteBlockedError,
    VaultLockBusyError,
    WriteConflictError,
)
from datacron.i18n import t
from datacron.mcp.server import build_app
from datacron.mcp.tools.payloads import VAULT_LOCK_BUSY_CODE
from datacron.mcp.tools.retrieval import protect_note_title
from datacron.mcp.tools.write import revert_note_impl

if TYPE_CHECKING:
    from datacron.mcp.server import DatacronApp

__all__ = [
    "InboxError",
    "get_companion_inbox_diff",
    "list_companion_inbox",
    "revert_companion_inbox",
    "review_companion_inbox",
]

_TRUE_VALUES: Final[frozenset[str]] = frozenset({"true", "1", "yes"})
_FALSE_VALUES: Final[frozenset[str]] = frozenset({"false", "0", "no"})
_HASH_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_REQUEST_ID_DIGEST_CHARS: Final[int] = 32
_STATUS_DIFF: Final[str] = "diff"
_STATUS_CREATED: Final[str] = "created"
_STATUS_UNAVAILABLE: Final[str] = "unavailable"
_STATUS_TOO_LARGE: Final[str] = "too_large"
_STATUS_REVERTED: Final[str] = "reverted"
_STATUS_EARLIER: Final[str] = "earlier"
# Characters of one header value shown with a change.
_HEADER_VALUE_MAX_CHARS: Final[int] = 200
# Groups nested deeper than this are not opened: a note header is a few levels at most.
_HEADER_VALUE_MAX_DEPTH: Final[int] = 8
_HEADER_DEPTH_MARK: Final[str] = "..."
# Items of one header list shown with a change; the others are counted.
_HEADER_LIST_MAX_ITEMS: Final[int] = 10
# Values read from one header value, groups and their members together.
_HEADER_VALUE_MAX_COUNT: Final[int] = 10_000
# The journal operation the page names apart from the other writes of its tool.
_ARCHIVE_MARK_OP: Final[str] = "compact_memory_source"
_STATUS_CONFLICT: Final[str] = "conflict"
_COMMITTED_INDEX_INCOMPLETE: Final[str] = "committed_index_incomplete"
_REVERT_OP: Final[str] = "revert"
_HEADER_FENCE: Final[str] = "---"
# Rewritten by every edit: it says nothing about what an edit changed.
_UPDATED_FIELD: Final[str] = "updated"
# Lines, both sides together, up to which the text comparison looks at every line.
_EXACT_DIFF_MAX_LINES: Final[int] = 800
# The tool names a word of the page stands for are sent together.
_TOOL_NAMES_MAX_CHARS: Final[int] = 1024
_WRITE_CONFLICT_ERROR_TYPE: Final[str] = WriteConflictError.__name__
# Error type reported by the revert tool -> (Companion error key, HTTP status).
_REVERT_FAILURES: Final[dict[str, tuple[str, HTTPStatus]]] = {
    ReadOnlyModeError.__name__: ("inbox_writes_disabled", HTTPStatus.FORBIDDEN),
    DurabilityUnavailableError.__name__: ("inbox_writes_disabled", HTTPStatus.FORBIDDEN),
    SecretWriteBlockedError.__name__: ("inbox_revert_secret_blocked", HTTPStatus.FORBIDDEN),
    _WRITE_CONFLICT_ERROR_TYPE: ("inbox_revert_conflict", HTTPStatus.CONFLICT),
    HistoryUnavailableError.__name__: ("inbox_history_unavailable", HTTPStatus.CONFLICT),
    OperationLogError.__name__: ("inbox_history_unavailable", HTTPStatus.CONFLICT),
    FileNotFoundError.__name__: ("inbox_note_missing", HTTPStatus.NOT_FOUND),
    NoteAdmissionError.__name__: ("inbox_note_missing", HTTPStatus.NOT_FOUND),
    PathConfinementError.__name__: ("inbox_writes_disabled", HTTPStatus.FORBIDDEN),
    ValueError.__name__: ("inbox_revert_noop", HTTPStatus.CONFLICT),
}


class InboxError(Exception):
    """A refusal the HTTP layer sends as-is: a localized message and a status code."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.extra: dict[str, Any] = dict(extra or {})

    def payload(self) -> dict[str, Any]:
        return {"error": str(self), **self.extra}


def _refuse(locale: str, key: str, http_status: int, **extra: Any) -> InboxError:
    return InboxError(
        t(f"companion.errors.{key}", locale=locale),
        http_status=http_status,
        extra={"code": key, **extra},
    )


def _open_optional(profile_path: Path | None) -> tuple[DatacronApp, Path, Settings] | None:
    """Build the vault app, or ``None`` when no valid vault is configured yet.

    A configured vault that is gone is refused, never listed as having no change.
    """
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, companion_locale(profile_path))
    if vault_root is None:
        return None
    return build_app(settings=settings, vault_root=vault_root), vault_root, settings


def _open_required(
    profile_path: Path | None,
    locale: str,
) -> tuple[DatacronApp, Path, Settings]:
    opened = _open_optional(profile_path)
    if opened is None:
        raise _refuse(locale, "vault_required", HTTPStatus.BAD_REQUEST)
    return opened


def _text_param(
    query: Mapping[str, Any],
    name: str,
    locale: str,
    *,
    limit: int = INBOX_FILTER_MAX_CHARS,
) -> str | None:
    raw = query.get(name)
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    if len(value) > limit:
        raise InboxError(
            t("companion.errors.inbox_filter_too_long", locale=locale, field=name, maximum=limit),
            http_status=HTTPStatus.BAD_REQUEST,
        )
    return value


def _bool_param(query: Mapping[str, Any], name: str, default: bool, locale: str) -> bool:
    raw = query.get(name)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise InboxError(
        t("companion.errors.boolean_required", locale=locale, field=name),
        http_status=HTTPStatus.BAD_REQUEST,
    )


def _operation_id(payload: Mapping[str, Any], locale: str) -> str:
    raw = payload.get("operation_id")
    value = raw.strip() if isinstance(raw, str) else ""
    if not value or len(value) > INBOX_OPERATION_ID_MAX_CHARS:
        raise _refuse(locale, "operation_id_required", HTTPStatus.BAD_REQUEST)
    return value


def _contains(value: str | None, part: str | None) -> bool:
    """Whether a filter is empty or names a part of the value, whatever case and accents."""
    return part is None or folded_text(part) in folded_text(value or "")


def _tool_filter(query: Mapping[str, Any], locale: str) -> Callable[[OperationRecord], bool]:
    """Keep a change by a part of its tool name, and by the exact names a word stands for.

    A mark left on an archived journal note has its own word, so it goes by its operation.
    """
    part = _text_param(query, "tool", locale)
    named = _text_param(query, "tools", locale, limit=_TOOL_NAMES_MAX_CHARS)
    names = frozenset(named.split(",")) if named else None

    def keep(rec: OperationRecord) -> bool:
        kind = rec.op if rec.op == _ARCHIVE_MARK_OP else rec.tool
        if names is not None and kind not in names:
            return False
        return _contains(rec.tool, part) or _contains(kind, part)

    return keep


def _redact_path(app: DatacronApp, rel_path: str) -> str:
    if SecretRedactor.retrieval_enabled(app.settings):
        return app.secret_redactor.redact_text(rel_path)
    return rel_path


def _parse_timestamp(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _peek_records(vault_root: Path, settings: Settings) -> list[OperationRecord]:
    """Read the journal writing nothing in the vault, for a read nobody asked for.

    Unlike the writer's listing, no lock file is created and a legacy journal is left as
    it is. A record still being appended makes the read fail.
    """
    journal = OperationJournal(
        effective_memory_root(vault_root, settings=settings) or vault_root,
        retention_days=DEFAULT_HISTORY_RETENTION_DAYS,
        history_mode=DEFAULT_HISTORY_MODE,
    )
    return journal.read_records(allow_migration=False)


async def _admitted_records(
    app: DatacronApp, records: list[OperationRecord] | None = None
) -> list[OperationRecord]:
    if records is None:
        records = await app.vault_writer.list_operations()
    admitted_cache: dict[str, bool] = {}
    admitted: list[OperationRecord] = []
    for rec in records:
        allowed = admitted_cache.get(rec.rel_path)
        if allowed is None:
            allowed = admits_note_path(app.scope, rec.rel_path)
            admitted_cache[rec.rel_path] = allowed
        if allowed:
            admitted.append(rec)
    return admitted


async def _find_record(app: DatacronApp, operation_id: str, locale: str) -> OperationRecord:
    for rec in await _admitted_records(app):
        if rec.operation_id == operation_id:
            return rec
    raise _refuse(locale, "inbox_not_found", HTTPStatus.NOT_FOUND)


async def _current_note(app: DatacronApp, rel_path: str) -> tuple[str | None, str | None]:
    """Return the note's protected title and current content hash, or ``(None, None)``."""
    try:
        note = await app.vault_reader.read_note(app.scope.authorize_note_rel_path(rel_path))
    except (OSError, ValueError, NoteAdmissionError, PathConfinementError):
        return None, None
    return protect_note_title(app, note), note.content_hash


# A set of the changes in effect, held as a chain: (the set before, the added mark).
# States share their past, so keeping one for every record costs one link each.
_State = tuple["_State", str | int] | None


def _marks(state: _State) -> set[str | int]:
    found: set[str | int] = set()
    while state is not None:
        state, mark = state
        found.add(mark)
    return found


@dataclass(frozen=True)
class _Timeline:
    """What the journal says happened to each change after it was made."""

    undone: frozenset[str]
    newer: Mapping[str, int]
    latest_hash: Mapping[str, str]
    # Changes after which the note was edited outside the journal, the edit still in it.
    outside: frozenset[str]
    # Undone by a restore the person made from the panel: no longer to review.
    taken_back: frozenset[str]


def _timeline(records: list[OperationRecord]) -> _Timeline:
    """Replay the journal, oldest first, to know which changes a restore took back.

    A change is in effect until a later restore brings its note back to a content the
    note held before it. Restoring a restore puts the change in effect again. A later
    edit that writes the old text back takes nothing back.

    A change that does not start from what the one before it left shows an edit the
    journal never saw. It is tracked like a change, by its position, so that a restore
    takes it back too.
    """
    by_path: dict[str, list[OperationRecord]] = {}
    for rec in records:
        by_path.setdefault(rec.rel_path, []).append(rec)
    undone: set[str] = set()
    newer: dict[str, int] = {}
    latest_hash: dict[str, str] = {}
    outside: set[str] = set()
    taken_back: set[str] = set()
    for rel_path, history in by_path.items():
        in_effect: _State = None
        at_content: dict[str, _State] = {}
        for position, rec in enumerate(history):
            if position and rec.before_hash != history[position - 1].after_hash:
                in_effect = (in_effect, position)
            if rec.before_hash is not None:
                at_content[rec.before_hash] = in_effect
            base = in_effect
            if rec.op == _REVERT_OP:
                base = at_content.get(rec.after_hash, in_effect)
                removed = _removed(in_effect, base)
                # The last restore that removed a change decides: one made by an
                # assistant never hides a change from the review.
                if rec.actor == COMPANION_REVERT_ACTOR:
                    taken_back.update(removed)
                else:
                    taken_back.difference_update(removed)
            in_effect = (base, rec.operation_id)
            at_content[rec.after_hash] = in_effect
            latest_hash[rel_path] = rec.after_hash
        marks = _marks(in_effect)
        last_outside = max((mark for mark in marks if isinstance(mark, int)), default=0)
        outside.update(rec.operation_id for rec in history[:last_outside])
        later = 0
        for rec in reversed(history):
            newer[rec.operation_id] = later
            if rec.operation_id not in marks:
                undone.add(rec.operation_id)
            elif rec.op != _REVERT_OP:
                later += 1
    return _Timeline(
        frozenset(undone), newer, latest_hash, frozenset(outside), frozenset(taken_back & undone)
    )


def _removed(state: _State, base: _State) -> list[str]:
    """Return the changes in ``state`` that going back to ``base`` removes.

    ``base`` may hold some of them still; they stay in effect, so the caller's final
    filter on what is undone leaves them out.
    """
    found: list[str] = []
    while state is not None and state is not base:
        state, mark = state
        if isinstance(mark, str):
            found.append(mark)
    return found


async def _build_inbox_rows(
    app: DatacronApp,
    page: list[tuple[OperationRecord, str, str]],
    *,
    reviewed_ids: Mapping[str, str],
    writes_enabled: bool,
    timeline: _Timeline,
) -> list[dict[str, Any]]:
    present = await _present(app, (rec.before_hash for rec, _safe_path, _safe_actor in page))
    rows: list[dict[str, Any]] = []
    lineages: dict[str, frozenset[str]] = {}
    notes_cache: dict[str, tuple[str | None, str | None]] = {}
    writable_cache: dict[str, bool] = {}
    for rec, safe_path, safe_actor in page:
        cached_note = notes_cache.get(rec.rel_path)
        if cached_note is None:
            cached_note = await _current_note(app, rec.rel_path)
            notes_cache[rec.rel_path] = cached_note
        title, content_hash = cached_note
        if writes_enabled and rec.rel_path not in lineages:
            lineages[rec.rel_path] = await _lineage(app, rec.rel_path)
        if writes_enabled:
            path_writable = writable_cache.get(rec.rel_path)
            if path_writable is None:
                path_writable = app.scope.allows_rel_path(rec.rel_path, "write")
                writable_cache[rec.rel_path] = path_writable
        else:
            path_writable = False
        can_revert = (
            writes_enabled
            and path_writable
            and rec.before_hash is not None
            and rec.before_hash in present
            and rec.before_hash in lineages.get(rec.rel_path, frozenset())
            and content_hash is not None
            and content_hash != rec.before_hash
            # Restoring what is already undone would bring an earlier change back.
            and rec.operation_id not in timeline.undone
        )
        rows.append(
            {
                "operation_id": rec.operation_id,
                "timestamp": rec.timestamp,
                "rel_path": safe_path,
                "title": title if title is not None else _redact_path(app, Path(rec.rel_path).stem),
                "op": rec.op,
                "tool": rec.tool,
                "actor": safe_actor,
                "reviewed": rec.operation_id in reviewed_ids,
                "can_revert": can_revert,
                "content_hash": content_hash,
                "own": rec.actor == COMPANION_REVERT_ACTOR,
                "undone": rec.operation_id in timeline.undone,
                "taken_back": rec.operation_id in timeline.taken_back,
                "newer_changes": timeline.newer[rec.operation_id],
                # What a restore would also replace: an edit the journal never saw.
                "edited_outside": content_hash is not None
                and (
                    rec.operation_id in timeline.outside
                    or content_hash != timeline.latest_hash[rec.rel_path]
                ),
                "after_current": content_hash == rec.after_hash,
                "at_earlier_text": content_hash is not None and content_hash == rec.before_hash,
            }
        )
    return rows


class _TextFilters:
    """The path and author filters, read against what the rows show."""

    def __init__(self, app: DatacronApp, locale: str, note: str | None, actor: str | None) -> None:
        self.app = app
        self.locale = locale
        self.note = note
        self.actor = actor
        self.titles: dict[str, str | None] = {}

    async def match(self, rec: OperationRecord, safe_path: str, safe_actor: str) -> bool:
        if self.actor is not None:
            # The rows show a name, "you" for the person's own: each is found too.
            shown = (
                t("companion.inbox.by_you", locale=self.locale)
                if rec.actor == COMPANION_REVERT_ACTOR
                else actor_word(safe_actor, self.locale)
            )
            if not (_contains(shown, self.actor) or _contains(safe_actor, self.actor)):
                return False
        if self.note is None or _contains(safe_path, self.note):
            return True
        # The rows are headed by the title: it is searched too.
        if rec.rel_path not in self.titles:
            self.titles[rec.rel_path] = (await _current_note(self.app, rec.rel_path))[0]
        return _contains(self.titles[rec.rel_path], self.note)


async def list_companion_inbox(
    query: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """List journaled operations, newest first, with their review marks.

    The review filter leaves out the person's own undos: they are not to review. With
    ``count_only`` only the total is answered, by a read that writes nothing.
    """
    locale = companion_locale(profile_path)
    limit = _parse_bounded_int(
        query.get("limit"),
        field_name="limit",
        default=INBOX_DEFAULT_LIMIT,
        minimum=1,
        maximum=INBOX_MAX_LIMIT,
        locale=locale,
    )
    offset = _parse_bounded_int(
        query.get("offset"),
        field_name="offset",
        default=0,
        minimum=0,
        maximum=INBOX_MAX_OFFSET,
        locale=locale,
    )
    since = _text_param(query, "since", locale) or INBOX_DEFAULT_SINCE
    if since != INBOX_SINCE_ALL and since not in INBOX_SINCE_WINDOWS_SECONDS:
        raise _refuse(locale, "inbox_invalid_since", HTTPStatus.BAD_REQUEST)
    unreviewed_only = _bool_param(query, "unreviewed", True, locale)
    count_only = _bool_param(query, "count_only", False, locale)
    note_filter = _text_param(query, "note", locale)
    tool_asked = _tool_filter(query, locale)
    actor_filter = _text_param(query, "actor", locale)

    opened = _open_optional(profile_path)
    if opened is None:
        return {
            "operations": [],
            "total": 0,
            "returned": 0,
            "limit_applied": limit,
            "offset": offset,
            "state_hash": None,
            "writes_enabled": False,
            "tools": [],
            "actors": [],
        }
    app, vault_root, settings = opened
    state = await asyncio.to_thread(read_review_state, vault_root, settings)
    filters = _TextFilters(app, locale, note_filter, actor_filter)
    cutoff: datetime | None = None
    if since != INBOX_SINCE_ALL:
        cutoff = datetime.now(tz=UTC) - timedelta(seconds=INBOX_SINCE_WINDOWS_SECONDS[since])
    peeked = await asyncio.to_thread(_peek_records, vault_root, settings) if count_only else None
    admitted = await _admitted_records(app, peeked)
    timeline = _timeline(admitted)
    # What the review filter leaves out, the person's own undos among them.
    settled = set(state.reviewed) | timeline.taken_back if unreviewed_only else frozenset()
    matching: list[tuple[OperationRecord, str, str]] = []
    redact = SecretRedactor.retrieval_enabled(app.settings)
    # What the filter lists offer: the values the journal holds, as they are displayed.
    tools: set[str] = set()
    actors: set[str] = set()
    for rec in reversed(admitted):
        safe_actor = app.secret_redactor.redact_text(rec.actor) if redact else rec.actor
        if rec.tool:
            tools.add(rec.tool)
        if rec.op == _ARCHIVE_MARK_OP:
            tools.add(rec.op)
        if safe_actor:
            actors.add(safe_actor)
        # The raw actor, not the displayed one: redaction must not hide a change.
        if unreviewed_only and (rec.operation_id in settled or rec.actor == COMPANION_REVERT_ACTOR):
            continue
        if cutoff is not None:
            stamp = _parse_timestamp(rec.timestamp)
            if stamp is None or stamp < cutoff:
                continue
        safe_path = _redact_path(app, rec.rel_path)
        if tool_asked(rec) and await filters.match(rec, safe_path, safe_actor or ""):
            matching.append((rec, safe_path, safe_actor))

    if count_only:
        return {"total": len(matching)}
    page = matching[offset : offset + limit]
    writes_enabled = app.write_policy.effective_writes_enabled
    rows = await _build_inbox_rows(
        app,
        page,
        reviewed_ids=state.reviewed,
        writes_enabled=writes_enabled,
        timeline=timeline,
    )
    return {
        "operations": rows,
        "total": len(matching),
        "returned": len(rows),
        "limit_applied": limit,
        "offset": offset,
        "state_hash": state.state_hash,
        "writes_enabled": writes_enabled,
        "tools": sorted(tools),
        "actors": sorted(actors),
    }


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


async def _history(app: DatacronApp, content_hash: str) -> bytes | None:
    """Stored bytes for a hash; a corrupt or unreachable blob counts as absent."""
    try:
        return await app.vault_writer.read_history_bytes(content_hash)
    except OperationLogError:
        return None


async def _lineage(app: DatacronApp, rel_path: str) -> frozenset[str]:
    """Return the versions a revert of the note now at ``rel_path`` would accept."""
    try:
        return await app.vault_writer.revert_lineage_for(rel_path)
    except (OSError, ValueError, PathConfinementError):
        return frozenset()


async def _present(app: DatacronApp, hashes: Iterable[str | None]) -> set[str]:
    try:
        return await app.vault_writer.present_history_hashes(hashes)
    except OperationLogError:
        return set()


async def _after_bytes(app: DatacronApp, rec: OperationRecord) -> bytes | None:
    """Bytes a write produced: from history when kept, else the note if it is unchanged."""
    stored = await _history(app, rec.after_hash)
    if stored is not None:
        return stored
    try:
        path = app.scope.authorize_note_rel_path(rec.rel_path)
        current = await asyncio.to_thread(path.read_bytes)
    except (OSError, ValueError, NoteAdmissionError, PathConfinementError):
        return None
    return current if sha256_bytes(current) == rec.after_hash else None


def _diff_lines(text: str) -> list[str]:
    """Split on the line model the chunker uses, without the line ends."""
    return [line.rstrip("\r\n") for line in split_markdown_lines(text)]


def _split_header(lines: list[str]) -> tuple[list[str], list[str]]:
    """Separate the technical header of a note from its text."""
    if lines and lines[0].lstrip("\ufeff").rstrip() == _HEADER_FENCE:
        for index in range(1, len(lines)):
            if lines[index].rstrip() == _HEADER_FENCE:
                return lines[1:index], lines[index + 1 :]
    return [], lines


def _header_fields(lines: list[str]) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load("\n".join(lines))
    except (yaml.YAMLError, ValueError):
        return {}
    return {str(key): value for key, value in loaded.items()} if isinstance(loaded, dict) else {}


def _plain_header(value: Any, depth: int = 0, room: list[int] | None = None) -> Any:
    """Return a header value made of groups, lists, words and numbers only.

    YAML reads dates, as values and as keys, sets and binary data, none of which JSON
    takes; a self-referencing anchor would never end, so the depth is bounded. Aliases
    can repeat one group millions of times, so the number of values is bounded too.
    """
    if value is None or isinstance(value, bool | int | float | str):
        # One more than what is shown, so that a cut text is still seen as cut.
        return value[: _HEADER_VALUE_MAX_CHARS + 1] if isinstance(value, str) else value
    if depth >= _HEADER_VALUE_MAX_DEPTH:
        return _HEADER_DEPTH_MARK
    room = [_HEADER_VALUE_MAX_COUNT] if room is None else room
    if isinstance(value, dict | list | tuple):
        room[0] -= len(value)
        if room[0] < 0:
            return _HEADER_DEPTH_MARK
    if isinstance(value, dict):
        return {str(key): _plain_header(item, depth + 1, room) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain_header(item, depth + 1, room) for item in value]
    return str(value)


def _header_differs(old: Any, new: Any) -> bool:
    """Compare two header values; two self-referencing ones are said to differ."""
    try:
        return _groups_differ(old, new, {})
    except RecursionError:
        return True


def _groups_differ(old: Any, new: Any, seen: dict[tuple[int, int], bool]) -> bool:
    """Compare two values, each pair of groups once: aliases repeat them without end."""
    if isinstance(old, dict) and isinstance(new, dict):
        if old.keys() != new.keys():
            return True
        pairs = [(old[key], new[key]) for key in old]
    elif isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            return True
        pairs = list(zip(old, new, strict=True))
    else:
        return bool(old != new)
    mark = (id(old), id(new))
    if mark in seen:
        # Met again before its end: the group holds itself.
        return seen[mark]
    seen[mark] = True
    seen[mark] = any(_groups_differ(first, second, seen) for first, second in pairs)
    return seen[mark]


def _header_value(value: Any) -> Any:
    """Return a header value as the page shows it: a word, a list of words, or nothing.

    A long text is marked as cut and a long list counts what it leaves out.
    """
    value = _plain_header(value)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, list):
        shown = [_header_value(item) for item in value[:_HEADER_LIST_MAX_ITEMS]]
        more = len(value) - len(shown)
        return {"items": shown, "more": more} if more else shown
    text = json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else str(value)
    if len(text) > _HEADER_VALUE_MAX_CHARS:
        return {"cut": text[:_HEADER_VALUE_MAX_CHARS]}
    return text


def _technical_changes(before: list[str], after: list[str]) -> dict[str, Any]:
    """Say what changed in the header, so a text view never hides a change of it."""
    old, new = _header_fields(before), _header_fields(after)
    absent = object()
    changed = {
        key for key in {*old, *new} if _header_differs(old.get(key, absent), new.get(key, absent))
    }
    fields = sorted(changed - {_UPDATED_FIELD})
    return {
        "technical_changed": before != after,
        "technical_fields": fields,
        "technical_values": [
            {
                "field": key,
                "old": _header_value(old.get(key)),
                "new": _header_value(new.get(key)),
            }
            for key in fields
        ],
        "technical_date_only": changed == {_UPDATED_FIELD},
    }


def _changed_ranges(before: list[str], after: list[str]) -> list[tuple[int, int, int, int]]:
    """Return the ``before`` and ``after`` ranges that differ, in reading order.

    The shared start and end are set aside first, so an append stays exact and cheap.
    The exact comparison of what remains costs far too much on a long run of repeated
    lines, such as the blank ones: past a size, the frequent lines are not anchors.
    """
    shortest = min(len(before), len(after))
    start = 0
    while start < shortest and before[start] == after[start]:
        start += 1
    end = 0
    while end < shortest - start and before[-1 - end] == after[-1 - end]:
        end += 1
    old, new = before[start : len(before) - end], after[start : len(after) - end]
    matcher = difflib.SequenceMatcher(
        None, old, new, autojunk=len(old) + len(new) > _EXACT_DIFF_MAX_LINES
    )
    return [
        (old_start + start, old_end + start, new_start + start, new_end + start)
        for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes()
        if tag != "equal"
    ]


def _sections(lines: list[str]) -> list[tuple[int, str]]:
    """Return where each heading of a text starts, and what it says."""
    return [(item.start, item.text) for item in markdown_headings([f"{line}\n" for line in lines])]


def _section_at(sections: list[tuple[int, str]], index: int) -> str:
    """Return the heading a line stands under, or nothing above the first one."""
    found = ""
    for start, text in sections:
        if start > index:
            break
        found = text
    return found


def _text_changes(before: list[str], after: list[str]) -> dict[str, Any]:
    """Return the removed and added lines of the text, in reading order.

    Blank lines are shown but not counted: nobody reads one as a line of text.
    """
    blocks: list[dict[str, Any]] = []
    added = removed = 0
    room = INBOX_DIFF_MAX_CHARS
    truncated = False
    ranges = _changed_ranges(before, after)
    old_sections = _sections(before) if ranges else []
    new_sections = _sections(after) if ranges else []
    for old_start, old_end, new_start, new_end in ranges:
        for kind, lines, sections, at in (
            ("removed", before[old_start:old_end], old_sections, old_start),
            ("added", after[new_start:new_end], new_sections, new_start),
        ):
            if not lines:
                continue
            counted = sum(1 for line in lines if line.strip())
            added += counted if kind == "added" else 0
            removed += counted if kind == "removed" else 0
            text, cut = _limit_text("\n".join(lines), room)
            truncated = truncated or cut
            room -= len(text)
            if not counted:
                continue
            if text or not cut:
                # The block may start with the blank line that precedes its heading.
                first = next((i for i, line in enumerate(lines) if line.strip()), 0)
                blocks.append(
                    {"kind": kind, "text": text, "section": _section_at(sections, at + first)}
                )
    return {
        "text_changes": blocks,
        "text_added": added,
        "text_removed": removed,
        "text_truncated": truncated,
        "blank_lines_only": bool(ranges) and not (added or removed),
    }


def _file_path(app: DatacronApp, rel_path: str) -> str | None:
    """Return where the note is on disk, or nothing when that would show a hidden name."""
    if _redact_path(app, rel_path) != rel_path:
        return None
    try:
        path = app.scope.authorize_note_rel_path(rel_path)
    except (OSError, ValueError, NoteAdmissionError, PathConfinementError):
        return None
    return str(path) if path.is_file() else None


def _limit_text(text: str, maximum: int = INBOX_DIFF_MAX_CHARS) -> tuple[str, bool]:
    if len(text) <= maximum:
        return text, False
    return text[:maximum], True


async def _is_sealed(app: DatacronApp, rec: OperationRecord, vault_root: Path) -> bool:
    """Whether the note's history left the scope, so its bytes must not be served.

    Mirrors the as_of read path: a note moved into an excluded location keeps the
    journal records of its earlier life, which the scope seals.
    """
    fold_case = filesystem_folds_case(vault_root)
    note_ids = frozenset({rec.note_id}) if rec.note_id else frozenset()
    writer = app.vault_writer
    if isinstance(writer, ScopedVaultWriter):
        candidates = await writer.history_candidates_for(
            rel_path_key=normalize_rel_path_key(rec.rel_path, fold_case=fold_case),
            fold_case=fold_case,
            note_ids=note_ids,
        )
    else:
        candidates = await asyncio.to_thread(
            history_candidates,
            await writer.list_operations(),
            app.scope,
            rel_path_key=normalize_rel_path_key(rec.rel_path, fold_case=fold_case),
            fold_case=fold_case,
            note_ids=note_ids,
            readable=lambda _rel_path: True,
        )
    return (rec.note_id is not None and rec.note_id in candidates.sealed_ids) or (
        rec.operation_id in candidates.sealed_op_ids
    )


async def get_companion_inbox_diff(
    query: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Return the change one operation made, as a unified diff over exact history bytes."""
    locale = companion_locale(profile_path)
    operation_id = _operation_id(query, locale)
    app, vault_root, _settings = _open_required(profile_path, locale)
    rec = await _find_record(app, operation_id, locale)
    if await _is_sealed(app, rec, vault_root):
        return {"status": _STATUS_UNAVAILABLE}
    redact = SecretRedactor.retrieval_enabled(app.settings)
    after = await _after_bytes(app, rec)
    before: bytes | None = None
    if rec.before_hash is not None:
        before = await _history(app, rec.before_hash)
    if after is None:
        return await _without_result(app, rec, before)
    if rec.before_hash is not None and before is None:
        return {"status": _STATUS_UNAVAILABLE}
    if (len(before) if before is not None else 0) + len(after) > INBOX_DIFF_MAX_SOURCE_BYTES:
        return {"status": _STATUS_TOO_LARGE}

    after_text = _decode(after)
    if redact:
        # Whole text, never line by line: a multi-line secret only matches whole.
        after_text = app.secret_redactor.redact_text(after_text)
    if before is None:
        content, truncated = _limit_text(after_text)
        header, body_lines = _split_header(_diff_lines(after_text))
        text, text_truncated = _limit_text("\n".join(body_lines).strip("\n"))
        return {
            "status": _STATUS_CREATED,
            "content": content,
            "truncated": truncated,
            "text": text,
            "text_truncated": text_truncated,
            "has_header": bool(header),
            "file_path": _file_path(app, rec.rel_path),
        }

    before_text = _decode(before)
    if redact:
        before_text = app.secret_redactor.redact_text(before_text)
    before_lines = _diff_lines(before_text)
    after_lines = _diff_lines(after_text)
    lines = list(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=INBOX_DIFF_FROM_LABEL,
            tofile=INBOX_DIFF_TO_LABEL,
            n=INBOX_DIFF_CONTEXT_LINES,
            lineterm="",
        )
    )
    body = lines[2:]
    added = sum(1 for line in body if line.startswith("+"))
    removed = sum(1 for line in body if line.startswith("-"))
    diff_text, truncated = _limit_text("\n".join(lines))
    old_header, old_body = _split_header(before_lines)
    new_header, new_body = _split_header(after_lines)
    return {
        **_text_changes(old_body, new_body),
        **_technical_changes(old_header, new_header),
        "status": _STATUS_DIFF,
        "diff": diff_text,
        "added": added,
        "removed": removed,
        "truncated": truncated,
        "redacted_change_only": (
            redact and rec.before_hash != rec.after_hash and before_text == after_text
        ),
        # Same lines, different line ends: nothing a line diff can show.
        "line_endings_only": before_text != after_text and before_lines == after_lines,
    }


async def _edited_since(app: DatacronApp, rec: OperationRecord) -> bool:
    """Whether the note was changed outside the journal after this change."""
    later = [item for item in await _admitted_records(app) if item.rel_path == rec.rel_path]
    position = next(i for i, item in enumerate(later) if item.operation_id == rec.operation_id)
    following = later[position + 1 :]
    expected = (
        following[0].before_hash if following else (await _current_note(app, rec.rel_path))[1]
    )
    return expected is not None and expected != rec.after_hash


async def _without_result(
    app: DatacronApp, rec: OperationRecord, before: bytes | None
) -> dict[str, Any]:
    """Answer for a change whose result is kept nowhere any more.

    A creation is still said to be one, with the path of its file. An edit that the
    person then corrected by hand shows the text the note had before it.
    """
    edited = await _edited_since(app, rec)
    if rec.before_hash is None:
        return {
            "status": _STATUS_CREATED,
            "text": "",
            "content": "",
            "text_lost": True,
            "edited_since": edited,
            "truncated": False,
            "text_truncated": False,
            "has_header": False,
            "file_path": _file_path(app, rec.rel_path),
        }
    if before is None or not edited:
        return {"status": _STATUS_UNAVAILABLE}
    if len(before) > INBOX_DIFF_MAX_SOURCE_BYTES:
        return {"status": _STATUS_TOO_LARGE}
    text = _decode(before)
    if SecretRedactor.retrieval_enabled(app.settings):
        text = app.secret_redactor.redact_text(text)
    body = _split_header(_diff_lines(text))[1]
    shown, truncated = _limit_text("\n".join(body).strip("\n"))
    return {"status": _STATUS_EARLIER, "text": shown, "text_truncated": truncated}


def _operation_ids(payload: Mapping[str, Any], locale: str) -> list[str]:
    """Return the changes a mark names: the one, or exactly the list the page shows."""
    if "operation_ids" not in payload:
        return [_operation_id(payload, locale)]
    raw = payload.get("operation_ids")
    if not isinstance(raw, list) or not 0 < len(raw) <= INBOX_MAX_LIMIT:
        raise _refuse(locale, "operation_id_required", HTTPStatus.BAD_REQUEST)
    return [_operation_id({"operation_id": item}, locale) for item in raw]


def _write_marks(
    app: DatacronApp,
    vault_root: Path,
    settings: Settings,
    changes: Mapping[str, bool],
    expected: str | None,
) -> ReviewState:
    def journal_ids() -> list[str]:
        # Read inside the review lock, so an operation committed while this request
        # waited for the lock is never mistaken for one the journal no longer holds.
        records = asyncio.run(app.vault_writer.list_operations())
        return [rec.operation_id for rec in records]

    return update_review_state(
        vault_root,
        settings,
        changes=changes,
        journal_ids=journal_ids,
        expected_state_hash=expected,
    )


async def review_companion_inbox(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Mark or unmark operations as reviewed, under compare-and-swap on the state.

    Several changes are named one by one, never by a filter or a date: a change written
    since the list was drawn has not been seen and stays to review.
    """
    locale = companion_locale(profile_path)
    operation_ids = _operation_ids(payload, locale)
    reviewed = payload.get("reviewed")
    if not isinstance(reviewed, bool):
        raise InboxError(
            t("companion.errors.boolean_required", locale=locale, field="reviewed"),
            http_status=HTTPStatus.BAD_REQUEST,
        )
    raw_hash = payload.get("expected_state_hash")
    expected = raw_hash if isinstance(raw_hash, str) and raw_hash else None
    _require_valid_profile(read_companion_profile(profile_path), locale)
    app, vault_root, settings = _open_required(profile_path, locale)
    if settings.read_only:
        raise _refuse(locale, "read_only_policy", HTTPStatus.FORBIDDEN)
    known = {rec.operation_id for rec in await _admitted_records(app)}
    if not known.issuperset(operation_ids):
        raise _refuse(locale, "inbox_not_found", HTTPStatus.NOT_FOUND)

    try:
        state = await asyncio.to_thread(
            _write_marks,
            app,
            vault_root,
            settings,
            dict.fromkeys(operation_ids, reviewed),
            expected,
        )
    except ReviewStateConflictError as exc:
        raise _refuse(
            locale,
            "inbox_state_conflict",
            HTTPStatus.CONFLICT,
            status=_STATUS_CONFLICT,
            state_hash=exc.current_hash,
        ) from exc
    except VaultLockBusyError as exc:
        raise _refuse(
            locale, "inbox_lock_busy", HTTPStatus.SERVICE_UNAVAILABLE, retryable=True
        ) from exc
    if "operation_ids" in payload:
        return {
            "marked": len(set(operation_ids)),
            "reviewed": reviewed,
            "state_hash": state.state_hash,
        }
    return {
        "operation_id": operation_ids[0],
        "reviewed": operation_ids[0] in state.reviewed,
        "state_hash": state.state_hash,
    }


def _revert_request_id(operation_id: str, expected_hash: str) -> str:
    """Derive a valid, stable request id so a double submit replays instead of repeating.

    The write-request fingerprint covers ``expected_hash``, so the id covers it too: the
    same change reverted again against a different note state is a new request, while the
    same pair submitted twice is still one.
    """
    digest = sha256_bytes(f"{operation_id}:{expected_hash}".encode())
    return f"{INBOX_REVERT_REQUEST_PREFIX}{digest[:_REQUEST_ID_DIGEST_CHARS]}"


def _revert_failure(result: Mapping[str, Any], locale: str) -> InboxError:
    error = result.get("error")
    detail: Mapping[str, Any] = error if isinstance(error, Mapping) else {}
    code = detail.get("code")
    error_type = str(detail.get("type", ""))
    if code == VAULT_LOCK_BUSY_CODE:
        return _refuse(locale, "inbox_lock_busy", HTTPStatus.SERVICE_UNAVAILABLE, retryable=True)
    key, http_status = _REVERT_FAILURES.get(
        error_type, ("internal", HTTPStatus.INTERNAL_SERVER_ERROR)
    )
    extra = {"status": _STATUS_CONFLICT} if error_type == _WRITE_CONFLICT_ERROR_TYPE else {}
    return _refuse(locale, key, http_status, **extra)


async def revert_companion_inbox(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Restore the bytes that preceded one operation, through the MCP revert path.

    The caller's ``expected_hash`` is the current note hash it saw; a stale value is a
    conflict and nothing is written. The caller reloads rather than retrying with a
    fresh hash, because the note has changed since the person decided to revert.
    """
    locale = companion_locale(profile_path)
    operation_id = _operation_id(payload, locale)
    raw_expected = payload.get("expected_hash")
    if not isinstance(raw_expected, str) or _HASH_PATTERN.fullmatch(raw_expected) is None:
        raise _refuse(locale, "inbox_expected_hash_required", HTTPStatus.BAD_REQUEST)
    _require_valid_profile(read_companion_profile(profile_path), locale)
    app, vault_root, settings = _open_required(profile_path, locale)
    rec = await _find_record(app, operation_id, locale)
    if not app.write_policy.effective_writes_enabled:
        raise _refuse(locale, "inbox_writes_disabled", HTTPStatus.FORBIDDEN)
    if rec.before_hash is None:
        raise _refuse(locale, "inbox_revert_creation", HTTPStatus.CONFLICT)
    present = await _present(app, [rec.before_hash])
    if rec.before_hash not in present:
        raise _refuse(locale, "inbox_history_unavailable", HTTPStatus.CONFLICT)

    # The index is opened read-write around the revert, as a sync does, so the
    # reconcile that follows the write leaves the note indexed.
    db_path = sidecar_index_db(vault_root, settings=settings)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    await app.store.open(db_path)
    try:
        result = await revert_note_impl(
            app,
            note=rec.rel_path,
            to_hash=rec.before_hash,
            expected_hash=raw_expected,
            actor=COMPANION_REVERT_ACTOR,
            request_id=_revert_request_id(operation_id, raw_expected),
        )
    finally:
        await app.store.close()

    error = result.get("error")
    if isinstance(error, Mapping) and error.get("code") == _COMMITTED_INDEX_INCOMPLETE:
        return {
            "status": _STATUS_REVERTED,
            "rel_path": _redact_path(app, rec.rel_path),
            "content_hash": error.get("content_hash"),
            "indexed": False,
            "replayed": False,
        }
    if error is not None:
        raise _revert_failure(result, locale)
    return {
        "status": _STATUS_REVERTED,
        "rel_path": _redact_path(app, rec.rel_path),
        "content_hash": result.get("content_hash"),
        "indexed": bool(result.get("indexed", False)),
        "replayed": bool(result.get("replayed", False)),
    }
