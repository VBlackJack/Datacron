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
"""The kept result of a restore is written whole and is private from its creation."""

from __future__ import annotations

import logging
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from datacron.companion import restore as panel_restore
from datacron.core.durability import DurabilityUnavailableError

from .test_audit_20261226_backup_files import _PRIVATE_FILE, chmods

__all__ = ["chmods"]

_SHARED_FILE = 0o644

_RESULT: dict[str, Any] = {
    "folder": "restored",
    "missing": {"count": 0, "names": []},
    "renamed": {"count": 0, "names": []},
}


@pytest.fixture
def record(tmp_path: Path) -> Path:
    return tmp_path / "profile" / "companion-restore.json"


def test_only_a_new_record_is_made_private(record: Path, chmods: list[tuple[str, int]]) -> None:
    panel_restore._record(record, _RESULT)
    first = [mode for name, mode in chmods if name == record.name]
    chmods.clear()

    panel_restore._record(record, _RESULT)

    assert first == [_PRIVATE_FILE]
    assert (record.name, _PRIVATE_FILE) not in chmods


def test_the_record_is_flushed_and_leaves_nothing_beside_it(
    record: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flushed: list[int] = []
    real = os.fsync

    def fsync(descriptor: int) -> None:
        flushed.append(descriptor)
        real(descriptor)

    monkeypatch.setattr(os, "fsync", fsync)

    panel_restore._record(record, _RESULT)

    assert flushed
    assert [path.name for path in record.parent.iterdir()] == [record.name]
    assert panel_restore._recorded(record) == _RESULT


@pytest.mark.parametrize("error", [OSError, DurabilityUnavailableError])
def test_a_record_that_cannot_be_written_is_only_logged(
    record: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: type[OSError],
) -> None:
    def replace(*_args: object, **_kwargs: object) -> None:
        raise error("refused")

    monkeypatch.setattr(os, "replace", replace)

    with caplog.at_level(logging.WARNING):
        panel_restore._record(record, _RESULT)

    assert error.__name__ in caplog.text
    assert not record.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_a_new_record_is_the_owner_s_alone_and_an_existing_one_keeps_its_rights(
    record: Path,
) -> None:
    panel_restore._record(record, _RESULT)
    created = stat.S_IMODE(record.stat().st_mode)
    record.chmod(_SHARED_FILE)

    panel_restore._record(record, _RESULT)

    assert created == _PRIVATE_FILE
    assert stat.S_IMODE(record.stat().st_mode) == _SHARED_FILE
