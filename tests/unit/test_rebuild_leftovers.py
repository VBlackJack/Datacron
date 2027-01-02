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
"""Temporary databases that killed rebuilds left behind are removed once old."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron import cli
from datacron.backup import leftovers
from datacron.companion.api import run_companion_sync
from datacron.core.config import Settings
from datacron.core.paths import sidecar_index_db
from datacron.indexing.rebuild import remove_rebuild_leftovers

if sys.platform == "win32":
    import _winapi

_HEX = "0123456789abcdef0123456789abcdef"
_AGE = leftovers.STALE_AFTER_SECONDS
_OLD = time.time() - 2 * _AGE
_SUFFIXES = ("", "-wal", "-shm", "-journal")


def _name(db_path: Path, suffix: str = "", token: str = _HEX) -> Path:
    return db_path.with_name(f".{db_path.name}.{token}.rebuild{suffix}")


def _leftover(path: Path, *, old: bool = True) -> Path:
    path.write_bytes(b"note text")
    if old:
        os.utime(path, (_OLD, _OLD))
    return path


def _database(tmp_path: Path) -> Path:
    return tmp_path / "datacron.db"


def test_old_temporary_databases_and_their_side_files_go(tmp_path: Path) -> None:
    db_path = _database(tmp_path)
    stale = [_leftover(_name(db_path, suffix)) for suffix in _SUFFIXES]
    kept = [
        _leftover(_name(db_path, token="f" * 32), old=False),
        _leftover(_name(db_path, ".bak")),
        _leftover(tmp_path / f".other.db.{_HEX}.rebuild"),
        _leftover(tmp_path / "datacron.db.copy"),
    ]

    remove_rebuild_leftovers(db_path, Settings())

    assert not any(path.exists() for path in stale)
    assert all(path.exists() for path in kept)


def test_a_link_is_kept(tmp_path: Path) -> None:
    db_path = _database(tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    inside = _leftover(target / "inside")
    os.utime(target, (_OLD, _OLD))
    link = _name(db_path)
    # A junction needs no privilege on Windows, where a symbolic link does.
    if sys.platform == "win32":
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target)

    # Far enough ahead for the link itself, just created, to count as old.
    leftovers.remove_leftovers(
        tmp_path, re.compile(re.escape(link.name)), now=time.time() + 2 * _AGE
    )
    remove_rebuild_leftovers(db_path, Settings())

    assert os.path.lexists(link)
    assert inside.exists()


def test_read_only_mode_removes_nothing(tmp_path: Path) -> None:
    stale = _leftover(_name(_database(tmp_path)))

    remove_rebuild_leftovers(_database(tmp_path), Settings(read_only=True))

    assert stale.exists()


def test_a_refused_removal_is_harmless(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stale = _leftover(_name(_database(tmp_path)))

    def refuse(_path: str) -> None:
        raise PermissionError("held by another program")

    monkeypatch.setattr("datacron.backup.leftovers.os.unlink", refuse)

    remove_rebuild_leftovers(_database(tmp_path), Settings())

    assert stale.exists()


def test_a_missing_index_folder_is_harmless(tmp_path: Path) -> None:
    remove_rebuild_leftovers(tmp_path / "absent" / "datacron.db", Settings())


def _vault(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    result = CliRunner().invoke(cli.app, ["init", str(vault)])
    assert result.exit_code == 0, result.output
    (vault / "note.md").write_text("# Note\n", encoding="utf-8")
    result = CliRunner().invoke(cli.app, ["index", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    return vault, sidecar_index_db(vault)


@pytest.mark.parametrize("command", ["index", "reindex"])
def test_the_commands_remove_them(tmp_path: Path, command: str) -> None:
    vault, db_path = _vault(tmp_path)
    stale = _leftover(_name(db_path))

    result = CliRunner().invoke(cli.app, [command, "--vault", str(vault)])

    assert result.exit_code == 0, result.output
    assert not stale.exists()


def test_the_panel_update_removes_them(tmp_path: Path) -> None:
    vault, db_path = _vault(tmp_path)
    profile = tmp_path / "companion.json"
    profile.write_text(
        json.dumps({"vault_path": str(vault), "ui_language": "en"}), encoding="utf-8"
    )
    stale = _leftover(_name(db_path))

    asyncio.run(run_companion_sync({}, profile_path=profile))

    assert not stale.exists()
