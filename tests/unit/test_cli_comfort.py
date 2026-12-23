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
"""Comfort on the command line: advice that stays safe, readable help, fewer dead ends."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from datacron import cli_support, setup_wizard
from datacron.i18n import t

from .test_cli_setup_answers import (
    _doctor_commands,
    _folder,
    _invoke,
    _register,
)


@pytest.fixture(autouse=True)
def _no_client_from_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Detect clients from the isolated profile alone, never from programs on PATH."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)


# Advice that never starts an empty memory beside the notes


@pytest.mark.parametrize("remediation", ["index_absent_fix", "write_empty_fix"])
def test_doctor_holds_every_command_while_the_entries_name_a_memory(
    tmp_path: Path, remediation: str
) -> None:
    from datacron.cli_enterprise import _doctor_command

    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve(), memory=memory.resolve())

    assert _doctor_command(t(f"doctor_check.{remediation}"), vault, vault, []) == []


def test_doctor_still_prints_the_command_for_notes_that_keep_their_own_memory(
    tmp_path: Path,
) -> None:
    from datacron.cli_enterprise import _doctor_command

    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    (vault / ".datacron").mkdir()
    (vault / ".datacron" / "VAULT.yaml").write_text("vault_id: own\n", encoding="utf-8")
    _register(vault.resolve(), memory=memory.resolve())

    assert _doctor_command(t("doctor_check.index_absent_fix"), vault, vault, [])


def test_the_hint_never_offers_a_vault_without_the_memory_another_entry_gives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve())
    _register(vault.resolve(), memory=memory.resolve(), name="gemini")
    monkeypatch.chdir(tmp_path)

    lines = _invoke("mcp", "install", "--client", "claude-desktop", expect=1).stderr.splitlines()

    assert t("cli.error.known_vaults") not in lines
    assert t("cli.error.known_vaults_many") not in lines
    bare = cli_support.command_lines([], [("--vault", vault.resolve())])
    assert not set(bare) & set(lines)


@pytest.mark.parametrize("command", [("migrate-memory", "--memory-vault", "new"), ("index",)])
def test_the_hint_prints_one_line_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve())
    _register(vault.resolve(), memory=memory.resolve(), name="gemini")
    monkeypatch.chdir(tmp_path)

    lines = _invoke(*command, expect=1).stderr.splitlines()

    options = [line for line in lines if line.startswith("    ")]
    assert len(options) == len(set(options)), lines
    if command[0] == "migrate-memory":
        assert t("cli.error.known_vaults") in lines


def test_an_unknown_client_is_refused_before_any_advice_about_a_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve(), memory=memory.resolve())
    monkeypatch.chdir(tmp_path)

    refused = _invoke("mcp", "install", "--client", "cursor", expect=1)

    assert t("cli.mcp.unknown_client", client=repr("cursor")) in refused.stderr
    assert "claude-desktop --scope" not in refused.stderr
    assert t("cli.error.no_vault_root") not in refused.stderr


def test_a_way_back_that_cannot_be_typed_says_nothing_about_a_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    _register(old.resolve(), write=True)
    monkeypatch.setattr(cli_support, "command_lines", lambda *_args, **_kwargs: [])

    output = _invoke(
        "setup", "--vault", new, "--client", "cursor", "--scope", "user", "--yes", "--no-index"
    ).output

    assert t("cli.setup.switch_notice", old=old.resolve(), new=new.resolve()) in output
    assert t("cli.setup.switch_back") not in output
    assert "three default folders" not in output
