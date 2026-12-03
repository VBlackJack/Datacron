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
"""Argument-schema failures are returned as the Datacron JSON error contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mcp import MCPError
from mcp.client import Client
from mcp.types import CallToolResult, TextContent

from datacron.core.config import Settings
from datacron.mcp.guidance import ERROR_ACTIONS
from datacron.mcp.server import (
    INVALID_ARGUMENTS_MAX_ENTRIES,
    INVALID_ARGUMENTS_MAX_NAME_CHARS,
    DatacronApp,
    build_app,
    create_server,
)

_BODY_MARKER = "body-text-that-must-not-be-echoed"
_VALUE_MARKER = "value-that-must-not-be-echoed"
_WRONG_TYPE_VALUE = 12345678
_LONG_NAME_LENGTH = 500


def _app(tmp_path: Path) -> DatacronApp:
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    settings = Settings(read_paths=[vault], write_paths=[vault], vault_root=vault)
    return build_app(settings=settings, vault_root=vault)


async def _call(tmp_path: Path, tool: str, arguments: dict[str, Any]) -> tuple[CallToolResult, str]:
    async with Client(create_server(_app(tmp_path)), mode="auto") as client:
        result = await client.call_tool(tool, arguments)
    assert isinstance(result.content[0], TextContent)
    return result, result.content[0].text


async def test_a_wrong_type_lists_the_field_and_its_schema(tmp_path: Path) -> None:
    result, text = await _call(
        tmp_path, "get_note", {"id_or_path": "a.md", "heading_path": _WRONG_TYPE_VALUE}
    )
    assert result.is_error is True
    assert result.structured_content is None
    assert str(_WRONG_TYPE_VALUE) not in text
    error = json.loads(text)["error"]
    assert error["code"] == "invalid_arguments"
    assert error["type"] == "InvalidArgumentsError"
    assert error["next_action"] == ERROR_ACTIONS["invalid_arguments"]
    assert error["missing"] == []
    assert error["unexpected"] == []
    (field,) = error["fields"]
    assert field["name"] == "heading_path"
    assert field["problems"]
    assert "anyOf" in field["expected"]
    assert "title" not in field["expected"]
    assert "validation error" not in text


async def test_an_enum_mismatch_lists_the_allowed_values(tmp_path: Path) -> None:
    _, text = await _call(tmp_path, "get_note", {"id_or_path": "a.md", "format": "section"})
    (field,) = json.loads(text)["error"]["fields"]
    assert field["name"] == "format"
    assert "enum" in json.dumps(field["expected"])
    assert "metadata" in json.dumps(field["expected"])


async def test_missing_required_arguments_are_listed_without_bodies(tmp_path: Path) -> None:
    _, text = await _call(
        tmp_path, "create_note_ai", {"rel_path": "n.md", "title": "T", "body": _BODY_MARKER}
    )
    error = json.loads(text)["error"]
    assert {"origin", "confidence", "tags"} <= set(error["missing"])
    assert _BODY_MARKER not in text


async def test_a_renamed_argument_is_reported_as_missing_and_unexpected(tmp_path: Path) -> None:
    _, text = await _call(
        tmp_path,
        "patch_note_section",
        {
            "rel_path": "n.md",
            "heading_path": ["A"],
            "new_content": _VALUE_MARKER,
            "expected_hash": "0" * 64,
        },
    )
    error = json.loads(text)["error"]
    assert "heading" in error["missing"]
    assert error["unexpected"] == ["heading_path"]
    assert _VALUE_MARKER not in text


async def test_token_parameters_survive_default_redaction(tmp_path: Path) -> None:
    manifest_arguments = {
        "manifest_path": "m.yaml",
        "expected_manifest_sha256": "0" * 64,
        "mode": "validate",
    }
    for tool, parameter, extra in (
        ("contradiction_scan", "proposal_token", {}),
        ("apply_organization_manifest", "confirmation_token", manifest_arguments),
    ):
        _, text = await _call(tmp_path, tool, {**extra, parameter: 123})
        assert "[REDACTED]" not in text
        names = [field["name"] for field in json.loads(text)["error"]["fields"]]
        assert parameter in names


async def test_long_lists_are_capped_and_flagged(tmp_path: Path) -> None:
    extras = {f"extra_{index:02d}": index for index in range(INVALID_ARGUMENTS_MAX_ENTRIES + 3)}
    _, text = await _call(tmp_path, "get_note", {"id_or_path": 1, **extras})
    error = json.loads(text)["error"]
    assert len(error["unexpected"]) == INVALID_ARGUMENTS_MAX_ENTRIES
    assert error["truncated"] is True


async def test_unexpected_names_are_bounded_and_printable(tmp_path: Path) -> None:
    long_name = "x" * _LONG_NAME_LENGTH + "\x00"
    _, text = await _call(tmp_path, "get_note", {"id_or_path": 1, long_name: 1})
    (name,) = json.loads(text)["error"]["unexpected"]
    assert len(name) <= INVALID_ARGUMENTS_MAX_NAME_CHARS
    assert name.isprintable()


async def test_a_business_error_keeps_its_contract(tmp_path: Path) -> None:
    result, text = await _call(tmp_path, "get_note", {"id_or_path": "missing.md"})
    assert result.is_error is True
    payload = json.loads(text)["error"]
    assert payload.get("code") != "invalid_arguments"
    assert "fields" not in payload


async def test_an_unknown_tool_is_not_an_argument_error(tmp_path: Path) -> None:
    async with Client(create_server(_app(tmp_path)), mode="auto") as client:
        with pytest.raises(MCPError, match="no_such_tool"):
            await client.call_tool("no_such_tool", {})
