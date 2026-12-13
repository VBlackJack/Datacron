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
"""Optional end-to-end MCP transport used by the local eval smoke mode."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import TextContent

from datacron.core.config import Settings
from datacron.eval.harness import ToolSearch

__all__ = ["e2e_search_transport"]


@asynccontextmanager
async def e2e_search_transport(
    vault_root: Path,
    settings: Settings,
) -> AsyncIterator[ToolSearch]:
    """Yield a search callback backed by one initialized stdio session.

    Uses ``search_text`` when available, and falls back to ``recall`` when the
    active tool profile (for example ``essential``) omits ``search_text``.
    """
    params = _server_parameters(vault_root, settings)
    async with Client(stdio_client(params), mode="auto") as session:
        tools_response = await session.list_tools()
        available_tools = {tool.name for tool in tools_response.tools}
        use_recall = "search_text" not in available_tools and "recall" in available_tools

        async def _search(query: str, limit: int) -> dict[str, Any]:
            if use_recall:
                response = await session.call_tool(
                    "recall",
                    {"question": query, "limit": limit},
                )
                if response.is_error:
                    raise RuntimeError(f"MCP recall failed: {_response_text(response.content)}")
                payload = json.loads(_response_text(response.content))
                if not isinstance(payload, dict):
                    raise TypeError("MCP recall returned a non-object JSON payload")
                return _normalize_recall_payload(payload)
            response = await session.call_tool(
                "search_text",
                {"query": query, "limit": limit},
            )
            if response.is_error:
                raise RuntimeError(f"MCP search_text failed: {_response_text(response.content)}")
            payload = json.loads(_response_text(response.content))
            if not isinstance(payload, dict):
                raise TypeError("MCP search_text returned a non-object JSON payload")
            return payload

        yield _search


def _normalize_recall_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Adapt ``recall`` items so eval metrics read ``note_rel_path`` uniformly."""
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return payload
    normalized: list[Any] = []
    for item in raw_results:
        if (
            isinstance(item, dict)
            and "note_rel_path" not in item
            and isinstance(item.get("rel_path"), str)
        ):
            normalized.append({**item, "note_rel_path": item["rel_path"]})
        else:
            normalized.append(item)
    return {**payload, "results": normalized}


def _server_parameters(vault_root: Path, settings: Settings) -> StdioServerParameters:
    """Launch the project server with the effective eval settings."""
    env = dict(os.environ)
    read_paths = settings.read_paths or [vault_root]
    env.update(
        {
            "DATACRON_VAULT_ROOT": str(vault_root),
            "DATACRON_READ_PATHS": os.pathsep.join(str(path) for path in read_paths),
            "DATACRON_WRITE_PATHS": os.pathsep.join(str(path) for path in settings.write_paths),
            "DATACRON_READ_ONLY": str(settings.read_only).lower(),
            "DATACRON_TOOL_PROFILE": settings.tool_profile,
            "DATACRON_MAX_RESULT_COUNT": str(settings.max_result_count),
            "DATACRON_MAX_RESULT_TOKENS": str(settings.max_result_tokens),
            "DATACRON_LOG_DIR": str(settings.log_dir),
            "DATACRON_LOG_LEVEL": settings.log_level,
            "PYTHONUNBUFFERED": "1",
        }
    )
    if settings.memory_root is not None:
        env["DATACRON_MEMORY_ROOT"] = str(settings.memory_root)
    else:
        env.pop("DATACRON_MEMORY_ROOT", None)
    if settings.extra_read_vaults:
        env["DATACRON_EXTRA_READ_VAULTS"] = os.pathsep.join(
            f"{name}={path}" for name, path in settings.extra_read_vaults.items()
        )
    else:
        env.pop("DATACRON_EXTRA_READ_VAULTS", None)
    return StdioServerParameters(
        command=sys.executable,
        args=["-c", "from datacron.cli import mcp_entry; mcp_entry()"],
        env=env,
    )


def _response_text(content: list[Any]) -> str:
    """Extract the JSON text block emitted by an MCPServer dictionary result."""
    for block in content:
        if isinstance(block, TextContent):
            return block.text
    raise TypeError("MCP search_text response contains no text block")


ToolCall = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


@asynccontextmanager
async def e2e_tool_transport(vault_root: Path, settings: Settings) -> AsyncIterator[ToolCall]:
    """Open a fresh process for a multi-turn protocol scenario, including tool errors."""
    async with Client(
        stdio_client(_server_parameters(vault_root, settings)), mode="auto"
    ) as session:

        async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            response = await session.call_tool(name, arguments)
            payload = json.loads(_response_text(response.content))
            if not isinstance(payload, dict):
                raise TypeError("MCP tool returned a non-object JSON payload")
            return payload

        yield call
