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
"""No command ends in a traceback, or quotes VAULT.yaml, when that file is faulty."""

from __future__ import annotations

import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner, Result

from datacron import cli

_MARKER = "hunter2-do-not-show"
_FAULTS: dict[str, bytes] = {
    "scanner": f'key: "{_MARKER}\n'.encode(),
    "schema": f"vault_id: [{_MARKER}]\n".encode(),
    "not-utf8": f"key: {_MARKER} caf\u00e9\n".encode("cp1252"),
}
_HASH = "0" * 64

# Commands that are given no vault, so they have no VAULT.yaml to read.
_READS_NO_VAULT: frozenset[str] = frozenset(
    {
        "backup schedule",
        "backup verify",
        "demo",
        "installer-probe",
        "policy schema",
        "policy show",
        "policy validate",
        "protocol install",
        "protocol status",
        "protocol uninstall",
        "restore",
        "search",
        "template schema",
        "template validate",
    }
)


class _Paths:
    """The files the commands below are pointed at."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.vault = tmp_path / "vault"
        self.config = self.vault / ".datacron" / "VAULT.yaml"
        self.options = tmp_path / "options.json"
        self.questions = tmp_path / "questions.yaml"
        self.glossary = tmp_path / "glossary.csv"


def _on_vault(*words: str) -> Callable[[_Paths], list[str | Path]]:
    """A command that needs nothing but the vault, plus the words given."""
    return lambda paths: [*words, "--vault", paths.vault]


# Every other command, with what it needs to get as far as it can on a vault.
_COMMANDS: dict[str, Callable[[_Paths], list[str | Path]]] = {
    "audit export": _on_vault("audit", "export"),
    "backup configure": lambda p: [
        "backup",
        "configure",
        "--vault",
        p.vault,
        "--destination",
        p.tmp / "backups",
        "--acknowledge-cleartext",
        "--yes",
    ],
    "backup list": _on_vault("backup", "list"),
    "backup run": _on_vault("backup", "run"),
    "backup status": _on_vault("backup", "status"),
    "check": _on_vault("check"),
    "companion": _on_vault("companion", "--no-browser"),
    "compact-memory": _on_vault("compact-memory", "--apply"),
    "config get": _on_vault("config", "get"),
    "config set": _on_vault("config", "set", "--values-json", "{}"),
    "doctor": _on_vault("doctor"),
    "eval": lambda p: ["eval", "--questions", p.questions, "--vault", p.vault],
    "export": lambda p: ["export", p.tmp / "out.zip", "--vault", p.vault],
    "glossary import": lambda p: ["glossary", "import", p.glossary, "--vault", p.vault],
    "graph-health": _on_vault("graph-health"),
    "import": lambda p: ["import", p.tmp / "in.zip", "--vault", p.tmp / "restored"],
    "index": _on_vault("index"),
    "init": lambda p: ["init", p.vault, "--force"],
    "library audit": lambda p: ["library", "audit", "--options", p.options, "--vault", p.vault],
    "library check": lambda p: ["library", "check", "--output", p.tmp / "out", "--vault", p.vault],
    "library prepare": lambda p: [
        "library",
        "prepare",
        "--options",
        p.options,
        "--output",
        p.tmp / "out",
        "--vault",
        p.vault,
    ],
    "library split": lambda p: [
        "library",
        "split",
        "--options",
        p.options,
        "--source",
        "a.md",
        "--vault",
        p.vault,
    ],
    "mcp install": lambda p: [
        "mcp",
        "install",
        "--client",
        "claude-desktop",
        "--config-path",
        p.tmp / "client.json",
        "--vault",
        p.vault,
    ],
    "mcp serve": _on_vault("mcp", "serve"),
    "migrate-memory": lambda p: [
        "migrate-memory",
        "--vault",
        p.vault,
        "--memory-vault",
        p.tmp / "memory",
    ],
    "migrate-memory --cleanup-only": lambda p: [
        "migrate-memory",
        "--vault",
        p.vault,
        "--memory-vault",
        p.tmp / "memory",
        "--cleanup-only",
    ],
    "ops inspect": _on_vault("ops", "inspect"),
    "ops inspect-id": _on_vault("ops", "inspect-id"),
    "ops repair": _on_vault(
        "ops",
        "repair",
        "--operation-id",
        "x",
        "--action",
        "restore-before",
        "--expected-disk-hash",
        _HASH,
        "--confirm",
        "x",
    ),
    "ops repair-id": _on_vault(
        "ops",
        "repair-id",
        "--rel-path",
        "a.md",
        "--action",
        "adopt-index",
        "--expected-hash",
        _HASH,
        "--confirm",
        "a.md",
    ),
    "reindex": _on_vault("reindex"),
    "reorganize": _on_vault("reorganize", "--dry-run"),
    "scan-secrets": _on_vault("scan-secrets"),
    "scrub": _on_vault("scrub"),
    "scrub-init": _on_vault("scrub-init"),
    "setup": _on_vault("setup", "--yes", "--client", "none"),
    "stats": _on_vault("stats"),
    "status": _on_vault("status"),
    "unregister": _on_vault("unregister", "--scope", "project", "--yes"),
}


def _registered(command: Any, words: tuple[str, ...] = ()) -> list[str]:
    children = getattr(command, "commands", None)
    if children is None:
        return [" ".join(words)]
    return [name for word, child in children.items() for name in _registered(child, (*words, word))]


def test_every_command_is_listed() -> None:
    registered = set(_registered(typer.main.get_command(cli.app)))
    listed = {name.split(" --")[0] for name in _COMMANDS}

    assert not listed & _READS_NO_VAULT
    assert registered == listed | _READS_NO_VAULT


def _invoke(arguments: list[str | Path]) -> Result:
    return CliRunner().invoke(cli.app, [str(argument) for argument in arguments])


class _NoServer:
    """Stands for the panel's server, which must not listen or wait."""

    def serve_forever(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def server_close(self) -> None:
        return None


def _no_long_running_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_stdio(**_kwargs: object) -> None:
        return None

    monkeypatch.setattr("datacron.mcp.server.run_stdio", no_stdio)
    monkeypatch.setattr(
        "datacron.companion.create_companion_server",
        lambda **_kwargs: (_NoServer(), "http://127.0.0.1", "token"),
    )
    monkeypatch.setattr("datacron.eval.harness.load_eval_questions", lambda *_a, **_k: [])


@pytest.mark.parametrize("fault", sorted(_FAULTS))
@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_a_faulty_vault_yaml_ends_in_no_traceback_and_is_not_quoted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, fault: str
) -> None:
    paths = _Paths(tmp_path)
    assert _invoke(["init", paths.vault]).exit_code == 0
    (paths.vault / "a.md").write_text("# A\n", encoding="utf-8")
    paths.options.write_text("{}", encoding="utf-8")
    paths.questions.write_text("[]\n", encoding="utf-8")
    paths.glossary.write_text("term,expansion\nvm,virtual machine\n", encoding="utf-8")
    assert _invoke(["index", "--vault", paths.vault]).exit_code == 0
    if command.startswith("backup ") and command != "backup configure":
        configured = _invoke(_COMMANDS["backup configure"](paths))
        assert configured.exit_code == 0, configured.output
    paths.config.write_bytes(_FAULTS[fault])
    if command == "import":
        _invoke(["export", tmp_path / "in.zip", "--vault", paths.vault])
    _no_long_running_parts(monkeypatch)

    result = _invoke(_COMMANDS[command](paths))

    failure = result.exception
    assert failure is None or isinstance(failure, SystemExit), "".join(
        traceback.format_exception(failure)
    )
    # A command line that is refused before the command runs proves nothing here.
    assert "Usage:" not in result.output, result.output
    assert _MARKER not in result.output
    assert "Traceback" not in result.output
