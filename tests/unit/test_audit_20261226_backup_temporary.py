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
"""A readable working file held by another program does not stay in silence."""

from __future__ import annotations

import logging
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from datacron.backup import leftovers
from datacron.backup.archive import snapshot_vault
from datacron.backup.layout import discover_sources

from .backup_vaults import make_vaults

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses to delete an open file"
)

_HELD_SECONDS = 0.6
_PROMPT_SECONDS = 1.0


@pytest.fixture(autouse=True)
def _private_temporary_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "temporary").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporary"))


def test_a_file_released_during_the_wait_is_removed() -> None:
    with leftovers.temporary_folder() as work:
        (work / "archive.zip").write_bytes(b"notes")
        # Python opens without the right to delete, as a scanner may.
        handle = (work / "archive.zip").open("rb")
        release = threading.Timer(_HELD_SECONDS, handle.close)
        release.start()

    release.join()
    assert not work.exists()


def test_a_file_never_released_is_named_in_the_log_and_fails_nothing(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(leftovers, "_REMOVAL_WAIT_SECONDS", 0.3, raising=False)
    with caplog.at_level(logging.WARNING), leftovers.temporary_folder() as work:
        (work / "archive.zip").write_bytes(b"notes")
        handle = (work / "archive.zip").open("rb")
    try:
        assert work.exists()
        assert str(work) in caplog.text
    finally:
        handle.close()


def _cancel_inside_a_working_folder() -> None:
    with leftovers.temporary_folder() as work:
        (work / "archive.zip").write_bytes(b"notes")
        raise KeyboardInterrupt


def test_a_cancel_is_not_delayed_when_nothing_is_held() -> None:
    started = time.monotonic()

    with pytest.raises(KeyboardInterrupt):
        _cancel_inside_a_working_folder()

    assert time.monotonic() - started < _PROMPT_SECONDS
    assert not list(Path(tempfile.gettempdir()).iterdir())


def test_the_staging_folder_of_a_snapshot_waits_too(tmp_path: Path) -> None:
    vaults = make_vaults(tmp_path / "source", dual=True)
    vaults.write("_memory/alpha.md", "# Alpha\n")
    sources, _notices = discover_sources(vaults.vault, vaults.memory, vaults.settings)

    with snapshot_vault(sources, include_history=False, lock_timeout_seconds=5.0) as snapshot:
        staging = snapshot.spool.parent
        handle = snapshot.spool.open("rb")
        release = threading.Timer(_HELD_SECONDS, handle.close)
        release.start()

    release.join()
    assert not staging.exists()
