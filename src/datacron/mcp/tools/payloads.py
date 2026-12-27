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
"""Shared response bounds, audit, redaction, and sanitization helpers."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Final
from uuid import uuid4

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import TOKEN_ESTIMATE_CHARS_PER_TOKEN
from datacron.core.durability import RecoveryDeferredError
from datacron.core.logger import get_logger
from datacron.core.paths import (
    effective_extra_read_vaults,
    normalize_rel_path_key,
    note_source_vault,
)
from datacron.core.scope import admits_note_path
from datacron.core.vault_writer import VaultLockBusyError
from datacron.mcp.bounds import bounded_count as _bounded_count
from datacron.mcp.guidance import ERROR_ACTIONS
from datacron.mcp.sandbox import (
    sanitize_metadata_value,
)
from datacron.mcp.tool_contract import EXTRA_SOURCE_VAULT

__all__ = ["_bounded_count"]

if TYPE_CHECKING:
    from datacron.mcp.server import DatacronApp

_LOGGER = get_logger("datacron.mcp.tools")
_INTERNAL_ERROR_CODE: Final[str] = "internal_error"
VAULT_LOCK_BUSY_CODE: Final[str] = "vault_lock_busy"
VAULT_LOCK_BUSY_MESSAGE: Final[str] = (
    "the vault write lock is held by another Datacron writer; nothing was written, retry shortly"
)
MAX_FRONTMATTER_FILTER_PAIRS: Final[int] = 8


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // TOKEN_ESTIMATE_CHARS_PER_TOKEN)


def _error_response(tool: str, exc: BaseException, started: float, **fields: Any) -> dict[str, Any]:
    lock_busy = isinstance(exc, VaultLockBusyError)
    message = VAULT_LOCK_BUSY_MESSAGE if lock_busy else sanitize_metadata_value(str(exc))
    _audit(tool, started, error=type(exc).__name__, error_message=message, **fields)
    error: dict[str, Any] = {
        "type": type(exc).__name__,
        "message": message,
    }
    if lock_busy:
        # Contention with another Datacron writer, not a fault: nothing was written
        # and the same call can simply be repeated. It surfaced as internal_error.
        error["retryable"] = True
    deferred = isinstance(exc, RecoveryDeferredError)
    if deferred:
        error["retryable"] = True
    code = VAULT_LOCK_BUSY_CODE if lock_busy else getattr(exc, "code", None)
    if code is not None:
        error["code"] = code
    action = ERROR_ACTIONS.get("recovery_deferred" if deferred else code or type(exc).__name__)
    if action:
        error["next_action"] = action
    return {"error": error}


_INTERNAL_CAUSES: ContextVar[list[BaseException] | None] = ContextVar(
    "datacron_internal_causes", default=None
)


@contextmanager
def collect_internal_causes() -> Iterator[list[BaseException]]:
    """Collect what the opaque ``internal error`` answers of this scope hide.

    For a caller on this machine that has to name a way out. Nothing is added to
    any answer: the causes stay in the process.
    """
    found: list[BaseException] = []
    token = _INTERNAL_CAUSES.set(found)
    try:
        yield found
    finally:
        _INTERNAL_CAUSES.reset(token)


def _internal_error_response(tool: str, started: float, **fields: Any) -> dict[str, Any]:
    """Log the real cause locally, and return a payload that can be joined to it.

    Nothing about the host filesystem leaves the MCP surface: no ``errno``, no
    ``winerror``, no path, no strerror. That opacity is deliberate and unchanged.

    What was missing was any way to connect an opaque ``internal error`` to the
    local log line that does carry the detail, so whoever hit one had nowhere to go
    and nothing to quote. ``correlation_id`` is that join, and ``code`` makes the
    class of failure stable enough to branch on without parsing prose.

    Call this from inside an ``except`` block: the traceback comes from the live
    exception context.
    """
    correlation_id = uuid4().hex[:12]
    causes = _INTERNAL_CAUSES.get()
    cause = sys.exc_info()[1]
    if causes is not None and cause is not None:
        causes.append(cause)
    _LOGGER.exception("%s failed correlation_id=%s %s", tool, correlation_id, fields or "")
    payload = _error_response(
        tool,
        RuntimeError("internal error"),
        started,
        correlation_id=correlation_id,
        **fields,
    )
    payload["error"]["code"] = _INTERNAL_ERROR_CODE
    payload["error"]["correlation_id"] = correlation_id
    payload["error"]["next_action"] = ERROR_ACTIONS[_INTERNAL_ERROR_CODE]
    return payload


def _audit(tool: str, started: float, **fields: Any) -> None:
    duration_ms = (time.perf_counter() - started) * 1000.0
    rendered = " ".join(f"{key}={value!r}" for key, value in fields.items() if value is not None)
    _LOGGER.info("AUDIT tool=%s duration_ms=%.2f %s", tool, duration_ms, rendered)


def _journal_path_key(app: DatacronApp) -> Callable[[str], str]:
    """Return what two spellings of one note path have in common on this volume."""
    fold_case = filesystem_folds_case(app.vault_root)

    def key(rel_path: str) -> str:
        collapsed = PurePosixPath(rel_path.replace("\\", "/")).as_posix()
        return normalize_rel_path_key(collapsed, fold_case=fold_case)

    return key


def _journal_path_matcher(app: DatacronApp, reference: str) -> Callable[[str], bool]:
    """Return a test for journal paths naming the note a client typed as ``reference``.

    The reference is admitted exactly as typed before it is normalized: the key
    drops outer slashes, which would otherwise turn an absolute or network path
    into an accepted one. The note need not exist, since its records outlive it.
    """
    if not admits_note_path(app.scope, reference):
        return lambda rel_path: rel_path == reference
    key = _journal_path_key(app)
    wanted = key(reference)
    return lambda rel_path: key(rel_path) == wanted


def _validate_frontmatter_filter(
    frontmatter: dict[str, str] | None,
) -> tuple[BaseException, dict[str, object]] | None:
    """Return the validation error for a top-level frontmatter filter, or ``None``.

    Shared by every tool that accepts the ``list_notes`` filter shape so the
    pair ceiling and the non-empty key rule stay identical across tools.
    """
    if frontmatter and len(frontmatter) > MAX_FRONTMATTER_FILTER_PAIRS:
        return (
            ValueError(f"frontmatter must contain at most {MAX_FRONTMATTER_FILTER_PAIRS} pairs"),
            {"frontmatter_pair_count": len(frontmatter)},
        )
    if frontmatter and any(not key.strip() for key in frontmatter):
        return ValueError("frontmatter keys must be non-empty"), {
            "frontmatter_pair_count": len(frontmatter)
        }
    return None


def _redact_retrieval_text(app: DatacronApp, value: str) -> str:
    if not app.secret_redactor.retrieval_enabled(app.settings):
        return value
    return app.secret_redactor.redact_text(value)


def _sanitize_retrieval_metadata(app: DatacronApp, value: str) -> str:
    return sanitize_metadata_value(_redact_retrieval_text(app, value))


def _note_source(app: DatacronApp, rel_path: str) -> dict[str, Any]:
    """Return the ``source_vault`` provenance of ``rel_path``, and its mount when extra.

    A note served from a ``DATACRON_EXTRA_READ_VAULTS`` mount reported ``docs``,
    which the documentation says it does not: the field is how a caller tells the
    primary vault from a read-only secondary mount. The mount table is the one the
    scope serves, resolved from the application settings for this vault root.
    """
    mounts = app.settings.extra_read_vaults
    if mounts:
        first_part = rel_path.strip().replace("\\", "/").lstrip("/").split("/", 1)[0].casefold()
        if any(prefix.casefold() == first_part for prefix in mounts):
            active = effective_extra_read_vaults(app.vault_root, settings=app.settings)
            for prefix in active:
                if prefix.casefold() == first_part:
                    return {"source_vault": EXTRA_SOURCE_VAULT, "source_mount": prefix}
    return {"source_vault": note_source_vault(rel_path)}


def _sanitize_optional_retrieval_metadata(
    app: DatacronApp,
    value: str | None,
) -> str | None:
    return _sanitize_retrieval_metadata(app, value) if value is not None else None
