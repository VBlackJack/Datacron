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

import functools
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from datacron import cli_help, cli_support
from datacron.cli import app
from datacron.cli_help import COMMAND_GROUPS
from datacron.i18n import t

from .test_cli_setup_answers import (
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


def test_each_vault_that_needs_powershell_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _folder(tmp_path, "R$D"), _folder(tmp_path, "100%")
    _register(first.resolve())
    _register(second.resolve(), name="gemini")
    monkeypatch.chdir(tmp_path)
    windows_form = functools.partial(cli_support.command_lines, windows=True)
    monkeypatch.setattr(cli_support, "command_lines", windows_form)

    lines = _invoke("index", expect=1).stderr.splitlines()

    notice = t("cli.command.powershell_only")
    assert lines.count(notice) == 2, lines
    for vault in (first, second):
        command = windows_form([], [("--vault", vault.resolve())])[-1]
        assert lines[lines.index(command) - 1] == notice, lines


@pytest.mark.parametrize(
    ("locale", "copies", "line"),
    [
        ("en", "Copy ", "Give the memory its own vault."),
        ("fr", "Copie ", "Donne \u00e0 la m\u00e9moire son propre vault."),
    ],
)
def test_migrate_memory_is_not_announced_as_a_move(locale: str, copies: str, line: str) -> None:
    # The source folders are kept unless the cleanup is asked for.
    assert t("cli.migrate_memory.help", locale=locale).startswith(copies)
    assert t("cli.command_line.migrate-memory", locale=locale) == line


def test_starting_the_command_line_does_not_load_the_markdown_renderer() -> None:
    # A fresh interpreter: this one has loaded it for other tests.
    probe = "import sys, datacron.cli; print('rich.markdown' in sys.modules)"

    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=120, check=True
    )

    assert result.stdout.strip() == "False"


@pytest.mark.parametrize(
    ("terminal", "columns", "narrow"), [("200", "40", False), ("40", "200", True)]
)
def test_the_help_width_typer_was_given_wins_over_the_window(
    monkeypatch: pytest.MonkeyPatch, terminal: str, columns: str, narrow: bool
) -> None:
    monkeypatch.setenv("TERMINAL_WIDTH", terminal)
    monkeypatch.setenv("COLUMNS", columns)

    assert cli_help._is_narrow() is narrow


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


# Help that can be read and typed


def _commands() -> list[tuple[list[str], Any]]:
    """Every visible command and group of the command line, with its path."""
    found: list[tuple[list[str], Any]] = []

    def walk(command: Any, path: list[str]) -> None:
        found.append((path, command))
        for name, child in getattr(command, "commands", {}).items():
            if not child.hidden:
                walk(child, [*path, name])

    walk(typer.main.get_command(app), [])
    return found


def _plain(output: str) -> str:
    """The text without colour codes, which split the words these tests look for.

    Typer forces colours when GITHUB_ACTIONS, FORCE_COLOR or PY_COLORS is set.
    """
    return re.sub(r"\x1b\[[0-9;]*m", "", output)


