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
"""get_note accepts a string heading_path and explains section and as_of failures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.client import Client
from mcp.types import TextContent

from datacron.core.config import Settings
from datacron.mcp.guidance import ERROR_ACTIONS
from datacron.mcp.server import DatacronApp, build_app, create_server
from datacron.mcp.tools.read import HEADING_PATH_CANDIDATE_LIMIT

_NOTE = "note.md"
_TWICE = 2
_MANY_TOP_SECTIONS = HEADING_PATH_CANDIDATE_LIMIT + 3


def _app(tmp_path: Path, **overrides: Any) -> DatacronApp:
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    settings = Settings(read_paths=[vault], write_paths=[vault], vault_root=vault, **overrides)
    return build_app(settings=settings, vault_root=vault)


def _write(tmp_path: Path, name: str, text: str) -> None:
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    (vault / name).write_bytes(text.encode())


async def _get(app: DatacronApp, **arguments: Any) -> dict[str, Any]:
    async with Client(create_server(app), mode="auto") as client:
        result = await client.call_tool("get_note", {"id_or_path": _NOTE, **arguments})
    assert isinstance(result.content[0], TextContent)
    payload: dict[str, Any] = json.loads(result.content[0].text)
    return payload


async def test_a_string_trail_returns_the_same_section_as_the_list(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# Welcome\nintro\n## Part A\nbody A\n## Part B\nbody B\n")
    app = _app(tmp_path)
    as_string = await _get(app, heading_path="Welcome / Part A")
    as_list = await _get(app, heading_path=["Welcome", "Part A"])
    assert as_string["section"] == as_list["section"]
    assert as_string["section"]["heading_path"] == ["Welcome", "Part A"]
    assert as_string["content"] == as_list["content"]
    assert "body A" in as_string["content"]


async def test_a_json_array_string_still_works(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# Welcome\n## Part A\nbody A\n")
    payload = await _get(_app(tmp_path), heading_path=json.dumps(["Welcome", "Part A"]))
    assert payload["section"]["heading_path"] == ["Welcome", "Part A"]


async def test_a_heading_containing_the_separator_matches_both_forms(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# Root\n## CI / CD\npipeline\n")
    app = _app(tmp_path)
    as_string = await _get(app, heading_path="Root / CI / CD")
    as_list = await _get(app, heading_path=["Root", "CI / CD"])
    assert as_string["section"]["heading_path"] == ["Root", "CI / CD"]
    assert as_string["section"] == as_list["section"]


async def test_a_string_matching_two_ancestries_needs_the_occurrence(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# Root\n## Part\nfirst\n## Part\nsecond\n")
    app = _app(tmp_path)
    refused = await _get(app, heading_path="Root / Part")
    error = refused["error"]
    assert error["code"] == "heading_path_ambiguous"
    assert error["next_action"] == ERROR_ACTIONS["heading_path_ambiguous"]
    assert error["candidate_count"] == _TWICE
    assert [item["heading_occurrence"] for item in error["candidates"]] == [1, 2]
    assert all(item["heading_path"] == ["Root", "Part"] for item in error["candidates"])
    chosen = await _get(app, heading_path="Root / Part", heading_occurrence=_TWICE)
    assert chosen["section"]["heading_occurrence"] == _TWICE
    assert "second" in chosen["content"]


async def test_ambiguous_candidates_work_as_is_in_list_form(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# A / B\nfirst\n# A\n## B\nsecond\n")
    app = _app(tmp_path)
    refused = await _get(app, heading_path="A / B")
    error = refused["error"]
    assert error["code"] == "heading_path_ambiguous"
    assert error["candidate_count"] == _TWICE
    for item in error["candidates"]:
        chosen = await _get(
            app,
            heading_path=item["heading_path"],
            heading_occurrence=item["heading_occurrence"],
        )
        assert chosen["section"]["heading_path"] == item["heading_path"]


async def test_a_path_missing_its_top_heading_lists_the_full_trail(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# Welcome\n## Part A\nbody\n")
    error = (await _get(_app(tmp_path), heading_path=["Part A"]))["error"]
    assert error["code"] == "heading_path_not_found"
    assert error["next_action"] == ERROR_ACTIONS["heading_path_not_found"]
    assert error["candidates"] == [
        {"heading_path": ["Welcome", "Part A"], "heading_occurrence": 1, "selection_ready": True}
    ]
    assert error["candidate_count"] == 1
    assert "Welcome" not in error["message"]
    assert "Part A" not in error["message"]


async def test_a_string_with_no_leaf_match_lists_shallow_trails(tmp_path: Path) -> None:
    sections = "".join(
        f"# Top {n}\n## Child {n}\n### Deep {n}\n" for n in range(_MANY_TOP_SECTIONS)
    )
    _write(tmp_path, _NOTE, sections)
    error = (await _get(_app(tmp_path), heading_path="Nowhere / Missing"))["error"]
    assert error["code"] == "heading_path_not_found"
    assert error["candidate_count"] == _MANY_TOP_SECTIONS * _TWICE
    assert len(error["candidates"]) == HEADING_PATH_CANDIDATE_LIMIT
    assert all(len(item["heading_path"]) <= _TWICE for item in error["candidates"])


async def test_the_leaf_match_is_case_insensitive(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# Root\n## Part A\nx\n## Other\ny\n")
    error = (await _get(_app(tmp_path), heading_path="part a"))["error"]
    assert [item["heading_path"] for item in error["candidates"]] == [["Root", "Part A"]]


async def test_a_candidate_never_leaks_a_secret_visible_only_with_context(
    tmp_path: Path,
) -> None:
    _write(tmp_path, _NOTE, "# Root\nBEGIN_SECRET\n## HiddenValue\nbody\nEND_SECRET\n")
    app = _app(tmp_path, secret_redaction_patterns=[r"(?s)BEGIN_SECRET(?P<secret>.*?)END_SECRET"])
    payload = await _get(app, heading_path=["HiddenValue"])
    error = payload["error"]
    assert error["code"] == "heading_path_not_found"
    assert "HiddenValue" not in json.dumps(payload)
    nested = [item for item in error["candidates"] if len(item["heading_path"]) == _TWICE]
    assert [item["heading_path"] for item in nested] == [["Root", "[REDACTED]"]]
    assert nested[0]["selection_ready"] is False


async def test_an_unparsable_as_of_names_the_accepted_forms(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# Root\nbody\n")
    error = (await _get(_app(tmp_path), as_of="yesterday"))["error"]
    assert "ISO 8601" in error["message"]
    assert "2026-12-01" in error["message"]
    assert "UTC" in error["message"]
    assert "isoformat" not in error["message"]


async def test_an_empty_or_blank_string_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, _NOTE, "# Root\nbody\n")
    app = _app(tmp_path)
    for blank in ("", "   "):
        payload = await _get(app, heading_path=blank)
        assert "error" in payload
        assert "code" not in payload["error"]


async def test_the_input_schema_accepts_a_string_heading_path(tmp_path: Path) -> None:
    tools = {tool.name: tool for tool in await create_server(_app(tmp_path)).list_tools()}
    options = tools["get_note"].input_schema["properties"]["heading_path"]["anyOf"]
    assert {"type": "string"} in options
    assert any(option.get("type") == "array" for option in options)
