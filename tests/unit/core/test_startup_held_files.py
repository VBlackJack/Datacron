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
"""The server answers ``initialize`` while a file its recovery needs is held."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import Implementation

from .test_batch_transaction import (
    _SECOND_ID,
    _leave_pending,
    _move_bundle_with_sidecar,
    _note,
    _pending_path,
)
from .test_vault_writer import _operation_context, _writer
from .test_write_path_held_handles import _SHARE_NOTHING, _SHARE_READ_WRITE, _open_handle

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing")

_STARTUP_TIMEOUT_SECONDS = 60
_ENTRY_COMMAND = "from datacron.cli import mcp_entry; mcp_entry()"


def _environment(vault: Path, log_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["DATACRON_VAULT_ROOT"] = str(vault)
    env["DATACRON_READ_PATHS"] = str(vault)
    env["DATACRON_WRITE_PATHS"] = str(vault)
    env["DATACRON_LOG_DIR"] = str(log_dir)
    env["DATACRON_LOG_LEVEL"] = "WARNING"
    env.pop("DATACRON_TOOL_PROFILE", None)
    env.pop("DATACRON_RUNBOOK_VAULT", None)
    return env


@pytest.mark.parametrize("held", ["journal", "move-source"])
async def test_the_server_starts_and_recovers_once_the_file_is_free(
    tmp_path: Path, held: str
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    writer = _writer(vault)
    # It carries its own id: a read must not add a sidecar entry, which would
    # rightly block the pending batch.
    await writer.write_note_atomic(
        "first.md",
        _note(_SECOND_ID, "First").decode("utf-8"),
        overwrite=False,
        operation=_operation_context(),
    )
    bundle = _move_bundle_with_sidecar(vault)
    await _leave_pending(writer, bundle)
    if held == "journal":
        close = _open_handle(vault / ".datacron" / "oplog" / "operations.jsonl", _SHARE_NOTHING)
    else:
        close = _open_handle(vault / "notes" / "old.md", _SHARE_READ_WRITE)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", _ENTRY_COMMAND],
        env=_environment(vault, tmp_path / "logs"),
    )
    client = Client(
        stdio_client(params),
        mode="auto",
        client_info=Implementation(name="held-files-test", version="1.0"),
    )
    released = False

    async def talk() -> None:
        nonlocal released
        async with client:
            read = await client.call_tool("get_note", {"id_or_path": "first.md"})
            assert not read.is_error
            close()
            released = True
            written = await client.call_tool(
                "create_note_ai",
                {
                    "rel_path": "after.md",
                    "title": "After",
                    "body": "later",
                    "origin": "ai",
                    "confidence": "high",
                    "tags": ["test"],
                },
            )
            assert not written.is_error, written.content

    try:
        await asyncio.wait_for(talk(), _STARTUP_TIMEOUT_SECONDS)
    finally:
        if not released:
            close()

    assert not _pending_path(vault, bundle).exists()
    assert sorted(path.name for path in (vault / "notes").glob("*.md")) == ["new.md"]
