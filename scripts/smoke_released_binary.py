#!/usr/bin/env python3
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
"""Run a freshly built binary as an MCP server and complete one tool round trip.

The release workflow only ran the binary with ``--help``, which touches the CLI
parser and nothing else. A one-file bundle fails at import time, on the user's
machine, when a module reached only through a dynamic import was not collected -
and ``--help`` returns before any of that is imported. This starts the server the
way a client does, indexes a throwaway vault, and reads a note back, so a bundle
that cannot serve is caught before the release is published rather than after.

It is deliberately not the Windows installation verifier: no install, no
registry, no user profile. It answers one question about one executable.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import StdioServerParameters, stdio_client
from mcp.client.session import ClientSession
from mcp.types import TextContent

_CANARY: str = "ReleaseSmokeCanary"
# A custom redaction pattern and a ripgrep path that cannot launch force the two
# runtime paths that import the ``regex`` module, so a bundle that did not collect
# it fails here instead of on the user's machine.
_REDACTION_CANARY: str = "ReleaseSmokeSecret42"
_REDACTION_PATTERN: str = r"ReleaseSmokeSecret[0-9]+"
_TIMEOUT_SECONDS: int = 180
_ENV_PREFIX: str = "DATACRON_"


def _inherited_env() -> dict[str, str]:
    """The caller's environment without any Datacron variable.

    A developer shell may export DATACRON_MEMORY_ROOT or DATACRON_WRITE_PATHS for a
    real vault; the smoke run must never reach it.
    """
    return {key: value for key, value in os.environ.items() if not key.startswith(_ENV_PREFIX)}


def _isolated_env(root: Path) -> dict[str, str]:
    """Environment for the server: temporary profile, no ripgrep, one custom pattern."""
    profile = root / "profile"
    profile.mkdir()
    return {
        "HOME": str(profile),
        "USERPROFILE": str(profile),
        "APPDATA": str(profile / "AppData"),
        "LOCALAPPDATA": str(profile / "Local"),
        "XDG_CONFIG_HOME": str(profile / "xdg"),
        "DATACRON_RIPGREP_PATH": str(root / "no-such-ripgrep"),
        "DATACRON_SECRET_REDACTION_PATTERNS": json.dumps([_REDACTION_PATTERN]),
    }


def _build_vault(root: Path) -> Path:
    """Write the smallest vault that proves retrieval works end to end."""
    vault = root / "vault"
    (vault / "notes").mkdir(parents=True)
    (vault / "notes" / "welcome.md").write_text(
        "# Welcome\n\n## Canary\n\n"
        + _CANARY
        + " must come back from a search. "
        + _REDACTION_CANARY
        + "\n",
        encoding="utf-8",
    )
    return vault


async def _round_trip(executable: Path, vault: Path, env: dict[str, str]) -> dict[str, Any]:
    """Start the binary over stdio and call the three tools a client starts with."""
    params = StdioServerParameters(
        command=str(executable), args=["mcp", "serve", "--vault", str(vault)], env=env
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = await session.list_tools()
        health = await session.call_tool("get_health", {})
        search = await session.call_tool("search_text", {"query": _CANARY})
        regex_search = await session.call_tool("search_regex", {"pattern": _CANARY})
        payloads = []
        texts: list[str] = []
        for response in (health, search, regex_search):
            first = response.content[0]
            if response.is_error or not isinstance(first, TextContent):
                raise RuntimeError("the released binary returned a tool error")
            texts.append(first.text)
            payloads.append(json.loads(first.text))
        if not payloads[1]["returned"]:
            raise RuntimeError("the released binary could not retrieve the canary note")
        if not payloads[2]["returned"]:
            raise RuntimeError("the released binary regex fallback returned nothing")
        # texts[0] is get_health; the two searches are the outputs that carry note text.
        if any(_REDACTION_CANARY in text for text in texts[1:]):
            raise RuntimeError("the released binary leaked a custom-pattern secret")
        return {
            "regex_fallback_returned": payloads[2]["returned"],
            "tools": len(tools.tools),
            "server_version": payloads[0]["server_version"],
            "returned": payloads[1]["returned"],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="the built datacron binary")
    arguments = parser.parse_args()
    executable = arguments.executable.expanduser().resolve()
    if not executable.is_file():
        print(f"No such executable: {executable}", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory() as workspace:
        vault = _build_vault(Path(workspace))
        env = _isolated_env(Path(workspace))
        indexed = subprocess.run(  # noqa: S603 - the executable is a resolved argument
            [str(executable), "index", "--vault", str(vault)],
            env={**_inherited_env(), **env},
            capture_output=True,
            text=True,
            check=False,
            timeout=_TIMEOUT_SECONDS,
        )
        if indexed.returncode != 0:
            print(indexed.stdout, file=sys.stderr)
            print(indexed.stderr, file=sys.stderr)
            print("the released binary could not index a fresh vault", file=sys.stderr)
            return 1
        try:
            evidence = asyncio.run(
                asyncio.wait_for(_round_trip(executable, vault, env), _TIMEOUT_SECONDS)
            )
        except (TimeoutError, RuntimeError, OSError) as exc:
            print(f"the released binary failed its MCP round trip: {exc}", file=sys.stderr)
            return 1

    print(json.dumps(evidence, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
