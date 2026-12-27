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
"""The panel removes old working folders once it serves, without waiting for it."""

from __future__ import annotations

import http.client
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

import pytest

from datacron.backup.leftovers import STALE_AFTER_SECONDS
from datacron.companion import create_companion_server
from datacron.companion import server as companion_server

# Only a failing run waits this long: the test releases the clean-up itself.
_HANG_LIMIT_SECONDS: Final[int] = 30
_ANSWER_LIMIT_SECONDS: Final[int] = 10


def _working_folder(root: Path, name: str, *, age: float) -> Path:
    folder = root / f"datacron-backup-{name * 32}"
    folder.mkdir()
    (folder / "archive.zip").write_bytes(b"notes")
    stamp = time.time() - age
    os.utime(folder, (stamp, stamp))
    return folder


def _served(tmp_path: Path, until: Any) -> None:
    server, _url, _token = create_companion_server(profile_path=tmp_path / "companion.json")
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not until() and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_a_served_panel_removes_the_old_working_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "temp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    old = _working_folder(root, "a", age=STALE_AFTER_SECONDS + 60)
    recent = _working_folder(root, "b", age=60)

    _served(tmp_path, lambda: not old.exists())

    assert not old.exists()
    assert recent.exists()


def test_a_clean_up_that_fails_or_hangs_leaves_the_panel_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    release = threading.Event()
    called = threading.Event()
    answered: list[tuple[int, bool]] = []

    def stuck(_root: Path) -> None:
        called.set()
        release.wait(_HANG_LIMIT_SECONDS)
        raise RuntimeError("clean-up failed")

    monkeypatch.setattr(companion_server, "remove_temporary_folders", stuck, raising=False)
    server, url, _token = create_companion_server(profile_path=tmp_path / "companion.json")
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    address = urlsplit(url)
    connection = http.client.HTTPConnection(
        str(address.hostname), address.port, timeout=_ANSWER_LIMIT_SECONDS
    )
    try:
        assert called.wait(_ANSWER_LIMIT_SECONDS)
        connection.request("GET", f"{address.path}?{address.query}")
        answered.append((connection.getresponse().status, release.is_set()))
    finally:
        connection.close()
        release.set()
        server.shutdown()
        server.server_close()
        thread.join()

    assert answered == [(200, False)]
    for worker in threading.enumerate():
        if worker.name == "datacron-working-folders":
            worker.join(5)
    assert "clean-up failed" not in capfd.readouterr().err
