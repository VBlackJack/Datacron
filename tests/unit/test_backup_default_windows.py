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
"""A backup and a restore on a Windows where long paths are off, its default."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import datacron

_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(sys.platform != "win32", reason="the path limit of Windows")
@pytest.mark.parametrize(
    "scenario",
    [
        "round_trip_single",
        "round_trip_dual",
        "failed_import",
        "long_archive_path",
        "before_a_run",
        "deep_memory_root",
        "deep_vault",
        "deep_tombstone",
        "named_and_pointed",
        "expected_folders",
        "files_over_the_limit",
        "two_unit_characters",
        "index_too_long",
    ],
)
def test_long_paths_off(tmp_path: Path, scenario: str) -> None:
    sources = str(Path(datacron.__file__).resolve().parents[1])
    try:
        done = subprocess.run(
            [sys.executable, "-m", "tests.unit.backup_default_windows_child", scenario, tmp_path],
            cwd=_REPOSITORY_ROOT,
            env={**os.environ, "PYTHONPATH": sources, "PYTHONUTF8": "1"},
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert "scenario passed" in done.stdout
    finally:
        # pytest cannot delete paths this long on the Windows this test is about.
        shutil.rmtree(f"\\\\?\\{tmp_path}", ignore_errors=True)
