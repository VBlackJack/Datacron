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
"""A printed command names each folder exactly, in the shell of the person."""

from __future__ import annotations

import functools
import shlex
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import datacron.backup
from datacron import backup_health, cli_backup
from datacron.companion import backups as companion_backups

# A folder name each, holding what one quoting or another gets wrong.
_NAMES = [
    "Notes de l'asso",
    "Notes de l\u2019asso",
    "cost $HOME",
    'the "good" one',
    "My Notes",
    "back\\\\slash",
    "ends with\\",
]


@pytest.fixture
def _posix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every module print as it does on macOS and Linux."""
    helper = getattr(datacron.backup, "shell_quoted", None)
    if helper is None:
        return
    for module in (backup_health, cli_backup, companion_backups):
        monkeypatch.setattr(module, "shell_quoted", functools.partial(helper, windows=False))


@pytest.mark.usefixtures("_posix")
@pytest.mark.parametrize("name", _NAMES)
def test_the_configure_command_gives_each_folder_back(name: str) -> None:
    command = backup_health.configure_command(f"/home/{name}", f"/memory/{name}")

    assert command is not None
    words = shlex.split(command)
    assert words[words.index("--vault") + 1] == f"/home/{name}"
    assert words[words.index("--memory-vault") + 1] == f"/memory/{name}"


@pytest.mark.usefixtures("_posix")
@pytest.mark.parametrize("name", _NAMES)
def test_the_remove_command_gives_each_folder_back(name: str) -> None:
    profile: Any = SimpleNamespace(vault_root=f"/home/{name}", memory_root=f"/memory/{name}")

    command = backup_health.remove_command(profile)

    assert command is not None
    words = shlex.split(command)
    assert words[words.index("--vault") + 1] == f"/home/{name}"
    assert words[words.index("--memory-vault") + 1] == f"/memory/{name}"


@pytest.mark.usefixtures("_posix")
@pytest.mark.parametrize("name", _NAMES[:5])
def test_the_setup_command_of_an_import_gives_each_folder_back(name: str) -> None:
    vault, memory = Path("/home") / name, Path("/memory") / name
    result: Any = SimpleNamespace(
        vault_root=vault,
        memory_root=memory,
        manifest=SimpleNamespace(runbook_vault=None, write_folders=()),
    )

    command, _others = cli_backup._setup_command(result, "all")

    words = shlex.split(command)
    assert words[words.index("--vault") + 1] == str(vault)
    assert words[words.index("--memory-vault") + 1] == str(memory)


@pytest.mark.usefixtures("_posix")
@pytest.mark.parametrize("name", _NAMES)
def test_the_restore_card_gives_the_archive_back(name: str) -> None:
    record: Any = SimpleNamespace(path=f"/backups/{name}")
    profile: Any = SimpleNamespace(vault_root="/v", memory_root=None)

    restore = companion_backups._restore(profile, record)

    assert restore is not None
    assert shlex.split(restore["archive"]) == [f"/backups/{name}"]


def test_on_windows_safe_names_take_double_quotes_that_every_shell_reads() -> None:
    quoted = datacron.backup.shell_quoted(["C:\\My Notes", "D:\\"], windows=True)

    assert quoted == ['"C:\\My Notes"', '"D:\\\\"']


def test_on_windows_one_unsafe_name_gives_every_folder_the_powershell_form() -> None:
    quoted = datacron.backup.shell_quoted(["C:\\plain", "C:\\it\u2019s $x"], windows=True)

    assert quoted == ["'C:\\plain'", "'C:\\it\u2019\u2019s $x'"]
