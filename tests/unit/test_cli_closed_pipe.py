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
from typing import Final

import pytest
from typer.testing import CliRunner

from datacron import cli_pipe
from datacron.cli import app

_SECONDS: Final[int] = 180
# Commands of the test's own, added to the real application, then run as it is run.
_SCRIPT: Final[str] = """
import errno, sys
import typer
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
