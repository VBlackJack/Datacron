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
"""Regression tests for the 2026-12-13 packaging lot (smoke step, installer files, notices)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
PUBLISH = ROOT / ".github" / "workflows" / "publish-pypi.yml"
CI = ROOT / ".github" / "workflows" / "ci.yml"
NOTICES = ROOT / "packaging" / "THIRD-PARTY-NOTICES.txt"
GENERATOR = ROOT / "scripts" / "generate_python_notices.py"
VERIFY_INSTALL = ROOT / "scripts" / "verify_windows_install.py"
OVERRIDES = ROOT / "packaging" / "license-overrides"


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _run_check(lock: Path, notices: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(GENERATOR),
            "--check",
            "--lock",
            str(lock),
            "--output",
            str(notices),
            "--overrides",
            str(OVERRIDES),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _write_lock(path: Path, version: str, extra: bool = True) -> None:
    packages = [
        '[[package]]\nname = "datacron"\nversion = "0.0.0"\n'
        'dependencies = [{ name = "alpha" }' + (', { name = "beta" }' if extra else "") + "]\n",
        f'[[package]]\nname = "alpha"\nversion = "{version}"\n',
        '[[package]]\nname = "beta"\nversion = "2.0"\n',
    ]
    path.write_text("\n".join(packages), encoding="utf-8")


def _fake_notices(path: Path) -> None:
    generator = _load(GENERATOR, "generate_python_notices_under_test")
    native = generator._render_native_section(OVERRIDES)
    body = (
        "=== PACKAGE: alpha VERSION: 1.0 ===\nlicense\n\n"
        "=== PACKAGE: beta VERSION: 2.0 ===\nlicense\n\n"
    )
    path.write_text(body + native, encoding="utf-8")


def test_publish_smoke_step_does_not_run_mcp_help() -> None:
    text = PUBLISH.read_text(encoding="utf-8")
    assert 'datacron-mcp" --help' not in text
    assert 'test -x "$SMOKE_VENV/bin/datacron-mcp"' in text
    assert "from datacron.cli import mcp_entry; import datacron.mcp.server" in text
    assert '"$SMOKE_VENV/bin/datacron" --help' in text


def test_expected_app_files_include_license_and_notices() -> None:
    text = VERIFY_INSTALL.read_text(encoding="utf-8")
    block = text.split("_EXPECTED_APP_FILES", 1)[1].split("}\n)", 1)[0]
    assert '"license.txt"' in block
    assert '"third-party-notices.txt"' in block


def test_ci_runs_notices_check() -> None:
    assert "scripts/generate_python_notices.py --check" in CI.read_text(encoding="utf-8")


def test_committed_notices_pass_check() -> None:
    completed = subprocess.run(
        [sys.executable, str(GENERATOR), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_committed_notices_carry_license_text_and_native_section() -> None:
    text = NOTICES.read_text(encoding="utf-8")
    assert text.isascii()
    assert "Permission is hereby granted, free of charge" in text
    assert "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2" in text.upper()
    assert "bzip2" in text
    for key in ("cpython", "openssl", "sqlite", "libffi", "zlib", "xz"):
        assert f"=== NATIVE: {key} ===" in text


def test_check_passes_on_consistent_fake_inputs(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    notices = tmp_path / "NOTICES.txt"
    _write_lock(lock, "1.0")
    _fake_notices(notices)
    completed = _run_check(lock, notices)
    assert completed.returncode == 0, completed.stderr


def test_check_fails_when_version_differs(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    notices = tmp_path / "NOTICES.txt"
    _write_lock(lock, "1.1")
    _fake_notices(notices)
    completed = _run_check(lock, notices)
    assert completed.returncode != 0
    assert "alpha" in completed.stderr
    assert "1.1" in completed.stderr


def test_check_fails_when_package_missing(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    notices = tmp_path / "NOTICES.txt"
    _write_lock(lock, "1.0")
    _fake_notices(notices)
    notices.write_text(
        notices.read_text(encoding="utf-8").replace("=== PACKAGE: beta", "=== PACKAGE: gamma"),
        encoding="utf-8",
    )
    completed = _run_check(lock, notices)
    assert completed.returncode != 0
    assert "missing package: beta" in completed.stderr
    assert "unexpected package: gamma" in completed.stderr


def test_check_fails_when_native_section_missing(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    notices = tmp_path / "NOTICES.txt"
    _write_lock(lock, "1.0")
    _fake_notices(notices)
    notices.write_text(
        notices.read_text(encoding="utf-8").replace(
            "=== NATIVE: zlib ===", "=== NATIVE: other ==="
        ),
        encoding="utf-8",
    )
    assert _run_check(lock, notices).returncode != 0


def test_refresh_fails_loudly_when_package_not_installed(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    _write_lock(lock, "1.0")
    completed = subprocess.run(
        [
            sys.executable,
            str(GENERATOR),
            "--refresh",
            "--lock",
            str(lock),
            "--output",
            str(tmp_path / "out.txt"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode != 0
    assert "not installed" in completed.stderr
    assert not (tmp_path / "out.txt").exists()


@pytest.mark.parametrize("key", ["cpython", "openssl", "sqlite", "libffi", "zlib", "xz"])
def test_native_override_texts_are_committed(key: str) -> None:
    path = OVERRIDES / "native" / f"{key}.txt"
    assert path.is_file()
    assert path.read_text(encoding="utf-8").isascii()


@pytest.mark.parametrize(
    ("marker", "skipped"),
    [
        ("sys_platform == 'emscripten'", True),
        ("python_full_version >= '3.12' and sys_platform == 'emscripten'", True),
        ("sys_platform == 'emscripten' or sys_platform == 'linux'", False),
        ("sys_platform != 'emscripten'", False),
        ("sys_platform == 'linux'", False),
        (None, False),
    ],
)
def test_emscripten_marker_skip_is_conservative(marker: str | None, skipped: bool) -> None:
    generator = _load(GENERATOR, "generate_python_notices_marker_test")
    assert generator._is_emscripten_only(marker) is skipped
