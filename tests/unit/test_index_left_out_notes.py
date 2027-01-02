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
"""`datacron index` and `datacron reindex` name the notes they could not take."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli
from datacron.core.vault import FilesystemVaultReader

_HEALTHY = 3
_KEY_SHAPED = "AKIAIOSFODNN7EXAMPLE"
_LOCKED = "locked.md"


def _run(command: str, vault: Path) -> Result:
    result = CliRunner().invoke(cli.app, [command, "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    return result


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    result = CliRunner().invoke(cli.app, ["init", str(vault)])
    assert result.exit_code == 0, result.output
    for number in range(_HEALTHY):
        (vault / f"note-{number}.md").write_text(f"# Note {number}\n", encoding="utf-8")
    return vault


def _lock_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    read = FilesystemVaultReader.read_note

    async def refusing(self: FilesystemVaultReader, path: Path) -> object:
        if path.name.startswith("locked"):
            raise PermissionError("held by another program")
        return await read(self, path)

    monkeypatch.setattr(FilesystemVaultReader, "read_note", refusing)


def _warnings(result: Result, words: str) -> list[str]:
    return [line for line in result.stderr.splitlines() if words in line]


@pytest.mark.parametrize("command", ["index", "reindex"])
def test_left_out_notes_are_counted_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    vault = _vault(tmp_path)
    _run("index", vault)
    (vault / _LOCKED).write_text("# Locked\n", encoding="utf-8")
    (vault / "legacy.md").write_bytes(b"# Caf\xe9\n")
    _lock_notes(monkeypatch)

    result = _run(command, vault)

    summary = result.stdout.replace("\n", "")
    if command == "index":
        assert f"Indexed 0 notes ({_HEALTHY} unchanged, 0 removed)" in summary
    else:
        assert f"Reindexed {_HEALTHY} notes" in summary
    assert _warnings(result, "could not be read, it may") == [
        f"1 note could not be read, it may be missing or outdated in the search: {_LOCKED}."
    ]
    assert _warnings(result, "content is invalid") == [
        "1 note is left out of the search, its content is invalid: legacy.md. "
        "Open it, check its header and save it as UTF-8."
    ]


def test_the_list_is_bounded_and_secrets_are_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    names = [f"locked {_KEY_SHAPED}.md"] + [f"locked-{number}.md" for number in range(6)]
    for name in names:
        (vault / name).write_text("# Locked\n", encoding="utf-8")
    _lock_notes(monkeypatch)

    result = _run("index", vault)

    (line,) = _warnings(result, "could not be read, they may")
    assert line.startswith("7 notes could not be read")
    assert _KEY_SHAPED not in line
    assert line.count(".md") == cli._LEFT_OUT_NOTES_NAMED
    assert line.endswith("and 2 others.")
    assert "(0 unchanged" in result.stdout.replace("\n", "")


@pytest.mark.parametrize("command", ["index", "reindex"])
def test_nothing_is_said_when_every_note_was_taken(tmp_path: Path, command: str) -> None:
    vault = _vault(tmp_path)

    result = _run(command, vault)

    assert not _warnings(result, "could not be read")
    assert not _warnings(result, "left out of the search")