def _help(path: list[str], columns: int, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("COLUMNS", str(columns))
    result = CliRunner().invoke(app, [*path, "--help"], terminal_width=columns)
    assert result.exit_code == 0, result.output
    return _plain(result.output)


@pytest.mark.parametrize("columns", [60, 80])
def test_a_narrow_window_never_cuts_an_option_or_a_command_name(
    columns: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    for path, command in _commands():
        output = _help(path, columns, monkeypatch)
        words = set(re.split(r"[\s,/]+", output))
        for parameter in command.params:
            if parameter.param_type_name != "option" or parameter.hidden:
                continue
            names = [*parameter.opts, *parameter.secondary_opts]
            assert set(names) <= words, (path, names, output)
        for name, child in getattr(command, "commands", {}).items():
            assert child.hidden or name in words, (path, name, output)
        assert "\u2502" not in output, path


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_root_help_lists_the_commands_in_groups(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    visible = [path[0] for path, _command in _commands() if len(path) == 1]

    listed = [name for _group, names in COMMAND_GROUPS for name in names]
    assert set(listed) <= set(visible)
    for name in visible:
        # Every command has its plain line in both catalogs.
        assert t(f"cli.command_line.{name}", locale=language)

    output = _help([], 120, monkeypatch)
    # The catalog of this process is English: group titles are bound at import.
    titles = [t(f"cli.command_group.{group}") for group, _names in COMMAND_GROUPS]
    places = [output.index(f" {title} ") for title in titles]
    assert places == sorted(places)
    rows = re.findall(r"^\u2502 ([a-z][a-z-]*)\s{2}", output, re.MULTILINE)
    assert rows[: len(listed)] == listed
    assert "FTS5" not in output
    assert "``" not in output


def test_a_narrow_root_help_keeps_the_same_order(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = [name for _group, names in COMMAND_GROUPS for name in names]

    output = _help([], 60, monkeypatch)

    rows = re.findall(r"^  ([a-z][a-z-]*)\s{2}", output, re.MULTILINE)
    assert rows[: len(listed)] == listed


# The folder question of setup


def _profile_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = _folder(tmp_path, "person")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(home)
    return home


def test_setup_from_the_user_folder_proposes_a_documents_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _profile_folder(tmp_path, monkeypatch)
    proposed = home.resolve() / "Documents" / "Datacron"

    result = _invoke("setup", "--client", "none", "--no-index", keys="\nyes\n\n\nno\nno\nno\n")

    assert t("cli.setup.vault_explain_2_profile") in result.output
    assert t("cli.setup.vault_explain_2") not in result.output
    assert (proposed / ".datacron" / "VAULT.yaml").is_file()
    assert not (home / ".datacron" / "VAULT.yaml").exists()


@pytest.mark.parametrize("refused", ["profile", "file"])
def test_setup_asks_again_for_a_folder_it_cannot_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    home = _profile_folder(tmp_path, monkeypatch)
    vault = _folder(tmp_path, "notes")
    wrong = home if refused == "profile" else tmp_path / "a-file.md"
    if refused == "file":
        wrong.write_text("x", encoding="utf-8")

    result = _invoke(
        "setup", "--client", "none", "--no-index", keys=f"{wrong}\n{vault}\n\n\nno\nno\nno\n"
    )

    key = "folder_is_profile" if refused == "profile" else "folder_is_file"
    assert t(f"cli.setup.{key}", path=wrong.resolve()) in result.output
    assert (vault / ".datacron" / "VAULT.yaml").is_file()


def test_setup_asks_again_for_the_memory_folder_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _profile_folder(tmp_path, monkeypatch)
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")

    result = _invoke(
        "setup",
        "--vault",
        vault,
        "--dual-vault",
        "--client",
        "none",
        "--no-index",
        keys=f"{home}\n{memory}\n\n\nno\nno\nno\n",
    )

    assert t("cli.setup.folder_is_profile", path=home.resolve()) in result.output
    assert (memory / ".datacron" / "VAULT.yaml").is_file()


# Labels


@pytest.mark.parametrize("language", ["en", "fr"])
def test_status_keeps_the_label_the_installer_check_reads_and_translates_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _invoke(
        "setup",
        "--vault",
        vault,
        "--memory-vault",
        memory,
        "--client",
        "none",
        "--yes",
        "--no-index",
    )
    monkeypatch.setenv("DATACRON_LANG", language)

    lines = _invoke("status", "--vault", vault, "--memory-vault", memory).output.splitlines()

    assert f"  vault_root: {vault.resolve()}" in lines
    assert t("cli.status.memory_root", locale=language, memory_root=memory.resolve()) in lines
    labels = [line.split(":", 1)[0].strip() for line in lines if line.startswith("  ")]
    if language == "fr":
        assert {"mémoire", "id vault", "recherche"} <= set(labels)
        assert not {"memory_root", "vault_id", "regex"} & set(labels)
    else:
        assert {"memory", "vault_id", "regex"} <= set(labels)
    for line in lines:
        if line.startswith(("  memory:", "  vault_id:", "  notes:", "  index:", "  regex:")):
            # The values stay in one column, as far right as vault_root's.
            assert len(line) - len(line.split(":", 1)[1].lstrip()) == 14, line


@pytest.mark.parametrize(("language", "word"), [("en", "[done]"), ("fr", "[fait]")])
def test_a_registration_is_marked_in_the_language_of_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, word: str
) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault.resolve())
    monkeypatch.setenv("DATACRON_LANG", language)

    output = _invoke(
        "setup", "--vault", vault, "--client", "cursor", "--scope", "user", "--yes", "--no-index"
    ).output

    assert word in output
    assert "[ok ]" not in output


@pytest.mark.parametrize("columns", [60, 80, 120])
def test_a_group_called_alone_prints_its_commands(
    columns: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", str(columns))
    groups = [(path, command) for path, command in _commands() if command.__dict__.get("commands")]

    assert {"", "backup", "mcp", "ops", "config"} <= {" ".join(path) for path, _ in groups}
    for path, command in groups:
        if not command.no_args_is_help:
            continue
        result = CliRunner().invoke(app, path, terminal_width=columns)
        assert result.exit_code == 2, (path, result.output)
        words = set(_plain(result.output).split())
        for name, child in command.commands.items():
            assert child.hidden or name in words, (path, name, result.output)


@pytest.mark.parametrize("columns", [60, 80])
def test_a_narrow_window_never_cuts_the_line_of_a_command(
    columns: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    for path, command in _commands():
        if not command.__dict__.get("commands"):
            continue
        listed = _help(path, columns, monkeypatch).partition("Commands:")[2]
        assert listed, path
        assert not [line for line in listed.splitlines() if line.rstrip().endswith("...")], (
            path,
            listed,
        )


def test_setup_proposes_the_documents_folder_the_system_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _profile_folder(tmp_path, monkeypatch)
    redirected = _folder(_folder(tmp_path, "synced"), "Documents")
    monkeypatch.setattr(cli_support, "_windows_documents", lambda: redirected)

    _invoke("setup", "--client", "none", "--no-index", keys="\nyes\n\n\nno\nno\nno\n")

    assert (redirected / "Datacron" / ".datacron" / "VAULT.yaml").is_file()
