#!/usr/bin/env python3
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
"""Fetch the pinned ripgrep through build_installer.py and print the verified rg.exe path."""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Final, cast

_BUILD_MODULE_PATH: Final[Path] = Path(__file__).with_name("build_installer.py")
_BUILD_MODULE_NAME: Final[str] = "datacron_build_installer"
_GITHUB_ENV_VARIABLE: Final[str] = "GITHUB_ENV"
_RUNTIME_OVERRIDE_VARIABLE: Final[str] = "DATACRON_RIPGREP_PATH"
_GITHUB_ENV_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Z_][A-Z0-9_]*")
_SEARCH_PATH_VARIABLE: Final[str] = "PATH"
_RESERVED_NAME_PREFIXES: Final[tuple[str, ...]] = ("GITHUB_", "RUNNER_")


def _load_build_module() -> ModuleType:
    """Load the sibling build_installer.py without touching sys.path."""
    spec = importlib.util.spec_from_file_location(_BUILD_MODULE_NAME, _BUILD_MODULE_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {_BUILD_MODULE_PATH}.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_BUILD_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download the ripgrep pinned in ripgrep.lock and verify it fail-closed."
    )
    parser.add_argument(
        "--dest",
        required=True,
        type=Path,
        help="Empty or absent directory that receives the verified rg.exe.",
    )
    parser.add_argument(
        "--github-env",
        metavar="NAME",
        help="Append NAME=<rg.exe path> to the file named by the GITHUB_ENV variable.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Fetch, verify and report the pinned ripgrep; return the process exit code."""
    arguments = _build_parser().parse_args(argv)
    github_env: str | None = arguments.github_env
    github_env_file = os.environ.get(_GITHUB_ENV_VARIABLE)
    if github_env is not None:
        refusal = None
        if _GITHUB_ENV_NAME_PATTERN.fullmatch(github_env) is None:
            refusal = f"--github-env name {github_env!r} must match [A-Z_][A-Z0-9_]*."
        elif github_env == _SEARCH_PATH_VARIABLE or github_env.startswith(_RESERVED_NAME_PREFIXES):
            refusal = f"--github-env must not name {github_env}: it is reserved by the runner."
        elif github_env == _RUNTIME_OVERRIDE_VARIABLE:
            refusal = (
                f"{_RUNTIME_OVERRIDE_VARIABLE} is the runtime override and must not be exported."
            )
        elif not github_env_file:
            refusal = f"--github-env needs the {_GITHUB_ENV_VARIABLE} environment variable."
        if refusal is not None:
            print(f"[ripgrep] ERROR: {refusal}", file=sys.stderr)
            return 1

    module = _load_build_module()
    build_error = cast("type[Exception]", module.InstallerBuildError)
    fetch = cast("Callable[..., Path]", module.fetch_pinned_ripgrep)
    try:
        executable = fetch(arguments.dest)
    except build_error as exc:
        print(f"[ripgrep] ERROR: {exc}", file=sys.stderr)
        return 1

    if github_env is not None and github_env_file:
        with Path(github_env_file).open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{github_env}={executable}\n")
    print(executable)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
