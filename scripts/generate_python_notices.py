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
"""Generate deterministic third-party license notices for bundled Python dependencies."""

from __future__ import annotations

import argparse
import importlib.metadata as importlib_metadata
import re
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Final

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_DEFAULT_LOCK: Final[Path] = _REPO_ROOT / "uv.lock"
_DEFAULT_OUTPUT: Final[Path] = _REPO_ROOT / "packaging" / "THIRD-PARTY-NOTICES.txt"
_MAX_LICENSE_FIELD_CHARS: Final[int] = 120
_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")
# Deterministic license fallback for OS-marker-gated packages that are absent
# from the active venv on other operating systems (for example Windows-only
# runtime dependencies when --check runs on Linux or macOS CI runners).
_KNOWN_PLATFORM_LICENSES: Final[dict[str, str]] = {
    "colorama": "OSI Approved :: BSD License",
    "httpx2-jsfetch": "BSD-3-Clause",
    "pywin32": "OSI Approved :: Python Software Foundation License",
}


def _normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _dependency_names(entry: dict[str, object]) -> list[str]:
    deps = entry.get("dependencies", [])
    if not isinstance(deps, list):
        return []
    return [
        _normalize_name(dep["name"])
        for dep in deps
        if isinstance(dep, dict) and isinstance(dep.get("name"), str)
    ]


def _runtime_dependency_closure(lock_path: Path) -> list[tuple[str, str]]:
    """Return sorted ``(name, version)`` pairs for runtime dependencies of ``datacron``."""
    data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    raw_packages = data.get("package", [])
    by_name: dict[str, dict[str, object]] = {
        _normalize_name(entry["name"]): entry
        for entry in raw_packages
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    root = by_name.get("datacron")
    if root is None:
        raise RuntimeError(f"Package 'datacron' not found in {lock_path}")

    visited: set[str] = set()
    queue: list[str] = _dependency_names(root)
    while queue:
        current = queue.pop()
        if current in visited or current == "datacron":
            continue
        entry = by_name.get(current)
        if entry is None:
            continue
        visited.add(current)
        queue.extend(dep for dep in _dependency_names(entry) if dep not in visited)

    return [
        (str(by_name[key].get("name", key)), str(by_name[key].get("version", "unknown")))
        for key in sorted(visited)
    ]


def _license_for_distribution(name: str) -> str:
    """Resolve a concise single-line license label from installed package metadata."""
    normalized = _normalize_name(name)
    try:
        dist = importlib_metadata.distribution(name)
    except importlib_metadata.PackageNotFoundError:
        return _KNOWN_PLATFORM_LICENSES.get(normalized, "See package distribution metadata")
    meta = dist.metadata
    expr_values = meta.get_all("License-Expression", [])
    expr = expr_values[0] if expr_values else None
    if expr and expr.strip():
        return _WHITESPACE_RE.sub(" ", expr.strip())
    classifiers = [
        line.split("License ::")[-1].strip()
        for line in meta.get_all("Classifier", [])
        if "License ::" in line
    ]
    if classifiers:
        unique = list(dict.fromkeys(classifiers))
        return "; ".join(unique)
    license_values = meta.get_all("License", [])
    raw_license = license_values[0] if license_values else None
    if raw_license and raw_license.strip():
        first_line = raw_license.strip().splitlines()[0].strip()
        cleaned = _WHITESPACE_RE.sub(" ", first_line)
        if cleaned and len(cleaned) <= _MAX_LICENSE_FIELD_CHARS:
            return cleaned
    return _KNOWN_PLATFORM_LICENSES.get(normalized, "See package distribution metadata")


def render_notices(lock_path: Path = _DEFAULT_LOCK) -> str:
    """Render the deterministic third-party notice document for bundled Python packages."""
    packages = _runtime_dependency_closure(lock_path)
    lines = [
        "Datacron - Third-Party Python Runtime Notices",
        "=============================================",
        "",
        "Datacron is licensed under the Apache License, Version 2.0 (see LICENSE).",
        "Standalone binaries and installers bundle the CPython runtime (PSF-2.0) and",
        "the following third-party Python packages resolved from uv.lock:",
        "",
    ]
    for name, version in packages:
        license_label = _license_for_distribution(name)
        lines.append(f"- {name} {version} - {license_label}")
    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate packaging/THIRD-PARTY-NOTICES.txt.")
    parser.add_argument("--lock", type=Path, default=_DEFAULT_LOCK, help="Path to uv.lock")
    parser.add_argument(
        "--output", type=Path, default=_DEFAULT_OUTPUT, help="Output notices file path"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the output file does not match generated notices.",
    )
    args = parser.parse_args(argv)
    rendered = render_notices(args.lock)
    if args.check:
        if not args.output.is_file():
            sys.stderr.write(f"Missing notices file: {args.output}\n")
            return 1
        existing = args.output.read_text(encoding="utf-8")
        if existing != rendered:
            sys.stderr.write(f"Out-of-date notices file: {args.output}\n")
            return 1
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
