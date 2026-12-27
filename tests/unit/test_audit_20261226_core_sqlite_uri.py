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
"""The index is opened read-only on a network folder or an extended-length path."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path, PureWindowsPath

import pytest

from datacron.core.config import Settings
from datacron.core.paths import sidecar_index_db
from datacron.doctor import _check_search_index, quick_check_index
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.rebuild import _validate_sqlite_integrity
from datacron.reliability import _load_sqlite_ids

_ODD_FOLDER = "vault #1 %20 \u00e9"
_NOTE_ID = "01HQXR7K9YZ8M2N3PQRSTV4WX5"

_windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows path forms")


def _extended(path: Path) -> Path:
    return Path("\\\\?\\" + str(path.resolve()))


async def _small_index(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / _ODD_FOLDER
    vault.mkdir()
    db_path = sidecar_index_db(vault)
    store = SQLiteFTS5Store()
    await store.open(db_path)
    await store.close()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO ulid_paths (rel_path, note_id) VALUES (?, ?);", ("a.md", _NOTE_ID)
        )
        connection.commit()
    finally:
        connection.close()
    return vault, db_path


@_windows_only
async def test_the_diagnosis_does_not_call_a_healthy_index_damaged(tmp_path: Path) -> None:
    vault, db_path = await _small_index(tmp_path)

    assert quick_check_index(_extended(db_path), thorough=True) is None
    check = await _check_search_index(_extended(vault), Settings(vault_root=_extended(vault)))

    assert check.status == "ok", check.summary


@_windows_only
async def test_the_read_only_store_opens_an_extended_path(tmp_path: Path) -> None:
    _vault, db_path = await _small_index(tmp_path)
    store = SQLiteFTS5Store()

    await store.open(_extended(db_path), read_only=True)
    try:
        assert (await store.stats()).note_count == 0
    finally:
        await store.close()


@_windows_only
async def test_the_rebuild_check_opens_an_extended_path(tmp_path: Path) -> None:
    _vault, db_path = await _small_index(tmp_path)

    _validate_sqlite_integrity(_extended(db_path))


@_windows_only
async def test_the_reliability_scan_reads_ids_through_an_extended_path(tmp_path: Path) -> None:
    vault, _db_path = await _small_index(tmp_path)

    assert _load_sqlite_ids(_extended(vault)) == {"a.md": _NOTE_ID}


def test_a_network_path_keeps_an_empty_authority_and_is_quoted() -> None:
    from datacron.core.sqlite_uri import read_only_uri

    path = PureWindowsPath("\\\\nas\\share\\a b\\#1? \u00e9\\index.db")

    assert read_only_uri(path) == ("file:////nas/share/a%20b/%231%3F%20%C3%A9/index.db?mode=ro")
    assert read_only_uri(path, immutable=True).endswith("index.db?mode=ro&immutable=1")


def test_a_local_path_keeps_the_string_of_as_uri(tmp_path: Path) -> None:
    from datacron.core.sqlite_uri import read_only_uri

    path = tmp_path / _ODD_FOLDER / "index.db"

    assert read_only_uri(path) == f"{path.as_uri()}?mode=ro"
