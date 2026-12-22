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
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import Implementation

from datacron.core.hashing import derive_note_id

from .test_batch_transaction import (
    _FIRST_ID,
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
_CLI_COMMAND = "from datacron.cli import app; app()"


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


async def _run_cli(vault: Path, log_dir: Path, *arguments: str) -> tuple[int | None, str]:
    """Run the real command and return its exit code and everything it printed."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _CLI_COMMAND,
        *arguments,
        env=_environment(vault, log_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await process.communicate()
    return process.returncode, output.decode("utf-8", errors="replace")


def _new_note(rel_path: str) -> dict[str, Any]:
    return {
        "rel_path": rel_path,
        "title": "New",
        "body": "later",
        "origin": "ai",
        "confidence": "high",
        "tags": ["test"],
    }


def _note_id(result: Any) -> str:
    match = re.search(r"[0-9A-HJKMNP-TV-Z]{26}", str(result.content))
    assert match is not None, result.content
    return match.group(0)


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
    # No frontmatter id and no sidecar entry: reading it gives it one.
    (vault / "plain.md").write_bytes(b"# Plain\n")
    bundle = _move_bundle_with_sidecar(vault)
    sidecar = vault / ".datacron" / "ulids.json"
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
            # Recovery may already have rolled part of the batch forward.
            sidecar_at_start = sidecar.read_bytes()
            read = await client.call_tool("get_note", {"id_or_path": "plain.md"})
            assert not read.is_error, read.content
            assert sidecar.read_bytes() == sidecar_at_start
            refused = await client.call_tool("create_note_ai", _new_note("during.md"))
            assert "recovery_required" in str(refused.content), refused.content
            assert "'retryable': True" in str(refused.content) or (
                '"retryable": true' in str(refused.content)
            ), refused.content
            health = await client.call_tool("get_health", {})
            assert '"pending_batch": true' in str(health.content).replace("\\n", " "), (
                health.content
            )
            close()
            released = True
            written = await client.call_tool("create_note_ai", _new_note("after.md"))
            assert not written.is_error, written.content
            again = await client.call_tool("get_note", {"id_or_path": "plain.md"})
            assert _note_id(again) == _note_id(read) == derive_note_id("plain.md")

    try:
        await asyncio.wait_for(talk(), _STARTUP_TIMEOUT_SECONDS)
    finally:
        if not released:
            close()

    assert not _pending_path(vault, bundle).exists()
    mappings = json.loads(sidecar.read_text(encoding="utf-8"))
    assert mappings["notes/new.md"] == _FIRST_ID
    assert "notes/old.md" not in mappings
    assert sorted(path.name for path in (vault / "notes").glob("*.md")) == ["new.md"]
