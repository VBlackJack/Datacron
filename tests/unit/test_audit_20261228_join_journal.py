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
"""A journal that another program holds is a retryable answer, not an internal error."""

from __future__ import annotations

import errno
import sys
from pathlib import Path
from typing import Any

import pytest

from datacron.core.config import Settings
from datacron.core.hashing import hash_text
from datacron.core.vault_writer import FilesystemVaultWriter
from datacron.mcp.server import DatacronApp
from datacron.mcp.tools.essential import _remember_impl

from .core.test_vault_writer import _operation_context
from .mcp.test_runbook_capture import _capture
from .test_audit_20261228_writer_retry import _FIELDS, _interrupted_capture, app

__all__ = ["app"]

_JOURNAL = "operations.jsonl"


def _hold_journal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse every open of the journal for reading, as a backup or a scanner does."""
    real_open = Path.open

    def open_held(self: Path, *args: Any, **kwargs: Any) -> Any:
        mode = args[0] if args else kwargs.get("mode", "r")
        if self.name == _JOURNAL and mode == "rb":
            raise PermissionError(errno.EACCES, "held")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_held)


async def test_a_held_journal_is_a_retryable_answer_for_runbook_capture(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-held")
    _hold_journal(monkeypatch)

    answer = await _capture(app, "error_fix", fields=_FIELDS, request_id="rb-held")

    assert answer["error"]["code"] == "recovery_required", answer
    assert answer["error"]["retryable"] is True


async def test_a_held_journal_is_a_retryable_answer_for_remember(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-held-2")
    _hold_journal(monkeypatch)

    answer = await _remember_impl(app, content="Rotate the certificate", request_id="rem-held")

    assert answer["error"]["code"] == "recovery_required", answer
    assert answer["error"]["retryable"] is True


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows reports a sharing violation")
@pytest.mark.parametrize("opening", [1, 2], ids=["key index", "backwards scan"])
async def test_a_journal_held_for_a_moment_does_not_fail_a_key_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opening: int
) -> None:
    settings = Settings(write_paths=[tmp_path])
    writer = FilesystemVaultWriter(tmp_path, settings)
    key = hash_text("key")
    await writer.write_note_atomic("a.md", "a\n", overwrite=False, operation=_operation_context())
    # Loads the tail and builds the key index up to here.
    assert await writer.latest_record_for_request(key) is None
    context = _operation_context()
    context = type(context)(
        **{**context.__dict__, "parameters": {**context.parameters, "request_key_hash": key}}
    )
    other = FilesystemVaultWriter(tmp_path, settings)
    await other.write_note_atomic("b.md", "b\n", overwrite=False, operation=context)
    real_open = Path.open
    opened: list[str] = []

    def open_held(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == _JOURNAL:
            opened.append("open")
            if len(opened) == opening:
                raise PermissionError(errno.EACCES, "held")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_held)

    record = await writer.latest_record_for_request(key)

    assert record is not None
    assert record.rel_path == "b.md"
    assert len(opened) > opening
