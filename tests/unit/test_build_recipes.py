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
"""Keep the three PyInstaller recipes saying the same thing.

The bundling flags are spelled in three places: the POSIX build script, the
Windows build script, and the release workflow that produces the binaries users
download. Nothing linked them. A module added to ``--collect-submodules`` in the
scripts an operator runs locally, and forgotten in the workflow, ships a binary
that fails on a machine without the source tree - and it fails at import time, on
the user's machine, after the release is published.

This does not merge the three recipes, which would change how the published
binaries are built. It refuses the drift.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

import yaml

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_POSIX_SCRIPT: Final[Path] = _REPO_ROOT / "scripts" / "build_installer.sh"
_WINDOWS_SCRIPT: Final[Path] = _REPO_ROOT / "scripts" / "build_installer.ps1"
_RELEASE_WORKFLOW: Final[Path] = _REPO_ROOT / ".github" / "workflows" / "release.yml"
_RUNTIME_WORKFLOW: Final[Path] = _REPO_ROOT / ".github" / "workflows" / "runtime-validation.yml"

_BUNDLING_FLAGS: Final[tuple[str, ...]] = (
    "--noconfirm",
    "--collect-data",
    "--collect-submodules",
    "--hidden-import",
)
_COLLECTED: Final[re.Pattern[str]] = re.compile(
    r"--(?P<flag>collect-data|collect-submodules|hidden-import)[\s,\"']+(?P<value>[A-Za-z_][\w.]*)"
)


def _recipe(path: Path) -> set[tuple[str, str]]:
    """Return the (flag, module) pairs one recipe declares, however it spells them."""
    text = path.read_text(encoding="utf-8")
    return {(match["flag"], match["value"]) for match in _COLLECTED.finditer(text)}


def _candidate_recipe(path: Path) -> set[tuple[str, str]]:
    """Return the pairs of the step that builds the datacron binary itself.

    A workflow can build more than one bundle - runtime-validation.yml also
    freezes the sandbox validator, with its own flags - so the whole file is
    the wrong unit to compare.
    """
    text = path.read_text(encoding="utf-8")
    steps = text.split("- name:")
    candidates = [step for step in steps if "--name datacron " in step]
    assert len(candidates) == 1, f"{path.name} has {len(candidates)} datacron build steps"
    return {(match["flag"], match["value"]) for match in _COLLECTED.finditer(candidates[0])}


def test_every_recipe_declares_the_same_bundled_modules() -> None:
    posix = _recipe(_POSIX_SCRIPT)
    windows = _recipe(_WINDOWS_SCRIPT)
    workflow = _recipe(_RELEASE_WORKFLOW)
    runtime = _candidate_recipe(_RUNTIME_WORKFLOW)

    assert posix, "the POSIX build script declares no bundled modules"
    assert posix == windows, (
        f"build_installer.sh and build_installer.ps1 disagree: {sorted(posix ^ windows)}"
    )
    assert posix == workflow, (
        "the release workflow and the build scripts disagree, so the published "
        f"binary is not the one the scripts build: {sorted(posix ^ workflow)}"
    )
    # The fourth copy. It builds the candidate that the disposable-machine
    # validation installs, so drift here means validating a binary that is not
    # the one being published.
    assert posix == runtime, (
        "runtime-validation.yml builds a different bundle from the one the release "
        f"publishes: {sorted(posix ^ runtime)}"
    )


def test_every_recipe_declares_the_same_bundling_flags() -> None:
    for path in (_POSIX_SCRIPT, _WINDOWS_SCRIPT, _RELEASE_WORKFLOW):
        text = path.read_text(encoding="utf-8")
        missing = [flag for flag in _BUNDLING_FLAGS if flag not in text]
        assert not missing, f"{path.name} is missing {missing}"


# A one-file program unpacks itself into the temporary folder at each start, and a
# killed process leaves that copy behind. Windows ships one folder instead, whose
# runtime folder carries the version so that an update never writes into a folder
# a running program uses. Linux and macOS stay one-file.
def test_windows_builds_one_folder_with_a_runtime_named_after_the_version() -> None:
    windows = _WINDOWS_SCRIPT.read_text(encoding="utf-8")

    assert '"--onedir"' in windows
    assert '"--contents-directory", "_internal-$version"' in windows
    assert "--onefile" not in windows


def test_posix_builds_stay_one_file() -> None:
    posix = _POSIX_SCRIPT.read_text(encoding="utf-8")

    assert "--onefile" in posix
    assert "--onedir" not in posix


def test_the_release_workflow_chooses_one_folder_for_windows_only() -> None:
    job = yaml.safe_load(_RELEASE_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]
    binaries = {item["os"]: item["binary"] for item in job["strategy"]["matrix"]["include"]}
    (build,) = [step for step in job["steps"] if "--name datacron " in step.get("run", "")]
    run = build["run"]
    branch = re.search(r'if \[\[ "\$RUNNER_OS" == Windows \]\]; then\n(.*?)\nfi\n', run, re.S)

    assert branch is not None, "the build step has no Windows branch"
    assert '--onedir --contents-directory "_internal-$version"' in branch.group(1)
    assert "--onedir" not in run.replace(branch.group(0), "")
    assert "mode=(--onefile)" in run[: branch.start()]
    assert '"${mode[@]}"' in run[branch.end() :]
    assert binaries == {
        "windows-latest": "dist/datacron/datacron.exe",
        "macos-latest": "dist/datacron",
        "ubuntu-latest": "dist/datacron",
    }


def test_the_windows_validation_builds_the_same_one_folder_bundle() -> None:
    steps = yaml.safe_load(_RUNTIME_WORKFLOW.read_text(encoding="utf-8"))["jobs"][
        "windows-install"
    ]["steps"]
    (build,) = [step for step in steps if "--name datacron " in step.get("run", "")]

    assert "--onedir" in build["run"]
    assert "--contents-directory" in build["run"]
    assert "--onefile" not in build["run"]
