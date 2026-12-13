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
"""Regression tests for 2026-12-12 audit Lot 5 (packaging, notices, gitignore)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ISS = ROOT / "packaging" / "windows" / "datacron-installer.iss"
NOTICES = ROOT / "packaging" / "THIRD-PARTY-NOTICES.txt"
GENERATOR = ROOT / "scripts" / "generate_python_notices.py"


def test_gitignore_anchors_experiments_at_repo_root() -> None:
    """P2-09: .gitignore anchors /experiments/ so nested test folders are never hidden."""
    lines = [
        line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    ]
    assert "/experiments/" in lines
    assert "experiments/" not in lines


def test_windows_installer_surfaces_log_path_and_bundles_license_and_notices() -> None:
    """P2-22 / P2-27: .iss stays ASCII/no-BOM, logs {log} on setup failure, bundles notices."""
    raw = ISS.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8")
    assert text.isascii()
    assert "ExpandConstant('{log}')" in text
    assert "SetupLogLocation" in text
    assert 'DestName: "LICENSE.txt"' in text
    assert 'Source: "..\\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"' in text


def test_python_third_party_notices_match_lockfile() -> None:
    """P2-27: packaging/THIRD-PARTY-NOTICES.txt stays in sync with uv.lock."""
    assert NOTICES.is_file()
    completed = subprocess.run(
        [sys.executable, str(GENERATOR), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
