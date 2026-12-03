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
"""Pin the pattern the installer validation uses to tell ripgrep from the fallback.

``scripts/verify_windows_install.py`` proves that an installed build ran ripgrep
by searching with a pattern the Python fallback refuses before any I/O. If a
change to the fallback guard ever let that pattern through, the end-to-end check
would keep passing while proving nothing. This test fails first.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Final

import pytest

from datacron.indexing.ripgrep import RegexFallbackError, _compile_guarded_pattern

_VALIDATOR: Final[Path] = (
    Path(__file__).resolve().parents[2] / "scripts" / "verify_windows_install.py"
)
_REFUSAL: Final[str] = "potentially catastrophic pattern"


def _validator_module() -> ModuleType:
    """Load the validator without running it; every scenario is behind ``main``."""
    spec = importlib.util.spec_from_file_location("verify_windows_install", _VALIDATOR)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_validator_probe_is_refused_by_the_python_fallback() -> None:
    probe = _validator_module()._REGEX_PROBE_PATTERN

    with pytest.raises(RegexFallbackError) as excinfo:
        _compile_guarded_pattern(probe)

    assert _REFUSAL in str(excinfo.value)


def test_the_validator_refusal_text_is_the_one_the_fallback_raises() -> None:
    """The overlay scenario matches on this text, so it must not drift from the source."""
    module = _validator_module()

    with pytest.raises(RegexFallbackError) as excinfo:
        _compile_guarded_pattern(module._REGEX_PROBE_PATTERN)

    assert module._FALLBACK_REFUSAL in str(excinfo.value)
