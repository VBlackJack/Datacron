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
"""Module-scoped fixtures must see a clean Datacron environment.

Pytest sets up module- and session-scoped fixtures before the function-scoped
``_isolated_env`` fixture, so the scrub of the developer's shell has to live in a
session fixture too. The outer test runs the probe in a child pytest whose shell
carries Datacron variables, and the probe asserts they are invisible.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest

from datacron.core import policy as policy_mod
from datacron.core.config import Settings
from datacron.core.policy import ENV_POLICY_FILE

_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_SRC_DIR: Final[Path] = _ROOT / "src"
_ENV_PREFIX: Final[str] = "DATACRON_"
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_DROPPED_PREFIXES: Final[tuple[str, ...]] = (_ENV_PREFIX, "PYTEST_", "COV_CORE_")
_PROBE_NAME: Final[str] = "test_module_fixture_sees_a_clean_datacron_environment"
_SUBPROCESS_TIMEOUT_SECONDS: Final[int] = 180
_FAILURE_TAIL_CHARS: Final[int] = 3000


@dataclass(frozen=True)
class _ModuleSetupView:
    datacron_names: tuple[str, ...]
    memory_root: Path | None
    policy_path: Path
    basetemp: Path


@pytest.fixture(scope="module")
def module_setup_view(tmp_path_factory: pytest.TempPathFactory) -> _ModuleSetupView:
    root = tmp_path_factory.mktemp("probe-vault")
    settings = Settings(read_paths=[root], vault_root=root)
    return _ModuleSetupView(
        datacron_names=tuple(
            sorted(k.upper() for k in os.environ if k.upper().startswith(_ENV_PREFIX))
        ),
        memory_root=settings.memory_root,
        policy_path=policy_mod.default_system_policy_path(),
        basetemp=tmp_path_factory.getbasetemp(),
    )


def test_module_fixture_sees_a_clean_datacron_environment(
    module_setup_view: _ModuleSetupView,
) -> None:
    assert module_setup_view.datacron_names == ()
    assert module_setup_view.memory_root is None
    assert module_setup_view.policy_path.is_relative_to(module_setup_view.basetemp)


def test_module_fixtures_ignore_datacron_variables_from_the_shell(tmp_path: Path) -> None:
    """Reproduced on 2026-12-06: with a real DATACRON_MEMORY_ROOT in the shell, two tests of
    test_retrieval_performance_guards.py errored in the module-scoped ``bare_app`` fixture.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(_DROPPED_PREFIXES)
    }
    env[_ENV_MEMORY_ROOT] = str(tmp_path / "leaked-memory")
    env[ENV_POLICY_FILE] = str(tmp_path / "leaked-policy.yaml")
    env["PYTHONPATH"] = str(_SRC_DIR)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"--basetemp={tmp_path / 'child-basetemp'}",
            f"{Path(__file__).resolve()}::{_PROBE_NAME}",
        ],
        capture_output=True,
        cwd=_ROOT,
        env=env,
        encoding="utf-8",
        errors="replace",
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    tail = (result.stdout + "\n" + result.stderr)[-_FAILURE_TAIL_CHARS:]
    assert result.returncode == 0, tail
    assert re.search(r"\b1 passed\b", result.stdout), tail
