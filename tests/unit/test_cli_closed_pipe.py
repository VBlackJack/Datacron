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
"""A reader that stops early, as ``head`` does, ends a command without a traceback."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from datacron import cli_pipe
from datacron.backup.settings import ENV_BACKUP_CONFIG, profile_key, read_profiles
from datacron.cli import app
from datacron.core.config import reset_settings_cache

from .backup_vaults import Vaults, make_vaults

_SECONDS: Final[int] = 180
# Commands of the test's own, added to the real application, then run as it is run.
_SCRIPT: Final[str] = """
import errno, pathlib, sys
import typer
from datacron import cli_support
from datacron.cli import app

@app.command("flood")
def flood(to_stderr: bool = False):
    for number in range(20000):
        typer.echo(f"line {number}", err=to_stderr)

@app.command("unflushed")
def unflushed():
    print("kept in the buffer until the command ends")

@app.command("elsewhere")
def elsewhere():
    raise OSError(errno.EINVAL, "raised by something else")

@app.command("ask")
def ask(marker: str):
    typer.echo("about to ask")
    if cli_support.confirm("Write it?", default=True):
        pathlib.Path(marker).write_text("written", encoding="utf-8")

app()
"""


def _start(*arguments: str, merged: bool = False) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", _SCRIPT, *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merged else subprocess.PIPE,
    )


def _finish(process: subprocess.Popen[bytes]) -> tuple[int, str]:
    errors = b""
    try:
        if process.stderr is not None:
            errors = process.stderr.read()
        code = process.wait(timeout=_SECONDS)
    finally:
        process.kill()
        if process.stderr is not None:
            process.stderr.close()
    return code, errors.decode("utf-8", "replace")


@pytest.mark.parametrize(
    "arguments", [("--help",), ("--version",), ("flood",), ("unflushed",)], ids=lambda a: a[0]
)
def test_a_reader_gone_before_the_first_line_ends_quietly(arguments: tuple[str, ...]) -> None:
    process = _start(*arguments)
    assert process.stdout is not None
    process.stdout.close()

    code, errors = _finish(process)

    assert errors == ""
    assert code == 1


@pytest.mark.parametrize("merged", [False, True], ids=["stdout", "stderr-too"])
def test_a_reader_gone_after_the_first_line_ends_quietly(merged: bool) -> None:
    process = _start("flood", *(["--to-stderr"] if merged else []), merged=merged)
    assert process.stdout is not None
    assert process.stdout.readline().startswith(b"line 0")
    process.stdout.close()

    code, errors = _finish(process)

    assert errors == ""
    assert code == 1


def test_the_same_error_from_anywhere_else_keeps_its_traceback() -> None:
    process = _start("elsewhere")
    assert process.stdout is not None
    process.stdout.close()

    code, errors = _finish(process)

    assert code != 0
    assert "raised by something else" in errors


@pytest.mark.parametrize(
    ("words", "watched"),
    [(["mcp", "serve", "--help"], False), (["mcp", "--help"], True), (["--version"], True)],
)
def test_only_the_server_runs_without_the_guard(
    monkeypatch: pytest.MonkeyPatch, words: list[str], watched: bool
) -> None:
    entered: list[bool] = []

    @contextmanager
    def recording() -> Iterator[None]:
        entered.append(True)
        yield

    monkeypatch.setattr(cli_pipe, "ending_quietly", recording)

    result = CliRunner().invoke(app, words)

    assert result.exit_code == 0, result.output
    assert bool(entered) is watched


def _unread(*arguments: str, answers: bytes = b"") -> tuple[int, str]:
    """Run a command whose output has no reader from its first line on."""
    process = subprocess.Popen(
        [sys.executable, "-c", _SCRIPT, *arguments],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdin is not None
    assert process.stdout is not None
    process.stdout.close()
    process.stdin.write(answers)
    process.stdin.close()
    return _finish(process)


def test_a_question_nobody_saw_is_not_answered(tmp_path: Path) -> None:
    marker = tmp_path / "marker"

    code, errors = _unread("ask", str(marker), answers=b"y\n")

    assert not marker.exists()
    assert code == 1
    assert "Traceback" not in errors


@pytest.fixture
def two_vaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Vaults]:
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    made = [make_vaults(tmp_path / name, dual=True) for name in ("first", "second")]
    for vaults in made:
        vaults.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    return made


def _configure_words(vaults: Vaults) -> list[str]:
    destination = str(vaults.base.parent / "destination")
    folders = ["--vault", str(vaults.vault), "--memory-vault", str(vaults.base)]
    return ["backup", "configure", "--destination", destination, *folders]


def test_a_command_that_saves_still_saves_when_nobody_reads(two_vaults: list[Vaults]) -> None:
    vaults = two_vaults[0]

    code, errors = _unread(*_configure_words(vaults))

    assert "Traceback" not in errors
    assert code == 1
    assert profile_key(vaults.base) in read_profiles()[0]


def test_every_vault_is_backed_up_when_nobody_reads(two_vaults: list[Vaults]) -> None:
    for vaults in two_vaults:
        done = CliRunner().invoke(app, _configure_words(vaults))
        assert done.exit_code == 0, done.output
        reset_settings_cache()

    code, errors = _unread("backup", "run")

    assert "Traceback" not in errors
    assert code == 1
    profiles = read_profiles()[0]
    assert len(profiles) == len(two_vaults)
    assert all(profile.last_success for profile in profiles.values())
