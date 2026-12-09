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
"""Every test folder must be a package whose import scrubs DATACRON_* variables.

``tests/_env_guard.py`` is loaded by the top-level test packages. A test folder without an
``__init__.py`` is imported by pytest with its own folder on ``sys.path``, which bypasses
the guard, so the folder walk below must reach every nested folder.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

_TESTS_DIR: Final[Path] = Path(__file__).resolve().parents[1]
_ROOT: Final[Path] = _TESTS_DIR.parent
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_ENV_RELIABILITY_VAULT: Final[str] = "DATACRON_RELIABILITY_VAULT"
_ENV_PREFIX: Final[str] = "DATACRON_"
_PACKAGE_MARKER: Final[str] = "__init__.py"
_SKIPPED_DIR_NAMES: Final[frozenset[str]] = frozenset({"fixtures", "__pycache__", ".hypothesis"})
_REQUIRED_TOP_LEVEL: Final[frozenset[str]] = frozenset({"unit", "integration", "properties"})
_PASSTHROUGH_ENV: Final[tuple[str, ...]] = ("SYSTEMROOT", "PATH", "PATHEXT", "COMSPEC", "WINDIR")
_SUBPROCESS_TIMEOUT_SECONDS: Final[int] = 120
_FAILURE_TAIL_CHARS: Final[int] = 3000
_PRINT_KEYS_CODE: Final[str] = (
    "import os; print(' '.join(sorted(k for k in os.environ if k.upper().startswith('DATACRON_'))))"
)


def _test_folders() -> list[Path]:
    """Return every folder under tests/ (itself excluded) that directly holds a .py file."""
    found: list[Path] = []
    for current, dirs, files in os.walk(_TESTS_DIR):
        dirs[:] = sorted(name for name in dirs if name not in _SKIPPED_DIR_NAMES)
        folder = Path(current)
        if folder != _TESTS_DIR and any(name.endswith(".py") for name in files):
            found.append(folder)
    return found


def _dotted(folder: Path) -> str:
    return ".".join(folder.relative_to(_ROOT).parts)


def _top_level_names() -> list[str]:
    return sorted({folder.relative_to(_TESTS_DIR).parts[0] for folder in _test_folders()})


def _child_env(tmp_path: Path, *, pythonpath: Path) -> dict[str, str]:
    """Build an explicit environment: nothing is inherited except what Python needs."""
    env = {key: os.environ[key] for key in _PASSTHROUGH_ENV if key in os.environ}
    profile = tmp_path / "child-profile"
    for key, parts in (
        ("HOME", ()),
        ("USERPROFILE", ()),
        ("APPDATA", ("AppData", "Roaming")),
        ("LOCALAPPDATA", ("AppData", "Local")),
        ("XDG_CONFIG_HOME", (".config",)),
    ):
        target = profile.joinpath(*parts)
        target.mkdir(parents=True, exist_ok=True)
        env[key] = str(target)
    child_temp = tmp_path / "child-temp"
    child_temp.mkdir(exist_ok=True)
    for key in ("TEMP", "TMP", "TMPDIR"):
        env[key] = str(child_temp)
    memory = tmp_path / "fake-memory"
    memory.mkdir(exist_ok=True)
    reliability = tmp_path / "fake-reliability"
    reliability.mkdir(exist_ok=True)
    env[_ENV_MEMORY_ROOT] = str(memory)
    env[_ENV_RELIABILITY_VAULT] = str(reliability)
    env["PYTHONPATH"] = str(pythonpath)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _remaining_datacron_keys(import_target: str, *, cwd: Path, env: dict[str, str]) -> list[str]:
    result = subprocess.run(
        [sys.executable, "-c", f"import {import_target}\n{_PRINT_KEYS_CODE}"],
        capture_output=True,
        cwd=cwd,
        env=env,
        encoding="utf-8",
        errors="replace",
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    tail = (result.stdout + "\n" + result.stderr)[-_FAILURE_TAIL_CHARS:]
    assert result.returncode == 0, tail
    return result.stdout.split()


def test_every_test_folder_is_a_regular_package() -> None:
    folders = _test_folders()
    assert any(len(folder.relative_to(_TESTS_DIR).parts) > 1 for folder in folders), (
        "the folder walk did not reach a nested test folder"
    )
    missing = [
        folder.relative_to(_ROOT).as_posix()
        for folder in folders
        if not (folder / _PACKAGE_MARKER).is_file()
    ]
    assert not missing, f"test folders without {_PACKAGE_MARKER} bypass the env guard: {missing}"


def test_top_level_packages_are_discovered() -> None:
    assert set(_top_level_names()) >= _REQUIRED_TOP_LEVEL


@pytest.mark.parametrize("package", _top_level_names())
def test_top_level_test_package_scrubs_on_import(package: str, tmp_path: Path) -> None:
    env = _child_env(tmp_path, pythonpath=_TESTS_DIR)
    remaining = _remaining_datacron_keys(package, cwd=_TESTS_DIR, env=env)
    assert remaining == [_ENV_RELIABILITY_VAULT]


@pytest.mark.parametrize("folder", [_dotted(folder) for folder in _test_folders()])
def test_dotted_import_from_repo_root_scrubs(folder: str, tmp_path: Path) -> None:
    env = _child_env(tmp_path, pythonpath=_ROOT)
    remaining = _remaining_datacron_keys(folder, cwd=_ROOT, env=env)
    assert remaining == [_ENV_RELIABILITY_VAULT]
