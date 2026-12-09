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
"""Select a smaller CI matrix only for proven documentation-only diffs.

A pull request that only bumps the version literals is also narrowed, once the
two blobs are proven identical apart from those literals.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

_DOC_FILES = frozenset({"README.md", "README.fr.md", "CHANGELOG.md"})
_DOC_ROOTS = ("docs/fr/", "docs/en/")
_VERSION_INIT = "src/datacron/__init__.py"
_SERVER_JSON = "server.json"
_VERSION_FILES = frozenset({_VERSION_INIT, _SERVER_JSON})
_VERSION_ASSIGNMENT = re.compile(r'^__version__ = "[^"\n]*"$', re.MULTILINE)
_CLASSIFIER_PREFIX = "Programming Language :: Python :: 3."
_PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def supported_python_versions() -> list[str]:
    """Read the interpreters this package claims to support from its own metadata.

    The list was written out a second time here, and this script is what the
    workflow actually tests with. Adding an interpreter means editing the
    classifiers, which is the published-metadata side a support request is
    checked against; the matrix would have stayed where it was, and the new
    version would be advertised without ever being run.
    """
    versions: list[str] = []
    for line in _PYPROJECT.read_text(encoding="utf-8").splitlines():
        stripped = line.strip().strip(",").strip('"')
        if stripped.startswith(_CLASSIFIER_PREFIX):
            versions.append(stripped.removeprefix("Programming Language :: Python :: "))
    if not versions:
        raise RuntimeError(f"no Python classifiers found in {_PYPROJECT}")
    return versions


_SINGLE_LEG_PYTHON = "3.12"
# The release ships a macOS arm64 binary, so macOS is tested too: one Python
# version is enough to catch a platform difference, the interpreter spread is
# already covered on the two other systems.
_MACOS_LEG = {"os": "macos-latest", "python-version": _SINGLE_LEG_PYTHON}
_FULL_MATRIX: dict[str, list[Any]] = {
    "os": ["ubuntu-latest", "windows-latest"],
    "python-version": supported_python_versions(),
    "include": [_MACOS_LEG],
}
_DOC_MATRIX: dict[str, list[Any]] = {
    "os": ["ubuntu-latest"],
    "python-version": [_SINGLE_LEG_PYTHON],
}
# A release bump pull request changes two version literals; the tag run
# re-validates the same tree on macOS before anything ships.
_VERSION_MATRIX: dict[str, list[Any]] = {
    "os": _FULL_MATRIX["os"],
    "python-version": _FULL_MATRIX["python-version"],
}


def documentation_only(paths: list[str]) -> bool:
    """Accept only a nonempty diff entirely inside the editorial allowlist."""
    return bool(paths) and all(
        path in _DOC_FILES or (path.startswith(_DOC_ROOTS) and path.endswith(".md"))
        for path in paths
    )


def diff_span() -> tuple[str, str] | None:
    """Return the (base, head) commits to compare, or None when no span is provable."""
    if os.environ.get("FORCE_FULL") == "true":
        return None
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    event_name = os.environ["GITHUB_EVENT_NAME"]
    if event_name == "push" and os.environ["GITHUB_REF"].startswith("refs/heads/"):
        base = event.get("before", "")
    elif event_name == "pull_request":
        base = event["pull_request"]["base"]["sha"]
    else:
        return None
    if not base or set(base) == {"0"}:
        return None
    head = os.environ["GITHUB_SHA"]
    if not all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in (base, head)):
        raise ValueError("Expected full Git commit hashes")
    return base, head


def _git() -> str:
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("Git is required for scope detection")
    return git


def _run_git(*args: str) -> str:
    """Run one Git command and return its standard output decoded as UTF-8."""
    result = subprocess.run(  # noqa: S603 - resolved executable and validated commit hashes
        [_git(), *args],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return result.stdout.decode("utf-8")


def changed_paths(base: str, head: str) -> list[str]:
    """Read the exact Git diff; missing history never enables the fast path."""
    # Disable rename detection so both removed and added paths must be editorial.
    output = _run_git("diff", "--no-renames", "--name-only", "-z", base, head, "--")
    return output.rstrip("\0").split("\0") if output else []


def _read_blob(rev: str, path: str) -> str:
    """Read one file as it exists at a commit."""
    return _run_git("cat-file", "blob", f"{rev}:{path}")


def _without_version(path: str, text: str) -> Any:
    """Return the file content with its version literals blanked out."""
    if path == _VERSION_INIT:
        blanked, count = _VERSION_ASSIGNMENT.subn('__version__ = ""', text)
        if count != 1:
            raise ValueError(f"Expected exactly one __version__ assignment in {path}")
        return blanked
    if path == _SERVER_JSON:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError(f"Expected a JSON object in {path}")
        packages = data.get("packages")
        if not isinstance(packages, list) or not packages or not isinstance(packages[0], dict):
            raise ValueError(f"Expected a non-empty packages list in {path}")
        data["version"] = None
        packages[0]["version"] = None
        return data
    raise ValueError(f"Not a version file: {path}")


def version_bump_only(
    paths: list[str], read: Callable[[str, str], str], base: str, head: str
) -> bool:
    """Accept only a diff whose files differ solely by their version literals."""
    return (
        bool(paths)
        and set(paths) <= _VERSION_FILES
        and all(
            _without_version(path, read(base, path)) == _without_version(path, read(head, path))
            for path in paths
        )
    )


def main() -> None:
    """Emit the matrix, falling back to complete validation on uncertainty."""
    logging.basicConfig(level=logging.INFO)
    matrix = _FULL_MATRIX
    tier = "full"
    try:
        span = diff_span()
        paths = changed_paths(*span) if span else []
        if documentation_only(paths):
            matrix, tier = _DOC_MATRIX, "documentation-only"
        elif (
            span is not None
            and os.environ["GITHUB_EVENT_NAME"] == "pull_request"
            and version_bump_only(paths, _read_blob, *span)
        ):
            matrix, tier = _VERSION_MATRIX, "version-bump"
    except (KeyError, ValueError, OSError, RecursionError, subprocess.SubprocessError):
        logging.exception("Cannot prove a narrower scope; running the full matrix")
        matrix, tier = _FULL_MATRIX, "full"
    logging.info("CI scope tier: %s", tier)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"matrix={json.dumps(matrix)}\n")


if __name__ == "__main__":
    main()
