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
"""`datacron status` checks the pages of the index, not only its note count."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron import cli, doctor
from datacron.core.config import Settings, VaultConfig
from datacron.core.paths import sidecar_index_db
from datacron.i18n import t
from datacron.indexing.rebuild import rebuild_index_atomic

_NOTES = 40
# A table and an index that counting the notes and the chunks does not read. SQLite
# fails on the first and reports a finding for the second.
_UNCOUNTED_TABLE = "chunk_lookup"
_UNCOUNTED_INDEX = "note_frontmatter_lookup"


def _indexed_vault(tmp_path: Path, notes: int = _NOTES) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    result = CliRunner().invoke(cli.app, ["init", str(vault)])
    assert result.exit_code == 0, result.output
    for number in range(notes):
        (vault / f"note-{number:02d}.md").write_text(
            f"# Note {number}\n\n" + f"supervision passage {number} " * 40, encoding="utf-8"
        )
    settings = Settings(read_paths=[vault], write_paths=[vault], vault_root=vault)
    asyncio.run(rebuild_index_atomic(vault, settings, VaultConfig()))
    return vault, sidecar_index_db(vault)


def _damage_page(db_path: Path, name: str = _UNCOUNTED_TABLE) -> None:
    connection = sqlite3.connect(db_path)
    try:
        page_size = int(connection.execute("PRAGMA page_size;").fetchone()[0])
        root = int(
            connection.execute(
                "SELECT rootpage FROM sqlite_master WHERE name = ?;", (name,)
            ).fetchone()[0]
        )
    finally:
        connection.close()
    payload = bytearray(db_path.read_bytes())
    start = (root - 1) * page_size
    payload[start : start + page_size] = (bytes(range(256)) * page_size)[:page_size]
    db_path.write_bytes(bytes(payload))


def _status(vault: Path) -> str:
    result = CliRunner().invoke(cli.app, ["status", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    # The report wraps long lines to the width of the terminal.
    return result.stdout.replace("\n", "")


@pytest.mark.parametrize("name", [_UNCOUNTED_TABLE, _UNCOUNTED_INDEX])
def test_damage_the_count_does_not_read_is_reported(tmp_path: Path, name: str) -> None:
    vault, db_path = _indexed_vault(tmp_path)
    _damage_page(db_path, name)

    output = _status(vault)

    assert t("cli.status.index_corrupt") in output
    assert "built (" not in output


def test_a_healthy_index_is_still_reported_built_and_left_as_it_is(tmp_path: Path) -> None:
    vault, db_path = _indexed_vault(tmp_path)
    before = db_path.read_bytes()

    output = _status(vault)

    assert f"built ({_NOTES} notes, " in output
    assert db_path.read_bytes() == before


def test_an_index_without_notes_is_checked_too(tmp_path: Path) -> None:
    vault, db_path = _indexed_vault(tmp_path, notes=0)
    assert t("cli.status.index_empty") in _status(vault)

    _damage_page(db_path)

    assert t("cli.status.index_corrupt") in _status(vault)


@pytest.mark.parametrize(
    "finding",
    ["unable to get the page. error code=10", "disk I/O error"],
)
def test_what_is_not_damage_gives_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, finding: str
) -> None:
    vault, _db_path = _indexed_vault(tmp_path, notes=1)

    def check(_db_path: Path, *, thorough: bool = False) -> str:
        if finding.startswith("disk"):
            raise OSError(finding)
        return finding

    monkeypatch.setattr(doctor, "quick_check_index", check)

    assert t("cli.status.index_unavailable") in _status(vault)
