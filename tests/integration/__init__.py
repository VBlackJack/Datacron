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
"""Importing this package drops DATACRON_* variables; see tests/_env_guard.py."""

import importlib.util
import sys
from pathlib import Path

_GUARD_MODULE = "_env_guard"
_GUARD_PATH = Path(__file__).resolve().parents[1] / "_env_guard.py"


def _load_env_guard() -> None:
    """Load the shared scrub by path: ``tests`` is not a package and may not be on sys.path."""
    module = sys.modules.get(_GUARD_MODULE)
    if module is None:
        spec = importlib.util.spec_from_file_location(_GUARD_MODULE, _GUARD_PATH)
        if spec is None or spec.loader is None:
            raise ImportError(_GUARD_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[_GUARD_MODULE] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(_GUARD_MODULE, None)
            raise
    module.scrub_datacron_env()


_load_env_guard()
