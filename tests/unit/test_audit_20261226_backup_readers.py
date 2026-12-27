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
"""A forged archive costs little memory, and only the methods Datacron writes are read."""

from __future__ import annotations

import json
import struct
import tracemalloc
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from datacron.backup import BackupError
from datacron.backup import archive as archive_module
from datacron.companion import backups as companion_backups
from datacron.companion import restore as companion_restore

_EXPANDED_BYTES = 60 * 1024**2
_PEAK_BYTES = 20 * 1024**2
_CENTRAL = b"PK\x01\x02"
_CENTRAL_SIZE_AT = 24
_NAME = "datacron-0a1b2c3d-20260101T000000Z-0a1b2c3d-full.zip"


def _head(version: int) -> bytes:
    fields = {
        "format": "datacron-backup",
        "format_version": version,
        "datacron_version": "1",
        "created": "2026-01-01T00:00:00+00:00",
        "layout": "dual",
        "write_folders": [],
        "runbook_vault": None,
        "files": [],
    }
    return json.dumps(fields, indent=1).encode()


def _forged(path: Path, method: int, *, version: int = 1, understate: bool = False) -> Path:
    head = _head(version)
    with zipfile.ZipFile(path, "w", compression=method) as archive:
        archive.writestr("manifest.json", head + b" " * _EXPANDED_BYTES)
    if understate:
        data = bytearray(path.read_bytes())
        at = data.index(_CENTRAL) + _CENTRAL_SIZE_AT
        data[at : at + 4] = struct.pack("<I", len(head))
        path.write_bytes(bytes(data))
    return path


def _peak(action: Callable[[], object]) -> int:
    tracemalloc.start()
    try:
        action()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _verify(path: Path) -> BackupError:
    with pytest.raises(BackupError) as refused:
        archive_module.verify_archive(path)
    return refused.value


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_another_method_is_refused_before_anything_is_expanded(tmp_path: Path, method: int) -> None:
    path = _forged(tmp_path / _NAME, method, understate=True)
    errors: list[BackupError] = []

    assert _peak(lambda: errors.append(_verify(path))) < _PEAK_BYTES
    assert errors[0].key == "backup.error.invalid_manifest"


def test_an_understated_manifest_is_not_expanded_past_what_is_claimed(tmp_path: Path) -> None:
    path = _forged(tmp_path / _NAME, zipfile.ZIP_DEFLATED, understate=True)

    assert _peak(lambda: _verify(path)) < _PEAK_BYTES


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_the_restore_page_does_not_open_another_method(tmp_path: Path, method: int) -> None:
    path = _forged(tmp_path / _NAME, method)
    rows: list[object] = []

    assert _peak(lambda: rows.append(companion_restore._describe(path))) < _PEAK_BYTES
    assert rows[0] is not None
    assert rows[0]["state"] == "damaged"  # type: ignore[index]


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_a_zip_of_the_person_with_another_method_is_no_copy(tmp_path: Path, method: int) -> None:
    path = tmp_path / "family-photos.zip"
    with zipfile.ZipFile(path, "w", compression=method) as archive:
        archive.writestr("photo.jpg", b"picture" * 100)

    row = companion_restore._describe(path)

    assert row is not None
    assert row["state"] == "foreign"
    assert companion_restore._in_folder(tmp_path) == []
    assert companion_restore._typed(str(path)) == ("file", [row])


def test_the_count_of_shortened_names_reads_no_more_than_claimed(tmp_path: Path) -> None:
    path = _forged(tmp_path / _NAME, zipfile.ZIP_DEFLATED, version=2, understate=True)

    assert _peak(lambda: companion_backups._other_notes(path)) < _PEAK_BYTES


def test_a_broken_configuration_is_not_quoted(tmp_path: Path) -> None:
    files = {archive_module._CONFIG_PATH: lambda: b"write_folders: [secret-words\n"}

    with pytest.raises(BackupError) as refused:
        archive_module._check_sidecar(files, frozenset(), tmp_path)

    assert refused.value.key == "backup.error.config_invalid"
    assert "secret-words" not in str(refused.value.params["detail"])
