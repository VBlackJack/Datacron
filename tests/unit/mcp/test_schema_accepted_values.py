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
"""Schemas name the values a caller would otherwise learn from a refusal."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from datacron.core.config import (
    ESSENTIAL_REMEMBER_KINDS,
    RUNBOOK_CAPTURE_KINDS,
    TOOL_PROFILE_ESSENTIAL,
    Settings,
)
from datacron.mcp.server import build_app, create_server
from datacron.mcp.tools.runbook import register_runbook_tools


async def test_remember_publishes_its_kinds(tmp_path: Path) -> None:
    settings = Settings(
        read_paths=[tmp_path],
        write_paths=[tmp_path],
        vault_root=tmp_path,
        tool_profile=TOOL_PROFILE_ESSENTIAL,
    )
    server = create_server(build_app(settings=settings, vault_root=tmp_path))
    tools = {tool.name: tool for tool in await server.list_tools()}

    schema = tools["remember"].input_schema["properties"]["kind"]

    assert schema["enum"] == list(ESSENTIAL_REMEMBER_KINDS)


async def test_runbook_capture_publishes_kinds_and_fields(tmp_path: Path) -> None:
    server: MCPServer[Any] = MCPServer("schema")
    settings = Settings(read_paths=[tmp_path], vault_root=tmp_path)
    app = build_app(settings=settings, vault_root=tmp_path)
    register_runbook_tools(server, app, annotations=ToolAnnotations())
    [tool] = await server.list_tools()

    properties = tool.input_schema["properties"]

    assert properties["kind"]["enum"] == list(RUNBOOK_CAPTURE_KINDS)
    fields = properties["fields"]["description"]
    assert "error_fix: fix, symptom [cause]" in fields
    assert all(f"{kind}: " in fields for kind in RUNBOOK_CAPTURE_KINDS)
