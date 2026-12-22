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
"""Questions of the command line: the words they accept, and what a stopped one leaves."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner, Result

from datacron import cli_backup, cli_support
from datacron.backup import destinations as destinations_module
from datacron.backup.settings import ENV_BACKUP_CONFIG, read_profiles
from datacron.cli import app
from datacron.cli_locale import ENV_CLI_LANG
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults


@pytest.fixture(autouse=True)
def _private_backup_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("DATACRON_RUNBOOK_VAULT", raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations_module, "fixed_drives", list)


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    made.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    (made.vault / "manual.pdf").write_bytes(b"%PDF")
    return made


def _invoke(*arguments: object, expect: int = 0, keys: str | None = None) -> Result:
    result = CliRunner().invoke(app, [str(argument) for argument in arguments], input=keys)
    assert result.exit_code == expect, f"{result.output}\n{result.exception!r}"
    return result


def _flags(vaults: Vaults) -> list[object]:
    return ["--vault", vaults.vault, "--memory-vault", vaults.base]


def _ask(monkeypatch: pytest.MonkeyPatch, keys: str, *, default: bool) -> tuple[object, str]:
    """Run one question of the helper and return its answer and what was printed."""
    probe = typer.Typer()
    answers: list[bool] = []

    @probe.command()
    def question() -> None:
        answers.append(cli_support.confirm("Sure?", default=default))

    result = CliRunner().invoke(probe, [], input=keys)
    return (answers[0] if answers else result.exit_code), result.output


@pytest.mark.parametrize(
    ("keys", "default", "expected"),
    [
        ("o\n", False, True),
        ("OUI\n", False, True),
        ("y\n", False, True),
        ("yes\n", False, True),
        ("n\n", True, False),
        ("non\n", True, False),
        ("no\n", True, False),
        ("\n", True, True),
        ("\n", False, False),
    ],
)
def test_french_answers_are_accepted(
    monkeypatch: pytest.MonkeyPatch, keys: str, default: bool, expected: bool
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")

    answer, output = _ask(monkeypatch, keys, default=default)

    assert answer is expected
    assert ("[O/n]" if default else "[o/N]") in output


def test_an_unknown_word_is_asked_again_in_french(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")

    answer, output = _ask(monkeypatch, "peut-etre\noui\n", default=False)

    assert answer is True
    assert t("cli.confirm.retry", locale="fr") in output


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_closed_input_aborts_in_both_languages(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)

    answer, output = _ask(monkeypatch, "", default=True)

    assert answer == 1
    assert "Aborted" in output


def test_the_null_device_is_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    with open(os.devnull, encoding="utf-8") as nobody:
        monkeypatch.setattr(sys, "stdin", nobody)

        assert not cli_backup._interactive()


def test_oui_takes_the_documents(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    _invoke(
        "backup", "configure", "--destination", tmp_path / "dest", *_flags(vaults), keys="oui\n"
    )

    (profile,) = read_profiles()[0].values()
    assert profile.include_documents


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_stopped_configure_says_that_nothing_was_saved(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
    settings_file = tmp_path / "machine" / "backup.json"
    settings_file.parent.mkdir()
    settings_file.write_text("{broken", encoding="utf-8")
    destination = tmp_path / "dest"

    result = _invoke(
        "backup", "configure", "--destination", destination, *_flags(vaults), keys="", expect=1
    )

    assert t("backup.error.cancelled", locale=language) in result.output
    assert settings_file.read_text(encoding="utf-8") == "{broken"
    assert not destination.exists()
    assert [path.name for path in settings_file.parent.iterdir()] == ["backup.json"]


def test_a_finished_configure_still_sets_a_damaged_settings_file_aside(
    vaults: Vaults, tmp_path: Path
) -> None:
    settings_file = tmp_path / "machine" / "backup.json"
    settings_file.parent.mkdir()
    settings_file.write_text("{broken", encoding="utf-8")

    result = _invoke("backup", "configure", "--destination", tmp_path / "dest", *_flags(vaults))

    (aside,) = settings_file.parent.glob("backup.json.unreadable-*")
    assert aside.read_text(encoding="utf-8") == "{broken"
    assert aside.name in result.output.replace("\n", "")
    assert len(read_profiles()[0]) == 1


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_stopped_setup_says_that_nothing_was_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)
    vault = tmp_path / "vault"

    result = _invoke("setup", "--vault", vault, "--client", "none", keys="", expect=1)

    assert t("cli.setup.stopped", locale=language) in result.output
    assert not vault.exists()
