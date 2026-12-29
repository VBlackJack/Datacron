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
"""Optional durable replay semantics for ordinary note tools."""

from __future__ import annotations

import inspect
import json
import re
import time
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import TYPE_CHECKING, Any, ParamSpec, overload

from datacron.core.hashing import hash_text
from datacron.core.vault_writer import WriteConflictError
from datacron.core.write_request import ACTIVE_WRITE_REQUEST, ReplayedWriteError, WriteRequest
from datacron.mcp.tools.payloads import _error_response

if TYPE_CHECKING:
    from datacron.core.operation_log import OperationRecord
    from datacron.core.protocols import VaultWriter

_P = ParamSpec("_P")
_REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_REQUEST_FINGERPRINT_PARAMETER = "request_fingerprint"
_REFUSAL_REQUEST_REUSED = "request_id was already used with different arguments"


async def journal_replay(
    writer: VaultWriter,
    format_replay: Callable[[OperationRecord], dict[str, Any]],
) -> dict[str, Any] | None:
    """Answer a retried request from ``writer``'s journal tail before resolving anything."""
    request = ACTIVE_WRITE_REQUEST.get()
    if request is None:
        return None
    record = await writer.latest_record_for_request(request.key_hash)
    if record is None and await writer.settle_pending_request(request.key_hash):
        # The first call replaced the note and stopped before its journal record.
        record = await writer.latest_record_for_request(request.key_hash)
    if record is None:
        return None
    if record.parameters.get(_REQUEST_FINGERPRINT_PARAMETER) != request.fingerprint:
        raise WriteConflictError(_REFUSAL_REQUEST_REUSED)
    request.record = record
    return {
        "rel_path": record.rel_path,
        "operation_id": record.operation_id,
        "content_hash": record.after_hash,
        "indexed": False,
        **format_replay(record),
        "replayed": True,
    }


async def latest_operation_id(
    writer: VaultWriter,
    rel_path: str,
    content_hash: str,
) -> str | None:
    """Return the journal tail operation ID matching ``rel_path`` and ``content_hash``."""
    try:
        record = await writer.latest_record_for_path(rel_path)
    except Exception:
        return None
    if record is not None and record.after_hash == content_hash:
        return record.operation_id
    return None


@overload
def replayable_write(
    function: Callable[_P, Awaitable[dict[str, Any]]],
    *,
    format_replay: None = None,
) -> Callable[_P, Awaitable[dict[str, Any]]]: ...


@overload
def replayable_write(
    function: None = None,
    *,
    format_replay: Callable[[OperationRecord], dict[str, Any]] | None = None,
) -> Callable[
    [Callable[_P, Awaitable[dict[str, Any]]]], Callable[_P, Awaitable[dict[str, Any]]]
]: ...


def replayable_write(
    function: Callable[_P, Awaitable[dict[str, Any]]] | None = None,
    *,
    format_replay: Callable[[OperationRecord], dict[str, Any]] | None = None,
) -> (
    Callable[_P, Awaitable[dict[str, Any]]]
    | Callable[[Callable[_P, Awaitable[dict[str, Any]]]], Callable[_P, Awaitable[dict[str, Any]]]]
):
    """Bind exact tool arguments to a request key without persisting their contents."""

    def decorate(
        target_fn: Callable[_P, Awaitable[dict[str, Any]]],
    ) -> Callable[_P, Awaitable[dict[str, Any]]]:
        signature = inspect.signature(target_fn)

        @wraps(target_fn)
        async def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> dict[str, Any]:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            request_id = bound.arguments.get("request_id")
            if request_id is None:
                return await target_fn(*args, **kwargs)
            tool = target_fn.__name__.removeprefix("_").removesuffix("_impl")
            if not isinstance(request_id, str) or _REQUEST_ID.fullmatch(request_id) is None:
                return _error_response(
                    tool,
                    ValueError("request_id must contain 1-128 ASCII identifier characters"),
                    time.perf_counter(),
                )
            parameters = {
                k: v for k, v in bound.arguments.items() if k not in {"app", "actor", "request_id"}
            }
            if tool == "set_frontmatter":
                for added_field in ("last_id", "archived"):
                    if parameters.get(added_field) is None:
                        parameters.pop(added_field, None)
            fingerprint = hash_text(
                json.dumps(
                    {"tool": tool, "arguments": parameters},
                    sort_keys=True,
                    ensure_ascii=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            )
            request = WriteRequest(hash_text(request_id), fingerprint)
            token = ACTIVE_WRITE_REQUEST.set(request)
            try:
                try:
                    result = await target_fn(*args, **kwargs)
                except ReplayedWriteError as replay:
                    # A historical receipt is not a claim about today's note/index.
                    result = {
                        "content_hash": replay.record.after_hash,
                        "indexed": False,
                        "replayed": True,
                    }
                    if format_replay is not None:
                        result.update(format_replay(replay.record))
                if request.record is not None:
                    target = result.get("error", result)
                    target.update(
                        operation_id=request.record.operation_id,
                        committed=True,
                        rel_path=request.record.rel_path,
                    )
                    target.setdefault("replayed", False)
                return result
            finally:
                ACTIVE_WRITE_REQUEST.reset(token)

        return wrapped

    if function is not None:
        return decorate(function)
    return decorate
